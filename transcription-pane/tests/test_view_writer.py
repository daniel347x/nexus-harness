"""Offline writer attribution: captured F2, fake seat records/readers, no real HOME or services."""
import json
from pathlib import Path
import re
import sys
from types import SimpleNamespace
from unittest.mock import Mock, patch

import pytest

HERE = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(HERE), str(HERE.parent / 'scripts')]
from view_writer import WriterSources, ancestor_nodes, resolve_writer, writing_call
from opencode_conversation import Message, build_rows

SAMPLE = (HERE / 'tests/fixtures/view-writer-ancestors.md').read_text()
SID = 'ses_e58959c18ffesBEoIZ6wwKXAbS'
CC = 'cc-11111111-1111-4111-8111-111111111111'
NODES = ancestor_nodes(SAMPLE)


def seat(sid=SID, created=10):
    return {'id': sid, 'backend': 'claude' if sid.startswith('cc-') else 'opencode', 'created': created, 'title': sid}


def chain(*names):
    return '\n\n'.join('#' * (i + 1) + ' • ' + name + '\n`' + f'{i + 1:08x}-1111-4111-8111-111111111111`'
                        for i, name in enumerate(names))


class Client:
    def __init__(self, markdown=SAMPLE, note='', created=15):
        self.markdown, self.note, self.created, self.calls = markdown, note, created, []

    def call(self, family, verb, params):
        self.calls.append((family, verb, params))
        if (family, verb) == ('node', 'ancestors'):
            assert params['uuids'] == 'every-level'
            return self.markdown
        if (family, verb) == ('node', 'scry'):
            assert params['depth'] == 0 and params['allow_anchor_dock']
            return json.dumps({'root': {'note': self.note}})
        if (family, verb) == ('anchor', 'point.read'):
            assert params['size_only'] is True
            return f'created {self.created} · modified 100 · 01234567'
        pytest.fail('unexpected daemon call ' + str((family, verb, params)))


class Sources:
    def __init__(self, sockets=None, writes=None, managers=None):
        self.sockets, self.writes = sockets or {}, writes or {}
        self.manager_rows, self.visited, self.warnings = managers or [], [], []

    def seats(self, node):
        self.visited.append(node['handle'])
        return self.sockets.get(node['handle'], [])[:]

    def candidate(self, backend, sid):
        return seat(sid, 10 if sid == SID else 20)

    def writing(self, candidate, node):
        return self.writes.get(candidate['id'])

    def turn(self, candidate, write):
        return {'session': {'descriptor': {'identity': candidate['id']}}, 'seq': 1, 'readOnly': True}, 'writing-call' if write else 'newest-row'

    def managers(self, name):
        return self.manager_rows


class NumberedManagers(Sources):
    """Genuine Manager records keyed by exact token, so a wrong lookup cannot pass."""

    def __init__(self, managers):
        super().__init__()
        self.by_number, self.lookups = managers, []

    def managers(self, name):
        self.lookups.append(name)
        token = re.search(r'Manager-Session-\d+(?:-[a-z])?', name)
        return self.by_number.get(token[0], [])[:] if token else []


def test_captured_real_f2_keeps_nearest_order_and_ignores_footer():
    assert len(NODES) == 5
    assert [n['handle'] for n in NODES[:2]] == ['[ap:3OXL1Q]', '[ap:G47T06]']
    assert NODES[2]['uuid'] == 'fcbfb122-bd40-40f6-9088-c1184ea784b3'
    assert NODES[-1]['name'].startswith('🗡️ Workflowy Root')


@pytest.mark.parametrize('marker', ['•', '⦁', '⦿', ''])
def test_f2_bullet_variants(marker):
    assert ancestor_nodes('# ' + marker + ' [ap:SOCKET] title\n`11111111-1111-4111-8111-111111111111`')[0]['handle'] == '[ap:SOCKET]'


@pytest.mark.parametrize('text', ['', '# missing UUID', '# fake\n`11111111`', '# root\nplain prose\n`11111111-1111-4111-8111-111111111111`'])
def test_unreadable_chain_never_guesses(text):
    with pytest.raises(ValueError):
        ancestor_nodes(text)


@pytest.mark.parametrize('title', ['⚡ QUICK', '⚖️ Dispatch', '✍️ Prompt', '🔧 Helper', '📨 Steer', 'Plain title'])
def test_socket_ancestor_each_kind_is_decided_by_records_not_title(title):
    sources = Sources({'[ap:SOCKET]': [seat()]})
    result = resolve_writer('[ap:LEAF01]', Client(chain('Root', '[ap:SOCKET] ' + title, '[ap:LEAF01] Report')), sources)
    assert result['found'] and result['via'] == 'socket' and result['chosen']['id'] == SID
    assert sources.visited == ['[ap:LEAF01]', '[ap:SOCKET]']


def test_ap_itself_a_socket_and_nearest_records_win():
    sources = Sources({'[ap:3OXL1Q]': [seat(CC)], '[ap:G47T06]': [seat()]})
    result = resolve_writer('[ap:3OXL1Q]', Client(), sources)
    assert result['chosen']['id'] == CC and sources.visited == ['[ap:3OXL1Q]']


def test_acceptance_chain_uses_parent_socket():
    result = resolve_writer('[ap:3OXL1Q]', Client(), Sources({'[ap:G47T06]': [seat()]}))
    assert result['chosen']['id'] == SID and result['owner']['uuid'] == NODES[1]['uuid']
    assert not result['ambiguous'] and result['turn']['readOnly']


def test_multiple_seats_prefer_newest_proved_write_else_newest_and_disclose_ambiguity():
    older, newer = seat(SID, 10), seat('ses_newer123', 20)
    sources = Sources({'[ap:G47T06]': [newer, older]}, {SID: {'key': 'k', 'call': 'c', 'writtenAt': 30}})
    result = resolve_writer('[ap:3OXL1Q]', Client(), sources)
    assert result['chosen'] == older and result['ambiguous'] and 'Several candidate' in result['message']
    sources.writes = {}
    assert resolve_writer('[ap:3OXL1Q]', Client(), sources)['chosen'] == newer


@pytest.mark.parametrize('created,expected', [(15, SID), (1, CC)])
def test_program_registry_bindings_use_ap_creation_time_else_newest(created, expected):
    note = f'''```yaml
program_interface:
  sessions:
    - number: 1
      opencode_session_id: {SID}
    - number: 2
      execution: {{backend: claude, id: {CC}}}
    - number: 3
      opencode_session_id: null
```'''
    result = resolve_writer('[ap:LEAF01]', Client(chain('Root', '[ap:PROG01] Program #prog-root', '[ap:LEAF01] Report'), note, created), Sources())
    assert result['via'] == 'program' and result['chosen']['id'] == expected and len(result['candidates']) == 2


def test_manager_dock_then_nothing_found():
    client = Client(chain('Root', 'Manager-Session-254 #wfy-ns--local ⚓', '[ap:LEAF01] hand-written'))
    result = resolve_writer('[ap:LEAF01]', client, Sources(managers=[seat()]))
    assert result['via'] == 'manager' and result['found']
    missing = resolve_writer('[ap:LEAF01]', client, Sources())
    assert not missing['found'] and missing['turn'] is None and missing['message'] == 'No writing conversation found for [ap:LEAF01].'


def test_mentioned_socket_ap_follows_program_registry_not_mentioned_seat():
    handle = '00000003-1111-4111-8111-111111111111'
    note = f'''```yaml
program_interface:
  sessions:
    - number: 1
      opencode_session_id: {SID}
```'''
    client = Client(chain('Root', '[ap:PROG01] Program #prog-root',
                          '📨 Steer · for worker [ap:SOCKET1] · from the Conductor'), note)
    sources = Sources({'[ap:SOCKET1]': [seat(CC)]})
    result = resolve_writer(handle, client, sources)
    assert result['via'] == 'program'
    assert result['found'] and result['chosen']['id'] == SID
    assert result['owner']['handle'] == '[ap:PROG01]'
    assert sources.visited == [handle, '[ap:PROG01]', '00000001-1111-4111-8111-111111111111']
    target = ancestor_nodes(client.markdown)[0]
    assert target['handle'] == handle
    assert writing_call([message(tool(handle='[ap:SOCKET1]'))], target) is None
    with patch('oc_client.oc_sessions', return_value=[{'metadata': {'socket': '[ap:SOCKET1]'}}]), \
            patch('oc_seat.socket_rows', return_value=[]) as rows:
        WriterSources().seats(target)
        assert [call.args[0] for call in rows.call_args_list] == [handle, handle[:8]]
    assert [(family, verb) for family, verb, _ in client.calls] == [
        ('node', 'ancestors'), ('node', 'scry'), ('anchor', 'point.read')]


def test_mentioned_socket_ap_without_structural_owner_is_quiet_not_found():
    handle = '00000002-1111-4111-8111-111111111111'
    client = Client(chain('Root', '📨 Steer · for worker [ap:SOCKET1] · from the Conductor'))
    sources = Sources({'[ap:SOCKET1]': [seat()]})
    result = resolve_writer(handle, client, sources)
    assert result['found'] is False
    assert result['turn'] is None and result['via'] is None and result['candidates'] == []
    assert result['message'] == 'No writing conversation found for ' + handle + '.'
    assert sources.visited == [handle, '00000001-1111-4111-8111-111111111111']
    assert [(family, verb) for family, verb, _ in client.calls] == [('node', 'ancestors')]


@pytest.mark.parametrize('number', ['254', '254-a'])
def test_mentioned_manager_uses_structural_dock_number(number):
    handle = '00000003-1111-4111-8111-111111111111'
    dock = 'Manager-Session-' + number + ' #wfy-ns--local ▸7 · desc:17 · self:57B · tree:290.1KiB ⚓ Ⓛ'
    sources = NumberedManagers({'Manager-Session-253': [seat(CC)], 'Manager-Session-' + number: [seat()]})
    client = Client(chain('Root', dock, 'Follow-up from Manager-Session-253'))
    result = resolve_writer(handle, client, sources)
    assert result['chosen']['id'] == SID
    assert result['found'] and result['via'] == 'manager'
    assert result['owner']['uuid'] == '00000002-1111-4111-8111-111111111111'
    assert sources.lookups == [dock]
    assert [(family, verb) for family, verb, _ in client.calls] == [('node', 'ancestors')]


@pytest.mark.parametrize('name', [
    'To do with a name (e.g. Manager-Session-253)',
    'Manager-Session-253 #wfy-ns--local ▸7 · desc:17 · self:57B · tree:290.1KiB Ⓛ',
    'Manager-Session-253 uses ⚓ in prose ▸0 · desc:0 · self:57B · tree:57B',
    '[ap:OWNID1] Manager-Session-253 #wfy-ns--local ▸7 · desc:17 · self:57B · tree:290.1KiB ⚓ Ⓛ',
])
def test_mentioned_manager_without_qualified_dock_never_looks_up(name):
    handle = '00000002-1111-4111-8111-111111111111'
    sources = NumberedManagers({'Manager-Session-253': [seat()]})
    client = Client(chain('Root', name))
    result = resolve_writer(handle, client, sources)
    assert result['found'] is False
    assert result['candidates'] == [] and result['turn'] is None and result['via'] is None
    assert sources.lookups == []
    assert result['message'] == 'No writing conversation found for ' + handle + '.'
    assert [(family, verb) for family, verb, _ in client.calls] == [('node', 'ancestors')]


def tool(verb='append_note', handle='[ap:G47T06]', name='workflowy_node', status='completed', **extra):
    return {'type': 'tool', 'id': 'call_1', 'name': name, 'state': {'status': status, 'input': {'verb': verb, 'params': {'node_handle': handle, 'text': '## Result'}}, **extra}}


def message(*parts, at=30, mid='msg_write'):
    return {'id': mid, 'type': 'assistant', 'sessionID': SID, 'time': {'created': at * 1000, 'completed': at * 1000 + 1}, 'finish': 'stop', 'content': list(parts)}


@pytest.mark.parametrize('handle', ['[ap:G47T06]', NODES[1]['uuid'], NODES[1]['uuid'][:8]])
def test_writing_call_accepts_exact_target_spellings_and_skips_reads_failures_mentions_and_copied_history(handle):
    calls = [message(tool(handle=handle)), message(tool('read'), at=31), message(tool(status='error'), at=32),
             message(tool(handle='[ap:OTHER1]', content=[{'type': 'text', 'text': '[ap:G47T06]'}]), at=33),
             message(tool(), at=1)]
    got = writing_call(calls, NODES[1], created=10)
    assert got == {'key': f'item:opencode:{SID}@msg_write/call_1', 'call': 'call_1', 'writtenAt': 30}


def test_capture_matches_created_identity_never_parent_or_quoted_text():
    made = tool('point.capture', name='workflowy_anchor')
    made['state']['input']['params'] = {'parent_handle': '[ap:G47T06]', 'name': 'Report', 'content': 'mentions [ap:G47T06]'}
    made['state']['content'] = [{'type': 'text', 'text': json.dumps({'nodes': [{'ap_id': '[ap:3OXL1Q]', 'uuid': NODES[0]['uuid']}]})}]
    assert writing_call([message(made)], NODES[0])
    assert writing_call([message(made)], NODES[1]) is None


def test_opencode_turn_uses_reader_projection_and_locate_item_for_exact_call_else_newest():
    m = message({'type': 'text', 'text': 'before'}, tool(), {'type': 'text', 'text': 'after'})
    source = Message(m, json.dumps(m))
    index = SimpleNamespace(session={'time': {'created': 10000}}, messages=[source], rows=build_rows(SID, [source]), epoch='epoch')
    sources = WriterSources()
    sources._indexes[SID] = index
    write = sources.writing(seat(), NODES[1])
    turn, position = sources.turn(seat(), write)
    assert position == 'writing-call' and turn['seq'] == 1 and turn['call'] == 'call_1'
    assert turn['session']['kind'] == 'viewer' and turn['session']['descriptor'] == {'backend': 'opencode', 'id': SID, 'identity': 'opencode:' + SID}
    assert turn['readOnly'] and turn['key'] == write['key']
    turn, position = sources.turn(seat(), None)
    assert position == 'newest-row' and turn['seq'] == 2 and 'key' not in turn


def test_claude_turn_uses_server_refs_and_one_events_page_without_selecting_manager():
    facade = Mock()
    facade._inventory_call.return_value = [{'execution_id': CC, 'native_uuid': CC[3:], 'generation': 2}]
    facade._ref.side_effect = ['opaque-session', 'opaque-scope']
    facade.events.return_value = {'events': [{'seq': 7, 'uuid': 'r7'}, {'seq': 9, 'uuid': 'r9'}]}
    turn, position = WriterSources(facade).turn(seat(CC), None)
    assert turn['seq'] == 9 and turn['uuid'] == 'r9' and position == 'newest-row' and turn['readOnly']
    assert turn['session']['kind'] == 'viewer'
    d = turn['session']['descriptor']
    assert (d['identity'], d['sessionRef'], d['scopeRef']) == ('host:' + CC, 'opaque-session', 'opaque-scope')
    assert facade._ref.call_args_list[0].args == ('session', (CC, 2))
    facade.events.assert_called_once_with(sessionRef='opaque-session', scopeRef='opaque-scope')


def test_seats_reuses_socket_rows_with_only_one_opencode_inventory():
    sources = WriterSources()
    with patch('oc_client.oc_sessions', return_value=[{'id': SID}]) as inventory, \
            patch('oc_seat.socket_rows', return_value=[(10000, SID, '?', 'seat', 'worker')]) as rows:
        assert sources.seats(NODES[0])[0] == seat() | {'title': 'worker'}
        sources.seats(NODES[1])
        inventory.assert_called_once()
        assert rows.call_args_list[0].args == ('[ap:3OXL1Q]', [{'id': SID}], False, {})


def test_manager_inventory_matches_exact_number_and_real_role_not_worker_title():
    facade = Mock()
    facade._inventory_call.return_value = [{'execution_id': CC, 'role': 'Manager', 'labels': {'title': 'Manager-Session-254'}},
                                         {'execution_id': 'cc-worker', 'role': 'worker', 'labels': {'title': 'Manager-Session-254'}}]
    sources = WriterSources(facade)
    sources._sessions = [{'id': SID, 'title': 'Manager-Session-254', 'agent': 'manager', 'time': {'created': 10000}},
                         {'id': 'ses_other123', 'title': 'Manager-Session-254-a', 'agent': 'manager'},
                         {'id': 'ses_worker123', 'title': 'Manager-Session-254', 'agent': 'worker'}]
    assert {c['id'] for c in sources.managers('Manager-Session-254 ⚓')} == {SID, CC}


def test_unreadable_optional_history_keeps_owner_and_quiet_newest_fallback():
    sources = Sources({'[ap:G47T06]': [seat()]})
    sources.writing = Mock(side_effect=RuntimeError('unavailable'))
    result = resolve_writer('[ap:3OXL1Q]', Client(), sources)
    assert result['found'] and result['position'] == 'newest-row'


def test_k_index_is_one_refresh_and_returns_messages_and_session():
    created = []

    class Counting:
        def __init__(self, *args, **kwargs):
            created.append(self)

        def _refresh(self, sid, **kwargs):
            self.messages = [SimpleNamespace(data={'id': sid})]
            self.session = {'id': sid, 'time': {'created': 1000}}
            return self

    with patch('opencode_conversation.OpenCodeConversation', Counting):
        index = WriterSources().index(seat())
    assert len(created) == 1
    assert index.messages and index.session['id'] == SID
    again = WriterSources()
    again._indexes[SID] = index
    assert again.index(seat()) is index


def test_real_page_bridge_fixtures_are_exact_resolver_turn_outputs():
    fixtures = json.loads((HERE / 'tests/fixtures/view-writer-turns.json').read_text())
    facade = Mock()
    facade._inventory_call.return_value = [{'execution_id': CC, 'native_uuid': CC[3:], 'generation': 1}]
    facade._ref.side_effect = ['J' * 32, 'M' * 32]
    facade.events.return_value = {'events': [{'seq': 139, 'uuid': 'uuid-139'}]}
    actual, _ = WriterSources(facade).turn(seat(CC) | {'title': 'Manager-Session-185'}, None)
    assert fixtures['desktop'] == actual
    sid, key = 'ses_viewoc0001', fixtures['phone']['key']
    sources = WriterSources()
    sources._indexes[sid] = SimpleNamespace(rows=[{'seq': 1, 'calls': [{'star': {'key': key}}]}], epoch='e')
    actual, _ = sources.turn(seat(sid) | {'title': 'OpenCode writer'}, {'key': key, 'call': 'prt_1'})
    assert fixtures['phone'] == actual
