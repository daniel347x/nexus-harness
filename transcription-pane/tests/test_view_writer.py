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
from view_writer import MANAGER, WriterSources, _seconds, ancestor_nodes, resolve_writer, writing_call
from opencode_conversation import Message, build_rows
from claude_headless.host import list_view

SAMPLE = (HERE / 'tests/fixtures/view-writer-ancestors.md').read_text()
SID = 'ses_e58959c18ffesBEoIZ6wwKXAbS'
CC = 'cc-11111111-1111-4111-8111-111111111111'
NODES = ancestor_nodes(SAMPLE)


class WriterHub:
    """Closed RAM source for attribution unit tests; no engine or native fallback."""
    def __init__(self):
        self.rows, self.contexts, self.sources = {}, {}, []

    def require_ready(self):
        return SimpleNamespace(sessions_by_id=self.rows)

    def session_lookup(self, sid):
        return self.rows.get(sid)

    def view_root_context(self, handle, **kwargs):
        return self.contexts.get(handle, {
            "sessions": [r for r in self.rows.values() if r.get("socket") == handle or r.get("program") == handle],
            "tenures": [], "program": None})

    def view_turns(self, sid, **kwargs):
        source = next((source for source in self.sources if sid in source._indexes), None)
        indexed = source._indexes[sid] if source else None
        items = [{"message_id": m.data["id"], "role": m.data.get("type") or "assistant",
                  "ts": (m.data.get("time") or {}).get("created", 0) / 1000,
                  "tools": m.data.get("content") or []} for m in getattr(indexed, "messages", ())]
        return items, {"ok": True, "items": items, "has_more": False}


@pytest.fixture(autouse=True)
def writer_hub(owned_app_room_hubs, monkeypatch):
    import app_room_hub
    hub = WriterHub()
    monkeypatch.setattr(app_room_hub, "_default_hub", hub)
    original = WriterSources.__init__
    def create(source, *args, **kwargs):
        kwargs.setdefault("hub", hub)
        original(source, *args, **kwargs)
        hub.sources.append(source)
    monkeypatch.setattr(WriterSources, "__init__", create)
    return hub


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
        return self.writes.get(candidate['id'], [])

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
    sources = Sources({'[ap:G47T06]': [newer, older]}, {SID: [{'key': 'k', 'call': 'c', 'writtenAt': 30}]})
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
    seed_program_tenures('[ap:PROG01]', [{'number': 1, 'session': SID}, {'number': 2, 'session': CC}])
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
    seed_program_tenures('[ap:PROG01]', [{'number': 1, 'session': SID}])
    result = resolve_writer(handle, client, sources)
    assert result['via'] == 'program'
    assert result['found'] and result['chosen']['id'] == SID
    assert result['owner']['handle'] == '[ap:PROG01]'
    assert sources.visited == [handle, '[ap:PROG01]', '00000001-1111-4111-8111-111111111111']
    target = ancestor_nodes(client.markdown)[0]
    assert target['handle'] == handle
    assert writing_call([message(tool(handle='[ap:SOCKET1]'))], target) == []
    with patch('oc_client.oc_sessions', side_effect=AssertionError("native inventory fallback")):
        assert WriterSources().seats(target) == []
    # The program's owners come from Room's tenures now (no root-note read); the AP creation time still does.
    assert [(family, verb) for family, verb, _ in client.calls] == [
        ('node', 'ancestors'), ('anchor', 'point.read')]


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
    assert got == [{'key': f'item:opencode:{SID}@msg_write/call_1', 'call': 'call_1', 'writtenAt': 30, 'verb': 'node.append_note'}]


def test_capture_matches_created_identity_never_parent_or_quoted_text():
    made = tool('point.capture', name='workflowy_anchor')
    made['state']['input']['params'] = {'parent_handle': '[ap:G47T06]', 'name': 'Report', 'content': 'mentions [ap:G47T06]'}
    made['state']['content'] = [{'type': 'text', 'text': json.dumps({'nodes': [{'ap_id': '[ap:3OXL1Q]', 'uuid': NODES[0]['uuid']}]})}]
    assert writing_call([message(made)], NODES[0])
    assert writing_call([message(made)], NODES[1]) == []


def test_opencode_turn_uses_reader_projection_and_locate_item_for_exact_call_else_newest():
    m = message({'type': 'text', 'text': 'before'}, tool(), {'type': 'text', 'text': 'after'})
    source = Message(m, json.dumps(m))
    index = SimpleNamespace(session={'time': {'created': 10000}}, messages=[source], rows=build_rows(SID, [source]), epoch='epoch')
    sources = WriterSources()
    sources._indexes[SID] = index
    write = sources.writing(seat(), NODES[1])
    turn, position = sources.turn(seat(), write[0])
    assert position == 'writing-call' and turn['seq'] == 1 and turn['call'] == 'call_1'
    assert turn['session']['kind'] == 'viewer' and turn['session']['descriptor'] == {'backend': 'opencode', 'id': SID, 'identity': 'opencode:' + SID}
    assert turn['readOnly'] and turn['key'] == write[0]['key']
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


def test_seats_reads_only_the_hub_socket_context(writer_hub):
    sources = WriterSources()
    writer_hub.rows[SID] = {**seat(), "socket": NODES[0]["handle"], "title": "worker"}
    with patch('oc_client.oc_sessions', side_effect=AssertionError("native inventory fallback")) as inventory:
        assert sources.seats(NODES[0])[0] == seat() | {'title': 'worker'}
        assert sources.seats(NODES[1]) == []
        inventory.assert_not_called()


def test_manager_inventory_matches_exact_number_and_real_role_not_worker_title(writer_hub):
    rows = [
        {'id': SID, 'backend': 'opencode', 'kind': 'manager', 'title': 'Manager-Session-254', 'created': 10000},
        {'id': 'ses_other123', 'backend': 'opencode', 'kind': 'manager', 'title': 'Manager-Session-254-a', 'created': 9999},
        {'id': 'ses_worker123', 'backend': 'opencode', 'kind': 'worker', 'title': 'Manager-Session-254', 'created': 9998},
    ]

    class Room:
        def __init__(self):
            self.calls = []

        def sessions(self, *, kind=None, limit=20, cursor=None):
            self.calls.append((kind, limit, cursor))
            return {'ok': True, 'items': [dict(r) for r in rows if kind is None or r['kind'] == kind],
                    'has_more': False, 'next_cursor': None}

        def session(self, sid, *, index_only=False):
            row = next(r for r in rows if r['id'] == sid)
            return {'ok': True, 'data': {'id': sid, 'backend': row['backend'], 'title': row['title'],
                                         'created': row['created']}, 'coverage': {'store': 'ok'}}

    writer_hub.rows.update((row['id'], row) for row in rows)
    sources = WriterSources()
    sources._sessions = [{'id': 'ses_stale', 'title': 'Manager-Session-254', 'agent': 'manager'}]
    sources.host_managers = lambda: (_ for _ in ()).throw(AssertionError('the removed Claude fallback was used'))
    found = sources.managers('Manager-Session-254 ⚓')
    assert {c['id'] for c in found} == {SID}


def native(n):
    return f'{n:08x}-2222-4222-8222-222222222222'


def seed_program_tenures(handle, rows):
    """A program's owners are its Room tenures now (W4-A's seats_tenures authority), never the root note's YAML: seed
    the private engine store the writer's Room reads. Rows with no bound session are not holders and are skipped."""
    from fixtures.w1_fixtures import prepare_file_store, put_tenures
    store = prepare_file_store()
    try:
        with store.write('seats') as tx:
            put_tenures(tx, handle, rows)
    finally:
        store.close()
    from app_room_hub import get_hub
    get_hub().contexts[handle] = {
        "sessions": [], "program": None,
        "tenures": [{**row, "started_at": row.get("started_at")} for row in rows if row.get("session")]}


def host_record(n, role, *, title=None, label=None, days=1.0, first=None, created=None, archived=None):
    record = {'execution_id': 'cc-' + native(n), 'native_uuid': native(n), 'role': role, 'generation': 1,
              'last_activity_at': 1_800_000_000 - days * 86400, 'first_launched_at': first, 'created_at': created,
              'launch': {'argv': ['claude'] * 8}}  # a LIST_SUMMARY_OMITS key, so summary rows differ from records
    if title is not None:
        record['labels'] = {'title': title}
    if label is not None:
        record['label'] = label
    if archived is not None:
        record['archived'] = archived
    return record


# A whole inventory: Managers of several numbers and ages (a year-old tombstone included), a sub-session
# named by its label, a worker titled like a Manager, a Conductor and a quick worker a program binds.
INVENTORY = [
    host_record(1, 'Manager', title='Manager-Session-254 · primary', first=1_700_000_100),
    host_record(2, 'Manager', label='Manager-Session-254-a', title='ignored when a label exists', first=1_700_000_300),
    host_record(3, 'Manager', title='Manager-Session-254', days=400, created='2023-01-02T03:04:05Z',
                archived={'at': 1_760_000_000_000, 'key': 'claude:old', 'by': 'archive'}),
    host_record(4, 'worker', title='Manager-Session-254', first=1_700_000_900),
    host_record(5, 'Manager', title='Manager-Session-185', created='2026-11-01T00:00:00Z'),
    host_record(6, 'Manager'),
    host_record(7, 'Conductor', title='⚖️ Conductor · a program', first=1_700_000_500),
    host_record(8, 'quick', label='quick worker', first=1_700_000_700, days=90),
]
UNKNOWN = 'cc-' + native(99)
MANAGER_NAMES = ['Manager-Session-254 #wfy-ns--local ⚓', 'Manager-Session-254-a ⚓', 'Manager-Session-185 ⚓',
                 'Manager-Session-999 ⚓']


class NarrowHost:
    """The facade's _inventory_call over the host's real v1 selection (list_view), refusing any whole-inventory
    read; ``honour=False`` is an older host that ignores the selectors and answers every record."""

    def __init__(self, records, honour=True):
        self.records, self.honour, self.calls, self.whole = records, honour, [], []

    def _inventory_call(self, method, *, all_records=False, **params):
        self.calls.append((method, dict(params, **({'all': True} if all_records else {}))))
        if method != 'list' or not ({'execution_ids', 'role'} & set(params)):
            self.whole.append(params)
            raise AssertionError('a whole-inventory read came back: ' + repr((method, all_records, params)))
        selection = {**params, **({'all': True} if all_records else {})}
        return list_view(self.records, selection if self.honour else {'all': True, 'summary': True})

    def _ref(self, kind, value):
        return kind + ':' + ':'.join(map(str, value))

    def events(self, **refs):
        return {'events': [{'seq': 4, 'uuid': 'row-4'}], 'fileEpoch': 'epoch'}


class WholeInventorySources(WriterSources):
    """The writer's sources as they were before the narrow reads: one whole inventory per request (the oracle)."""

    def host(self):
        if getattr(self, '_host', None) is None:
            self._host = self.claude._whole('list', all_records=True, summary=True)
        return self._host

    def candidate(self, backend, sid):
        if backend == 'opencode':
            return super().candidate(backend, sid)
        record = next((s for s in self.host() if s.get('execution_id') == sid), {})
        return {'backend': backend, 'id': sid, 'title': (record.get('labels') or {}).get('title') or record.get('label') or sid,
                'created': _seconds(record.get('first_launched_at') or record.get('created_at')),
                **({'archived': True} if record.get('archived') else {})}

    def managers(self, name):
        token = MANAGER.search(name)
        wanted = (int(token[1]), token[2]) if token else None
        matches = []
        for s in self.host():
            title = s.get('label') or (s.get('labels') or {}).get('title') or ''
            found = MANAGER.search(title)
            if s.get('role') == 'Manager' and found and (int(found[1]), found[2]) == wanted:
                matches.append(self.candidate('claude', s['execution_id']))
        return sorted(matches, key=lambda r: r['created'], reverse=True)


class WholeHost(NarrowHost):
    def _whole(self, method, *, all_records=False, **params):
        assert method == 'list' and all_records
        return list_view(self.records, {**params, 'all': True})


def narrow_sources(host):
    sources = WriterSources(host)
    sources._sessions = []  # no OpenCode Managers: the Claude half alone is compared
    return sources


@pytest.mark.parametrize('honour', [True, False], ids=['indexed-host', 'older-host-ignores-selectors'])
def test_narrow_claude_reads_answer_as_the_whole_inventory_did(honour):
    oracle = WholeInventorySources(WholeHost(INVENTORY))
    oracle._sessions = []
    host = NarrowHost(INVENTORY, honour)
    sources = narrow_sources(host)
    sids = [r['execution_id'] for r in INVENTORY] + [UNKNOWN]
    assert [sources.candidate('claude', sid) for sid in sids] == [oracle.candidate('claude', sid) for sid in sids]
    # P3: managers reads Room.sessions(kind='manager') alone; with no readable Room it answers none
    # and spends no Claude-host inventory read on the question.
    before = len(host.calls)
    for name in MANAGER_NAMES:
        assert sources.managers(name) == [], name
    assert len(host.calls) == before
    assert sources.candidate('claude', UNKNOWN) == {'backend': 'claude', 'id': UNKNOWN, 'title': UNKNOWN, 'created': 0}
    # One narrow read per session id, never a whole-inventory read.
    assert [p for _, p in host.calls] == [{'execution_ids': [sid], 'summary': True} for sid in sids]
    assert not host.whole


def test_writer_sources_never_read_the_whole_claude_inventory(writer_hub):
    host = NarrowHost(INVENTORY)
    program = f'''```yaml
program_interface:
  sessions:
    - number: 1
      execution: {{backend: claude, id: cc-{native(7)}}}
    - number: 2
      execution: {{backend: claude, id: {UNKNOWN}}}
```'''
    class ManagerRoom:
        """A Room with the Managers indexed; session detail stays unavailable so candidates use the narrow host read."""

        def sessions(self, *, kind=None, limit=20, cursor=None):
            rows = [{'id': r['execution_id'], 'backend': 'claude', 'kind': 'manager',
                     'title': (r.get('labels') or {}).get('title') or r.get('label') or r['execution_id'],
                     'created': r.get('first_launched_at') or 0}
                    for r in INVENTORY if r.get('role') == 'Manager']
            return {'ok': True, 'items': rows, 'has_more': False, 'next_cursor': None}

        def session(self, sid, *, index_only=False):
            return {'ok': False, 'data': None, 'coverage': {'store': 'ok'}}

        def socket(self, handle, *, limit=20, cursor=None):
            return {'ok': True, 'items': [], 'has_more': False, 'next_cursor': None}

        def tenures(self, scope, *, limit=20, cursor=None):
            return {'ok': True, 'items': [], 'has_more': False, 'next_cursor': None}

        def program(self, handle, *, sessions=False, limit=20, cursor=None, **kwargs):
            return {'ok': True, 'data': None, 'items': [], 'has_more': False, 'next_cursor': None}

    writer_hub.rows.update((r["execution_id"], {
        "id": r["execution_id"], "backend": "claude", "kind": "manager",
        "title": r.get("label") or (r.get("labels") or {}).get("title") or r["execution_id"],
        "created": r.get("first_launched_at") or r.get("created_at") or 0})
        for r in INVENTORY if r.get("role") == "Manager")
    writer_hub.contexts["[ap:PROG01]"] = {"sessions": [], "program": None, "tenures": [
        {"session": "cc-" + native(7), "started_at": 1_700_000_500}, {"session": UNKNOWN, "started_at": 0}]}
    with patch('oc_client.oc_sessions', side_effect=AssertionError("native inventory fallback")):
        by_program = resolve_writer('[ap:LEAF01]', Client(chain('Root', '[ap:PROG01] Program #prog-root', '[ap:LEAF01] Report'),
                                                          program, 1_800_000_000), WriterSources(host))
        dock = 'Manager-Session-254 #wfy-ns--local ▸7 · desc:17 · self:57B · tree:290.1KiB ⚓ Ⓛ'
        by_manager = resolve_writer('[ap:LEAF01]', Client(chain('Root', dock, '[ap:LEAF01] hand-written')), WriterSources(host))
    assert by_program['found'] and by_program['via'] == 'program' and by_program['chosen']['id'] == 'cc-' + native(7)
    assert by_program['chosen']['title'] == '⚖️ Conductor · a program'
    assert by_manager['found'] and by_manager['via'] == 'manager' and by_manager['chosen']['id'] == 'cc-' + native(1)
    assert by_program['turn']['readOnly'] is True
    assert by_manager['turn'] is None and by_manager['ambiguous']
    selected = resolve_writer('[ap:LEAF01]', Client(chain('Root', dock, '[ap:LEAF01] hand-written')),
                              narrow_sources(host), candidate_id='cc-' + native(1))
    assert selected['turn']['session']['descriptor']['sessionRef'] == 'session:cc-' + native(1) + ':1'
    assert host.calls and not host.whole
    assert all('execution_ids' in params or 'role' in params for _, params in host.calls)
    # The guard itself bites: a whole-inventory read fails the request rather than passing quietly.
    with pytest.raises(AssertionError, match='whole-inventory'):
        host._inventory_call('list', all_records=True, summary=True)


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


def test_multiple_candidates_wait_for_a_pick_and_any_listed_conversation_or_call_can_open():
    calls = [{'key': 'new', 'call': 'c2', 'writtenAt': 40}, {'key': 'old', 'call': 'c1', 'writtenAt': 30}]
    sources = Sources({'[ap:G47T06]': [seat('ses_newer123', 20), seat()]}, {SID: calls})
    sources.turn = Mock(wraps=sources.turn)
    result = resolve_writer('[ap:3OXL1Q]', Client(), sources)
    assert result['found'] and result['ambiguous'] and result['turn'] is None
    sources.turn.assert_not_called()
    assert [c['id'] for c in result['candidates']] == [SID, 'ses_newer123']
    assert result['candidates'][0]['calls'] == calls
    picked = resolve_writer('[ap:3OXL1Q]', Client(), sources, candidate_id='ses_newer123')
    assert picked['turn'] and picked['chosen']['id'] == 'ses_newer123'
    sources.turn.assert_called_with(picked['chosen'], None)
    picked = resolve_writer('[ap:3OXL1Q]', Client(), sources, candidate_id=SID, call_key='old')
    assert picked['position'] == 'writing-call'
    sources.turn.assert_called_with(picked['chosen'], calls[1])
    sources.turn.reset_mock()
    for candidate, key in [('not-a-candidate', None), (SID, 'not-a-writing-call')]:
        absent = resolve_writer('[ap:3OXL1Q]', Client(), sources, candidate_id=candidate, call_key=key)
        assert absent['turn'] is None and 'no longer' in absent['message']
    sources.turn.assert_not_called()


def test_candidate_and_call_cap_discloses_every_omission_and_deduplicates_bindings():
    rows = [seat('ses_candidate%03d' % i, 100 - i) for i in range(55)]
    sources = Sources({'[ap:G47T06]': rows + [rows[0]]})
    result = resolve_writer('[ap:3OXL1Q]', Client(), sources)
    assert len(result['candidates']) == 50 and result['omittedCandidates'] == 5
    assert [c['id'] for c in result['candidates']] == [r['id'] for r in rows[:50]]
    assert result['turn'] is None
    calls = [{'key': 'key-' + str(i), 'call': 'call-' + str(i), 'writtenAt': 100 - i} for i in range(80)]
    sources = Sources({'[ap:G47T06]': [seat()]}, {SID: calls})
    result = resolve_writer('[ap:3OXL1Q]', Client(), sources)
    assert result['turn'] and len(result['candidates'][0]['calls']) == 49
    assert result['candidates'][0]['callCount'] == 80 and result['omittedCalls'] == 31


def test_writing_call_lists_every_proved_write_newest_first_and_excludes_structured_failures():
    first, second = tool('edit'), tool('prepend_note')
    first['id'], second['id'] = 'c1', 'c2'
    failed = tool(content=[{'type': 'text', 'text': '{"success":false,"error":"frozen_target"}'}])
    got = writing_call([message(tool(), at=50, mid='latest'),
                        message(first, second, at=30, mid='earlier'),
                        message(failed, at=60), message(tool(), at=1)], NODES[1], created=10)
    assert [(c['writtenAt'], c['call'], c['verb']) for c in got] == [
        (50, 'call_1', 'node.append_note'), (30, 'c2', 'node.prepend_note'), (30, 'c1', 'node.edit')]


def test_every_writing_call_uses_existing_row_sizes_times_and_exact_locator():
    parts = [tool('edit'), tool('append_note')]
    parts[0]['id'], parts[1]['id'] = 'old', 'new'
    for i, part in enumerate(parts):
        part['time'] = {'created': (35 + i) * 1000}
        part['state']['input']['params']['text'] = '雪 · café'
        part['state']['content'] = [{'type': 'text', 'text': '✓ Done'}]
    m = message(*parts)
    source = Message(m, json.dumps(m, ensure_ascii=False))
    rows = build_rows(SID, [source])
    sources = WriterSources()
    sources._indexes[SID] = SimpleNamespace(session={'time': {'created': 10000}}, messages=[source], rows=rows, epoch='e')
    calls = sources.writing(seat(), NODES[1])
    assert [c['call'] for c in calls] == ['new', 'old']
    for write in calls:
        fact = next(c for row in rows for c in row.get('calls', []) if c['id'] == write['call'])
        assert {k: write[k] for k in ('inputBytes', 'outputBytes', 'time')} == {
            k: fact[k] for k in ('inputBytes', 'outputBytes', 'time')}
        turn, position = sources.turn(seat(), write)
        assert position == 'writing-call' and turn['call'] == write['call'] and turn['key'] == write['key']


@pytest.mark.parametrize('backend,sid', [('opencode', SID), ('claude', CC)])
def test_recorded_trimmed_conversation_uses_existing_history_reader(tmp_path, monkeypatch, backend, sid):
    from history_archive import HistoryArchive
    from history_fixture import Archive, assistant, host_record, opencode_info
    path = tmp_path / 'archive.sqlite3'
    config = tmp_path / 'history.json'
    config.write_text(json.dumps({'archive_path': str(path), 'library_dir': str(tmp_path / 'library'),
                                  'export_dir': str(tmp_path / 'exports'), 'lock_dir': str(tmp_path / 'locks')}))
    monkeypatch.setenv('OC_SESSION_HISTORY_CONFIG', str(config))
    fixture = Archive(path)
    key = backend + ':' + sid
    source = opencode_info(sid, title='Archived writer') if backend == 'opencode' else host_record(
        sid[3:], labels={'title': 'Archived writer'})
    fixture.add(key, source=source, title='Archived writer', turns=[assistant(0, 10000, 'Archived result')], pruned_at=20000)
    archive = HistoryArchive()
    facade = Mock()
    facade._inventory_call.return_value = []
    sources = WriterSources(facade, archive)
    sources._sessions = []
    try:
        candidate = sources.candidate(backend, sid)
        assert candidate['archived'] and candidate['title'] == 'Archived writer'
        assert sources.writing(candidate, NODES[0]) == []
        turn, position = sources.turn(candidate, None)
        descriptor = turn['session']['descriptor']
        assert descriptor['backend'] == 'history' and descriptor['identity'] == 'history:' + key
        assert descriptor['key'] == key and descriptor['sessionRef'].startswith('h_') and descriptor['scopeRef'].startswith('h_')
        assert turn['readOnly'] and turn['seq'] == 0 and turn['uuid'] and position == 'newest-row'
        assert 'No archive-wide transcript search' in resolve_writer('[ap:3OXL1Q]', Client(), Sources())['sources']
    finally:
        archive._close()
        fixture.db.close()


def test_writer_route_accepts_only_its_candidate_and_call_selection_and_keeps_origin_guard():
    # Reuse the existing ephemeral Handler fixture, without changing its test file.
    from test_glimpse_routes import RouteTests
    routes = RouteTests()
    routes.setUp()
    routes.httpd.glimpse_client_factory = Client
    routes.httpd.view_writer_sources = lambda: Sources({'[ap:G47T06]': [seat(), seat(CC)]},
                                                       {SID: [{'key': 'k', 'call': 'c', 'writtenAt': 30}]})
    try:
        request = lambda data, **kwargs: routes.request('/api/glimpse/writer', data=data, **kwargs)
        code, _, result = request({'handle': '[ap:3OXL1Q]'})
        assert code == 200 and result['ambiguous'] and result['turn'] is None
        code, _, result = request({'handle': '[ap:3OXL1Q]', 'candidate': SID, 'call': 'k'})
        assert code == 200 and result['chosen']['id'] == SID and result['turn']['readOnly']
        for data in [{'handle': '[ap:3OXL1Q]', 'call': 'k'}, {'handle': '[ap:3OXL1Q]', 'candidate': None},
                     {'handle': '[ap:3OXL1Q]', 'candidate': ''}, {'handle': '[ap:3OXL1Q]', 'extra': True}]:
            assert request(data)[0] == 400
        assert request({'handle': '[ap:3OXL1Q]'}, headers={'Origin': 'https://not-the-app.example'})[0] == 403
    finally:
        routes.tearDown()
