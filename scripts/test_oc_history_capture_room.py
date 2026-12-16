"""Unit 7 capture contract, entirely in temporary native trees and stores."""
from dataclasses import replace
import fcntl
import gzip
import hashlib
import inspect
import json
import os
from pathlib import Path
import sqlite3
from types import SimpleNamespace
import zlib

import pytest

import claude_records
import oc_client
import oc_history as h
import oc_history_settings

NATIVE = '11111111-2222-4333-8444-555555555555'
ENGINE_NATIVE = 'aaaaaaaa-bbbb-4ccc-8ddd-eeeeeeeeeeee'
CC_ID = 'cc-' + NATIVE
CC = 'claude:' + CC_ID
SID = 'ses_capture12345678'
OC = 'opencode:' + SID
PROGRAM = '[ap:ABC123]'
AT = 1790858096789


def answer(data=None, *, items=None, has_more=False, next_cursor=None):
    return {'ok': True, 'error': None, 'data': data,
            'items': [] if items is None else items, 'has_more': has_more, 'next_cursor': next_cursor}


def not_found():
    return {'ok': False, 'error': {'code': 'not_found', 'message': 'not recorded'}, 'data': None}


class Room:
    def __init__(self, rows=None, names=None, *, open_neon=None, active_purges=None, captures=None):
        self.rows = {} if rows is None else rows
        self.names = [] if names is None else names
        self.open_neon = [] if open_neon is None else list(open_neon)
        self.active_purges = [] if active_purges is None else list(active_purges)
        self.captures = {} if captures is None else dict(captures)
        self.calls = []
        self.on_open_sessions = None

    def session(self, sid, *, live=True):
        self.calls.append(('session', sid, live))
        return answer(self.rows[sid]) if sid in self.rows else not_found()

    def session_chain(self, ids):
        self.calls.append(('chain', ids))
        for sid in ids:
            if sid in self.rows:
                return answer({'found': True, **self.rows[sid]})
        return answer({'found': False})

    def marks(self, *, kind, limit, cursor):
        self.calls.append(('marks', kind, cursor))
        if cursor is None and len(self.names) > 1:
            return answer(items=self.names[:1], has_more=True, next_cursor='second page')
        return answer(items=self.names[1:] if cursor is not None else self.names)

    def open_sessions(self, *, engine=None, live=True, **kwargs):
        self.calls.append(('open_sessions', engine, live))
        items = list(self.open_neon) if engine == 'antigravity' else []
        if self.on_open_sessions is not None:
            self.on_open_sessions()
        return answer(items=items)

    def purges_active(self, *, limit=200, cursor=None):
        self.calls.append(('purges_active', limit, cursor))
        idx = 0 if cursor is None else int(cursor)
        page_size = 1 if len(self.active_purges) > 1 else max(1, limit)
        chunk = self.active_purges[idx:idx + page_size]
        more = idx + page_size < len(self.active_purges)
        return answer(items=chunk, has_more=more, next_cursor=str(idx + page_size) if more else None)

    def history_capture(self, sid):
        self.calls.append(('history_capture', sid))
        return answer(self.captures[sid]) if sid in self.captures else not_found()


class OpenCode:
    def __init__(self, infos=None, messages=None):
        self.infos = [] if infos is None else infos
        self.messages = {} if messages is None else messages
        self.error = None

    def oc_sessions(self):
        return self.infos

    def oc_session(self, sid):
        if self.error is not None:
            raise self.error
        return next(info for info in self.infos if info['id'] == sid)

    def oc_messages(self, sid):
        if self.error is not None:
            raise self.error
        return self.messages[sid]


@pytest.fixture(autouse=True)
def isolated(tmp_path, monkeypatch):
    config = tmp_path / 'history-config.json'
    config.write_text(json.dumps({key: str(tmp_path / folder) for key, folder in (
        ('archive_path', 'history/archive.sqlite3'), ('export_dir', 'exports'),
        ('originals_dir', 'originals'), ('library_dir', 'library'),
        ('lock_dir', 'locks'), ('measure_dir', 'measure'))}), encoding='utf-8')
    monkeypatch.setattr(oc_history_settings, 'CONFIG_PATH', config)
    # Optional usage facts have their own owner's tests. No live source is consulted here.
    monkeypatch.setattr(h, 'compact_facts', lambda *args, **kwargs: {'v': 1, 'turns': [], 'tool_calls': []})


@pytest.fixture
def world(tmp_path):
    projects = tmp_path / 'projects'
    projects.mkdir()
    settings = oc_history_settings.load()
    con = h.open_archive(settings.archive_path)
    box = SimpleNamespace(projects=projects, settings=settings, con=con,
                          room=Room(), client=OpenCode())
    box.sources = h.Sources(projects, room=box.room, opencode=box.client)
    yield box
    con.close()


def jsonl(path, records, suffix=b''):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b''.join((json.dumps(row) + '\n').encode() for row in records) + suffix)
    return path


def prompt(text='Native prompt', **fields):
    return {'type': 'user', 'uuid': 'input-1', 'timestamp': '2026-10-01T12:34:56.789Z',
            'message': {'content': text}, **fields}


def transcript(world, records=None):
    return jsonl(world.projects / 'project' / (NATIVE + '.jsonl'),
                 [prompt()] if records is None else records)


def info(sid=SID, parent=None, clocks=True):
    return {'id': sid, 'parentID': parent, 'title': 'Untrusted display title',
            'metadata': {'program': '[ap:WRONG1]', 'role': 'manager', 'socket': '[ap:WRONG2]'},
            'location': {'directory': '/not an attribution source'},
            'time': {'created': AT, 'updated': AT, 'idle': AT} if clocks else {}}


def message(text='Native OpenCode prompt'):
    return {'id': 'msg_native', 'type': 'user', 'text': text, 'time': {'created': AT}}


def managed(sid, **fields):
    return {'id': sid, 'program': PROGRAM, 'role': 'worker', 'socket': '[ap:SOCKET]',
            'parent': None, **fields}


def copy(world, selection=None):
    return h.archive(world.con, h.Selection() if selection is None else selection,
                     sources=world.sources, room=world.room, settings=world.settings)


def row(world, key=CC):
    return world.con.execute('SELECT * FROM sessions WHERE key=?', (key,)).fetchone()


def test_capture_reads_room_not_host_list_or_telemetry(world):
    transcript(world)
    world.room.rows[CC_ID] = managed(CC_ID)
    world.room.rows[SID] = managed(SID)
    world.room.names = [{'subject': 'session:' + CC_ID, 'value': 'Chosen Claude name'},
                        {'subject': 'session:' + SID, 'value': 'Chosen OpenCode name'}]
    world.client.infos = [info()]
    world.client.messages[SID] = [message()]
    result = copy(world)
    assert result['archived'] == 2 and not result['failures']
    assert ('session', CC_ID, False) in world.room.calls
    assert ('chain', [SID]) in world.room.calls
    assert ('marks', 'name', 'second page') in world.room.calls
    for key, chosen in ((CC, 'Chosen Claude name'), (OC, 'Chosen OpenCode name')):
        stored = row(world, key)
        assert stored['program_core'] == 'ABC123' and stored['role'] == 'worker'
        assert stored['chosen_name'] == chosen
        assert stored['cwd'] is None and stored['telemetry_json'] is None
        assert stored['manager_session'] is None and stored['outcome'] is None
    units = list(world.con.execute('SELECT * FROM units'))
    assert len(units) == 1 and units[0]['sealed_at'] is None and units[0]['seal'] is None
    assert copy(world)['unchanged'] == 2


def test_no_session_times_mtime_fallback_or_epoch_zero_synthesis_routes_unknown_period(world):
    path = transcript(world, [{'type': 'user', 'uuid': 'clockless',
                               'message': {'content': 'No native clock'}}])
    os.utime(path, (10, 10))
    world.client.infos = [info(clocks=False)]
    world.client.messages[SID] = []
    result = copy(world)
    assert result['archived'] == 2
    for key in (CC, OC):
        stored = row(world, key)
        assert stored['created_at'] is None and stored['last_at'] is None
        assert h.period_for(stored['created_at']) == 'unknown'
        assert h.original_path(world.settings, stored).parent.name == 'unknown'
    exported = h.export_archive(world.con, world.settings)
    assert [item['period'] for item in exported['exported']] == ['unknown']
    assert not list(Path(world.settings.export_dir).glob('*1970*'))
    assert all(unit['first_at'] is None and unit['last_at'] is None
               for unit in world.con.execute('SELECT * FROM units'))


def test_no_clean_original_temps_24h_mtime_sweep(world):
    folder = Path(world.settings.originals_dir) / '2026-10'
    folder.mkdir(parents=True)
    old = folder / '.old.tmp'
    old.write_bytes(b'an earlier interrupted publication')
    os.utime(old, (1, 1))
    result = h.sweep(world.con, world.settings, sources=world.sources, room=world.room)
    assert result['archived'] == 0
    assert old.read_bytes() == b'an earlier interrupted publication'
    assert not hasattr(h, '_clean_original_temps')


@pytest.mark.parametrize('damage', ['gzip', 'json', 'header', 'line'])
def test_export_archive_refuses_unreadable_existing_period_image_never_overwrites(world, damage, monkeypatch):
    transcript(world)
    copy(world)
    path = h.export_path(world.settings, AT)
    path.parent.mkdir(parents=True, exist_ok=True)
    data = {'gzip': b'not gzip', 'json': gzip.compress(b'{\n'),
            'header': gzip.compress(b'{}\n'),
            'line': gzip.compress(b'{"type":"header","through":0}\n{"type":"alien"}\n')}[damage]
    path.write_bytes(data)
    replacements = []
    original = h.os.replace

    def replace(source, target):
        replacements.append(Path(target))
        return original(source, target)

    monkeypatch.setattr(h.os, 'replace', replace)
    result = h.export_archive(world.con, world.settings)
    assert result['failures'] and not result['exported']
    assert path.read_bytes() == data and path not in replacements
    with pytest.raises((OSError, ValueError, EOFError)):
        h.export_header(path)
    assert not list(path.parent.glob('*.tmp'))


def test_claude_subagent_attribution_zero_role_cwd_and_archival_only(world):
    transcript(world)
    child = jsonl(world.projects / 'project' / NATIVE / 'subagents/agent-child.jsonl',
                  [prompt(cwd='/not managed', role='manager', program='WRONG1')])
    child.with_suffix('.meta.json').write_text(json.dumps({
        'description': 'Display description', 'agentType': 'conductor', 'socket': '[ap:WRONG2]'}))
    world.room.rows[CC_ID] = managed(CC_ID)
    assert copy(world)['archived'] == 2
    stored = row(world, CC + '/agent-child')
    for field in ('role', 'socket', 'cwd', 'chosen_name', 'manager_session', 'close_reason', 'outcome'):
        assert stored[field] is None
    assert stored['kind'] == 'subagent' and stored['is_subagent'] == 1
    assert stored['agent_id'] == 'child' and stored['parent_key'] == CC
    assert stored['program_core'] == 'ABC123'
    assert json.loads(stored['source_json']) == {
        'kind': 'claude_subagent', 'parent_uuid': NATIVE, 'agent_id': 'child'}
    assert stored['title'] == 'Display description'


def test_normalize_role_none_stays_none_for_subagent_kind():
    assert h.normalize_role(None, kind='subagent') == (None, None)
    assert h.normalize_role('', kind='subagent') == (None, None)
    assert h.normalize_role('Worker') == ('worker', None)
    with pytest.raises(ValueError):
        h.normalize_role('invented role')


def test_unreadable_optional_subagent_metadata_does_not_drop_conversation_bytes(world):
    transcript(world)
    child = jsonl(world.projects / 'project' / NATIVE / 'subagents/agent-native.jsonl',
                  [prompt('The native conversation still exists')])
    child.with_suffix('.meta.json').write_text('{')
    result = copy(world)
    assert result['archived'] == 2 and result['failed'] == 0
    stored, turns = h.stored_turns(world.con, CC + '/agent-native')
    assert turns[0]['text'] == 'The native conversation still exists'
    assert json.loads(stored['notes_json'])['metadata_error']
    assert result['facts_error'][0]['source'] == 'optional Claude metadata'


def test_opencode_session_chain_unrowed_child_copies_no_role_socket_or_cwd(world):
    child = 'ses_child12345678'
    world.client.infos = [info(child, SID), info()]
    world.client.messages = {child: [message()], SID: [message()]}
    world.room.rows[SID] = managed(SID)
    assert copy(world)['archived'] == 2
    stored = row(world, 'opencode:' + child)
    assert stored['program_core'] == 'ABC123' and stored['parent_key'] == OC
    assert stored['kind'] == 'subagent'
    assert all(stored[field] is None for field in ('role', 'socket', 'cwd'))
    assert ('chain', [child, SID]) in world.room.calls
    assert json.loads(stored['source_json']) == {
        'kind': 'opencode_session', 'id': child, 'parentID': SID}


def test_no_sweep_idle_hours_no_capture_incomplete_no_refresh_seals(world):
    path = transcript(world)
    result = h.capture(world.con, world.settings, sources=world.sources, room=world.room)
    assert result['archived'] == 1
    before = row(world)['body_sha256']
    with path.open('ab') as output:
        output.write(b'{"unfinished":')
    for _ in range(2):
        result = h.capture(world.con, world.settings, sources=world.sources, room=world.room)
        assert result['incomplete'] == [CC] and not result['failed']
        assert row(world)['body_sha256'] == before
    assert 'idle' not in h.Selection.__dataclass_fields__
    assert not hasattr(h, 'refresh_seals') and not hasattr(h, 'CAPTURE_TORN_LIMIT_MS')
    assert world.con.execute("SELECT value FROM meta WHERE key='capture_incomplete'").fetchone() is None
    with pytest.raises(SystemExit):
        h.parser().parse_args(['archive', '--idle', '24'])


def test_opencode_404_is_failure_not_gone(world):
    world.client.infos = [info()]
    world.client.messages[SID] = [message()]
    copy(world)
    h.export_archive(world.con, world.settings)
    world.client.error = oc_client.OpenCodeError(404, 'not found', 'disappeared')
    world.client.infos[0]['time']['updated'] += 1
    result = h.capture(world.con, world.settings, sources=world.sources, room=world.room)
    assert result['failed'] == 1 and result['failures'][0]['code'] == 'opencode_http_404'
    assert 'gone' not in result
    assert h.verified(OC, con=world.con, settings=world.settings,
                      sources=world.sources) == (False, 'source-unreadable')


def test_archive_attribution_never_decides_trim_or_live_state(world):
    transcript(world)
    world.room.rows[CC_ID] = managed(CC_ID)
    copy(world)
    world.room.rows.clear()
    path = world.projects / 'project' / (NATIVE + '.jsonl')
    jsonl(path, [prompt('A changed native prompt')])
    assert copy(world)['archived'] == 1
    stored = row(world)
    assert stored['program_core'] is None and stored['role'] is None
    assert stored['unit_key'] == 'session:' + CC
    assert json.loads(stored['source_json']) == {'kind': 'claude_transcript'}
    assert stored['socket'] is None


def test_no_prefix_engine_lookup(world):
    transcript(world)
    copy(world)
    assert [item['key'] for item in h.conversation_rows(world.con, sid=CC_ID)] == [CC]
    assert [item['key'] for item in h.conversation_rows(world.con, sid=CC)] == [CC]
    assert h._restore_key(CC_ID, world.con) == CC
    assert h._restore_key(CC, world.con) == CC
    assert 'startswith' not in inspect.getsource(h.conversation_rows)
    assert 'startswith' not in inspect.getsource(h._restore_key)


def test_settings_refuses_malformed_json_and_no_env_or_mark_storage(tmp_path, monkeypatch):
    bad = tmp_path / 'bad.json'
    bad.write_text('{')
    with pytest.raises(json.JSONDecodeError):
        oc_history_settings.load(path=bad)
    monkeypatch.setenv('OC_SESSION_HISTORY_CONFIG', str(bad))
    settings = oc_history_settings.load()
    assert str(tmp_path) in settings.archive_path
    assert not hasattr(oc_history_settings, 'MARK_STORAGE')
    assert not hasattr(oc_history_settings, 'mark_path')


def test_antigravity_capture_uses_agy_records_as_sole_archive_writer_and_records_fact(world, tmp_path, monkeypatch):
    sid, key = 'agy-' + NATIVE, 'antigravity:agy-' + NATIVE
    path = jsonl(tmp_path / 'recorded/transcript_full.jsonl', [
        {'step_index': 1, 'type': 'USER_INPUT', 'source': 'USER_EXPLICIT',
         'created_at': '2026-10-01T12:34:56.789Z', 'content': 'Neon prompt'},
        {'step_index': 2, 'type': 'PLANNER_RESPONSE', 'source': 'MODEL',
         'created_at': '2026-10-01T12:35:00Z', 'content': 'Neon answer', 'status': 'DONE'}])
    world.room.rows[sid] = managed(sid, transcript_path=str(path), engine_session_id=ENGINE_NATIVE)
    seen = []
    decoder = h.agy_records.read_conversation

    def read(*args, **kwargs):
        seen.append((args, kwargs))
        return decoder(*args, **kwargs)

    monkeypatch.setattr(h.agy_records, 'read_conversation', read)
    result = copy(world, h.Selection(sessions={key}))
    assert result['archived'] == 1 and not result['failures'] and not result['unresolved']
    assert seen[0][0] == (str(path),) and seen[0][1]['retained'] is None
    assert [turn['text'] for turn in h.stored_turns(world.con, key)[1]] == ['Neon prompt', 'Neon answer']
    assert json.loads(row(world, key)['source_json']) == {'kind': 'antigravity_transcript'}
    assert not list(tmp_path.rglob('*.tar.gz'))


def _make_f2_store():
    from engine.mark import schema as mark_schema
    from engine.purge import ensure as ensure_purge
    from engine.state import schema as state_schema
    from engine.store import Store

    store = Store.memory()
    state_schema.ensure(store)
    mark_schema.ensure(store)
    ensure_purge(store)
    return store


def _seed_store_session(
    store,
    sid,
    *,
    engine='antigravity',
    program=None,
    program_kind='freestanding',
    engine_session_id=None,
    transcript_path=None,
    close_requested_at=None,
    role='worker',
    socket=None,
):
    with store.write('state') as tx:
        tx.execute(
            'INSERT INTO sessions ('
            'id, engine, program, role, generation, holds_seat, covered_seq, '
            'started_at, close_requested_at, engine_session_id, program_kind, '
            'transcript_path, socket, close_on_done'
            ') VALUES (?, ?, ?, ?, 1, 0, 0, 100.0, ?, ?, ?, ?, ?, 0)',
            (
                sid, engine, program, role, close_requested_at,
                engine_session_id, program_kind, transcript_path, socket,
            ),
        )


def test_complete_neon_inventory_uses_open_sessions_then_paginated_purges_active_closing_race(world, tmp_path):
    open_sid = 'agy-' + NATIVE
    racing_sid = 'agy-22222222-2222-4333-8444-555555555555'
    closed_sid = 'agy-33333333-2222-4333-8444-555555555555'
    null_path_sid = 'agy-44444444-2222-4333-8444-555555555555'
    open_path = jsonl(tmp_path / 'open/transcript_full.jsonl', [
        {'step_index': 1, 'type': 'USER_INPUT', 'source': 'USER_EXPLICIT',
         'created_at': '2026-10-01T12:34:56.789Z', 'content': 'Open prompt'}])
    racing_path = jsonl(tmp_path / 'racing/transcript_full.jsonl', [
        {'step_index': 1, 'type': 'USER_INPUT', 'source': 'USER_EXPLICIT',
         'created_at': '2026-10-01T12:35:00Z', 'content': 'Racing prompt'}])
    closed_path = jsonl(tmp_path / 'closed/transcript_full.jsonl', [
        {'step_index': 1, 'type': 'USER_INPUT', 'source': 'USER_EXPLICIT',
         'created_at': '2026-10-01T12:36:00Z', 'content': 'Closed prompt'}])

    open_row = managed(open_sid, transcript_path=str(open_path), engine_session_id=ENGINE_NATIVE)
    racing_row = managed(racing_sid, transcript_path=str(racing_path),
                         engine_session_id='bbbbbbbb-bbbb-4ccc-8ddd-eeeeeeeeeeee')
    closed_row = managed(closed_sid, transcript_path=str(closed_path),
                         engine_session_id='cccccccc-bbbb-4ccc-8ddd-eeeeeeeeeeee')
    null_row = managed(null_path_sid, transcript_path=None,
                       engine_session_id='dddddddd-bbbb-4ccc-8ddd-eeeeeeeeeeee')

    world.room.rows = {
        open_sid: open_row,
        racing_sid: racing_row,
        closed_sid: closed_row,
        null_path_sid: null_row,
    }
    world.room.open_neon = [open_row, racing_row]
    world.room.active_purges = [
        {'target': 'foreign:antigravity:' + ENGINE_NATIVE, 'engine': 'antigravity', 'state': 'deleting'},
        {'target': CC_ID, 'engine': 'claude', 'state': 'pending'},
        {'target': closed_sid, 'engine': 'antigravity', 'state': 'pending'},
        {'target': null_path_sid, 'engine': 'antigravity', 'state': 'pending'},
    ]

    # Simulate racing_sid closing right after open_sessions returns (moving into purges_active).
    def close_mid_inventory():
        world.room.active_purges.append({'target': racing_sid, 'engine': 'antigravity', 'state': 'pending'})

    world.room.on_open_sessions = close_mid_inventory

    result = copy(world)
    assert result['unresolved'] == []
    assert result['failed'] == 0
    assert result['archived'] == 3
    assert set(result['written']) == {
        'antigravity:' + open_sid,
        'antigravity:' + racing_sid,
        'antigravity:' + closed_sid,
    }
    # Null transcript_path row stays honestly uncaptured with zero error.
    assert row(world, 'antigravity:' + null_path_sid) is None
    # Verify exact call ordering: open_sessions(engine='antigravity', live=False) BEFORE purges_active.
    call_kinds = [call[0] for call in world.room.calls]
    open_idx = call_kinds.index('open_sessions')
    purge_idx = call_kinds.index('purges_active')
    assert open_idx < purge_idx
    assert ('open_sessions', 'antigravity', False) in world.room.calls
    # Foreign and Claude purge rows skipped; racing_sid already seen in open_sessions so not re-fetched.
    session_lookups = [call[1] for call in world.room.calls if call[0] == 'session']
    assert closed_sid in session_lookups
    assert null_path_sid in session_lookups
    assert racing_sid not in session_lookups
    assert CC_ID not in session_lookups


def test_capture_neon_writes_history_captures_upserts_and_uses_zero_ofd_lock_on_ordinary_capture(world, tmp_path):
    from engine.room import Room as RealRoom

    store = _make_f2_store()
    try:
        sid = 'agy-' + NATIVE
        key = 'antigravity:' + sid
        tpath = jsonl(tmp_path / 'brain' / ENGINE_NATIVE / 'transcript_full.jsonl', [
            {'step_index': 1, 'type': 'USER_INPUT', 'source': 'USER_EXPLICIT',
             'created_at': '2026-10-01T12:34:56.789Z', 'content': 'Turn 1'}])
        _seed_store_session(store, sid, engine='antigravity', engine_session_id=ENGINE_NATIVE,
                            transcript_path=str(tpath))
        real_room = RealRoom.over(store)

        # Hold an active SQLite write transaction on a separate conversation DB to prove
        # ordinary live capture never takes F_OFD_SETLK and succeeds while live agy holds C.db.
        conv_db = tmp_path / 'conversations' / (ENGINE_NATIVE + '.db')
        conv_db.parent.mkdir(parents=True)
        holder = sqlite3.connect(str(conv_db), isolation_level=None)
        holder.execute('CREATE TABLE t(x)')
        holder.execute('BEGIN EXCLUSIVE')
        try:
            cap1 = h.capture_neon(
                sid,
                source_path=tpath,
                engine_session_id=ENGINE_NATIVE,
                con=world.con,
                settings=world.settings,
                room=real_room,
                store=store,
                caller='job:oc-history-capture',
                under_purge_lock=False,
            )
            assert cap1['status'] == 'captured' and cap1['written'] is True
            hc1 = real_room.history_capture(sid)
            assert hc1['ok'] is True
            assert hc1['data']['status'] == 'captured'
            assert hc1['data']['source_path'] == str(tpath)
            assert hc1['data']['source_size'] == tpath.stat().st_size
            assert hc1['data']['source_sha256'] == hashlib.sha256(tpath.read_bytes()).hexdigest()
            assert hc1['data']['archive_key'] == key
            assert hc1['data']['body_sha256'] == row(world, key)['body_sha256']
            assert hc1['data']['recorded_by'] == 'job:oc-history-capture'

            # Append turn 2 and re-capture -> upserts history_captures with updated size/sha256/body_sha256.
            with tpath.open('ab') as fh:
                fh.write((json.dumps({
                    'step_index': 2, 'type': 'PLANNER_RESPONSE', 'source': 'MODEL',
                    'created_at': '2026-10-01T12:35:10Z', 'content': 'Turn 2', 'status': 'DONE',
                }) + '\n').encode())
            cap2 = h.capture_neon(
                sid,
                source_path=tpath,
                engine_session_id=ENGINE_NATIVE,
                con=world.con,
                settings=world.settings,
                room=real_room,
                store=store,
                caller='job:oc-history-capture',
                under_purge_lock=False,
            )
            assert cap2['written'] is True
            assert cap2['source_size'] > cap1['source_size']
            assert cap2['source_sha256'] != cap1['source_sha256']
            assert cap2['body_sha256'] != cap1['body_sha256']
            hc2 = real_room.history_capture(sid)
            assert hc2['data']['source_sha256'] == cap2['source_sha256']
            assert hc2['data']['body_sha256'] == cap2['body_sha256']

            # Simulate crash between archive.sqlite3 commit and history_captures commit:
            # delete history_captures row, rerun capture -> idempotently confirms archive & commits row.
            with store.write('purge') as tx:
                tx.execute('DELETE FROM history_captures WHERE session_id = ?', (sid,))
            assert real_room.history_capture(sid)['ok'] is False
            cap3 = h.capture_neon(
                sid,
                source_path=tpath,
                engine_session_id=ENGINE_NATIVE,
                con=world.con,
                settings=world.settings,
                room=real_room,
                store=store,
                caller='job:oc-history-sweep',
                under_purge_lock=True,
            )
            assert cap3['written'] is False  # archive.sqlite3 already matched
            hc3 = real_room.history_capture(sid)
            assert hc3['ok'] is True and hc3['data']['body_sha256'] == cap2['body_sha256']
        finally:
            holder.rollback()
            holder.close()

        # Failed capture writes NO history_captures row and raises typed NeonCaptureError.
        bad_sid = 'agy-99999999-2222-4333-8444-555555555555'
        _seed_store_session(store, bad_sid, engine='antigravity', engine_session_id=None)
        with pytest.raises(h.NeonCaptureError) as missing_err:
            h.capture_neon(bad_sid, source_path=tmp_path / 'does-not-exist.jsonl',
                           con=world.con, settings=world.settings, room=real_room, store=store,
                           under_purge_lock=True)
        assert missing_err.value.code == 'capture_source_missing'
        assert real_room.history_capture(bad_sid)['ok'] is False

        bad_jsonl = tmp_path / 'broken.jsonl'
        bad_jsonl.write_bytes(b'{"not valid\n')
        with pytest.raises(h.NeonCaptureError) as decode_err:
            h.capture_neon(bad_sid, source_path=bad_jsonl,
                           con=world.con, settings=world.settings, room=real_room, store=store,
                           under_purge_lock=True)
        assert decode_err.value.code == 'capture_decode_failed'
        assert real_room.history_capture(bad_sid)['ok'] is False
    finally:
        store.close()


def test_compact_month_refuses_open_or_non_purged_owners_and_admits_once_all_purged(world, tmp_path):
    from engine.room import Room as RealRoom

    store = _make_f2_store()
    try:
        sid_a = 'agy-' + NATIVE
        sid_b = 'agy-55555555-2222-4333-8444-555555555555'
        caller_sid = 'ses_caller_open_0001'
        tpath = jsonl(tmp_path / 'shared/transcript_full.jsonl', [
            {'step_index': 1, 'type': 'USER_INPUT', 'source': 'USER_EXPLICIT',
             'created_at': '2026-10-01T12:34:56.789Z', 'content': 'Shared Neon prompt'}])
        _seed_store_session(store, caller_sid, engine='opencode', close_requested_at=None)
        _seed_store_session(store, sid_a, engine='antigravity', engine_session_id=ENGINE_NATIVE,
                            transcript_path=str(tpath), close_requested_at=None)
        _seed_store_session(store, sid_b, engine='antigravity', engine_session_id=ENGINE_NATIVE,
                            transcript_path=str(tpath), close_requested_at=200.0)
        real_room = RealRoom.over(store)

        h.capture_neon(sid_a, source_path=tpath, engine_session_id=ENGINE_NATIVE,
                       con=world.con, settings=world.settings, room=real_room, store=store,
                       env={'OPENCODE_SESSION_ID': caller_sid})
        key_a = 'antigravity:' + sid_a
        # 1. Refused before export exists.
        res_unexported = h.compact_month('2026-10', con=world.con, settings=world.settings,
                                         room=real_room, store=store)
        assert res_unexported['ok'] is False and res_unexported['dropped'] == 0
        assert any('export_unverified' in item['reason'] for item in res_unexported['held'])

        # Export the month.
        assert h.export_archive(world.con, world.settings)['failures'] == []

        # 2. Refused while owner sid_a is still open.
        res_open = h.compact_month('2026-10', con=world.con, settings=world.settings,
                                   room=real_room, store=store)
        assert res_open['ok'] is False and res_open['dropped'] == 0
        assert any('session_open' in item['reason'] for item in res_open['held'])
        assert world.con.execute('SELECT count(*) FROM bodies WHERE key=?', (key_a,)).fetchone()[0] == 1

        # 3. Close sid_a and mark sid_a purged, while sibling owner sid_b is still pending -> still refused!
        with store.write(('purge', 'state')) as tx:
            tx.execute('UPDATE sessions SET close_requested_at=300.0 WHERE id=?', (sid_a,))
            tx.execute(
                "INSERT INTO purges (target, engine, engine_session_id, state, plan_count, members_json) "
                "VALUES (?, 'antigravity', ?, 'purged', 1, '[]')",
                (sid_a, ENGINE_NATIVE),
            )
            tx.execute(
                "INSERT INTO purges (target, engine, engine_session_id, state, plan_count) "
                "VALUES (?, 'antigravity', ?, 'pending', 0)",
                (sid_b, ENGINE_NATIVE),
            )
        res_sibling = h.compact_month('2026-10', con=world.con, settings=world.settings,
                                      room=real_room, store=store)
        assert res_sibling['ok'] is False and res_sibling['dropped'] == 0
        assert any('owner_not_purged' in item['reason'] for item in res_sibling['held'])
        assert world.con.execute('SELECT count(*) FROM bodies WHERE key=?', (key_a,)).fetchone()[0] == 1

        # 4. Mark sibling owner sid_b purged as well -> admitted! (Also verify I-3 caller check).
        with store.write('purge') as tx:
            tx.execute(
                "UPDATE purges SET state='purged', members_json='[]' WHERE target=?",
                (sid_b,),
            )
        from engine.state import StateRefused
        with pytest.raises(StateRefused):
            h.compact_month('2026-10', con=world.con, settings=world.settings,
                            room=real_room, store=store, require_caller=True, env={})
        res_ok = h.compact_month('2026-10', con=world.con, settings=world.settings,
                                 room=real_room, store=store, require_caller=True,
                                 env={'OPENCODE_SESSION_ID': caller_sid})
        assert res_ok['ok'] is True and res_ok['dropped'] == 1 and res_ok['keys'] == [key_a]
        assert world.con.execute('SELECT count(*) FROM bodies WHERE key=?', (key_a,)).fetchone()[0] == 0
    finally:
        store.close()


def test_no_l1_history_classifier_or_backfill_turns_preserves_precutover_v4_readonly(world, tmp_path):
    transcript(world)
    copy(world)
    stored, turns = h.stored_turns(world.con, CC)
    assert not any('author_kind' in item or 'segments' in item for item in turns)
    assert world.con.execute('SELECT count(*) FROM session_turns').fetchone()[0] == 0
    legacy = [{**turns[0], 'author_kind': 'dan', 'segments': [
        {'kind': 'said', 'start': 0, 'end': len(turns[0]['text']), 'item_key': None}]}]
    raw = h.compact(legacy).encode()
    world.con.execute('UPDATE bodies SET body=? WHERE key=?', (zlib.compress(raw), CC))
    world.con.execute('UPDATE sessions SET archive_version=4,body_sha256=? WHERE key=?',
                      (hashlib.sha256(raw).hexdigest(), CC))
    legacy_row = (CC, 0, 'input-1', 'user', AT, None, 'dan', '[]')
    world.con.execute('INSERT INTO session_turns VALUES (?,?,?,?,?,?,?,?)', legacy_row)
    before = world.con.execute('SELECT body FROM bodies WHERE key=?', (CC,)).fetchone()[0]
    assert copy(world)['unchanged'] == 1
    assert world.con.execute('SELECT body FROM bodies WHERE key=?', (CC,)).fetchone()[0] == before
    assert h.export_archive(world.con, world.settings)['failures'] == []
    target = tmp_path / 'rebuilt/archive.sqlite3'
    h.rebuild(world.settings.export_dir, target)
    rebuilt = h.open_archive(target, readonly=True)
    try:
        assert h.stored_turns(rebuilt, CC)[1] == legacy
        assert tuple(rebuilt.execute('SELECT * FROM session_turns').fetchone()) == legacy_row
    finally:
        rebuilt.close()
    assert not hasattr(h, 'classify_turn_metadata') and not hasattr(h, 'backfill_turns')


@pytest.mark.parametrize('origin,expected', [
    ({'commandMode': 'task-notification'}, 'task-notification'),
    ({'origin': {'kind': 'typed relay'}}, 'relay'),
    ({}, None),
])
def test_reduce_claude_uses_typed_queued_delivery_no_prose_steer_classifier(tmp_path, origin, expected):
    path = jsonl(tmp_path / 'native.jsonl', [{
        'type': 'attachment', 'uuid': 'attachment-1', 'attachment': {
            'type': 'queued_command', 'prompt': 'A Manager-looking steer is still just text',
            'source_uuid': 'native-input', 'delivery_id': 'delivery-1', **origin}}])
    reduced = h.reduce_claude(path)
    assert reduced.turns[0]['text'] == 'A Manager-looking steer is still just text'
    assert reduced.turns[0]['id'] == 'native-input'
    assert reduced.turns[0].get('origin') == expected
    assert claude_records.queued_delivery({
        'type': 'attachment', 'attachment': {'type': 'queued_command', 'prompt': 'words', **origin}
    })['origin'] == expected


def test_history_locks_nonblocking_busy_or_blocking_os_flock_no_sleep_poll(world, monkeypatch):
    path = Path(world.settings.lock_dir) / h.HISTORY_LOCK_NAME
    path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(path, os.O_RDWR | os.O_CREAT, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        with pytest.raises(h.HistoryBusy):
            with h.history_lock(world.settings, 'capture'):
                pytest.fail('a held unified history lock was admitted')
    finally:
        os.close(fd)
    modes, actual = [], h.fcntl.flock

    def observe(fd, mode):
        modes.append(mode)
        return actual(fd, mode)

    monkeypatch.setattr(h.fcntl, 'flock', observe)
    with h.history_lock(world.settings, 'sweep', blocking=True):
        pass
    acquisitions = [mode for mode in modes if mode != fcntl.LOCK_UN]
    assert acquisitions == [fcntl.LOCK_EX]
    assert not hasattr(h, 'HISTORY_CAPTURE_LOCK_NAME')
    assert not hasattr(h, 'HISTORY_MAINTENANCE_LOCK_NAME')
    assert not hasattr(h, 'history_capture_lock')
    assert 'sleep' not in inspect.getsource(h._history_file_lock)
    assert 'wait_seconds' not in inspect.signature(h.history_lock).parameters


def test_reducer_split_answers_and_tool_outputs_are_not_archived(tmp_path):
    path = jsonl(tmp_path / 'native.jsonl', [
        prompt(),
        {'type': 'assistant', 'uuid': 'fragment-1', 'message': {
            'id': 'answer-1', 'model': 'native model', 'content': [
                {'type': 'thinking', 'thinking': 'Not History text'},
                {'type': 'tool_use', 'id': 'tool-1', 'name': 'read', 'input': {'path': 'file'}}]}},
        {'type': 'assistant', 'uuid': 'fragment-2', 'message': {
            'id': 'answer-1', 'content': [{'type': 'text', 'text': 'Answer text'}]}},
        {'type': 'user', 'uuid': 'result-1', 'message': {'content': [
            {'type': 'tool_result', 'tool_use_id': 'tool-1', 'content': 'Not archived output'}]}}
    ])
    turns = h.reduce_claude(path).turns
    assert len(turns) == 2 and turns[1]['text'] == 'Answer text'
    assert turns[1]['tools'][0]['status'] == 'ok'
    assert 'Not History text' not in h.compact(turns) and 'Not archived output' not in h.compact(turns)


def test_body_session_unit_transaction_rolls_back_together(world):
    transcript(world)
    world.con.execute("CREATE TRIGGER refuse_body BEFORE INSERT ON bodies BEGIN SELECT RAISE(ABORT,'test abort'); END")
    result = copy(world)
    assert result['failed'] == 1
    assert all(world.con.execute('SELECT count(*) FROM ' + table).fetchone()[0] == 0
               for table in ('sessions', 'bodies', 'units'))


def test_trimmed_and_older_capture_cannot_replace_a_newer_copy(world):
    path = transcript(world)
    copy(world)
    stored = dict(row(world))
    reduced = h.reduce_claude(path)
    newer_witness = json.loads(reduced.witness)
    newer_witness['mtime_ns'] += 100
    world.con.execute('UPDATE sessions SET witness=? WHERE key=?',
                      (h.compact(newer_witness, sort_keys=True), CC))
    assert h.write_session(world.con, stored, reduced, settings=world.settings) is False
    world.con.execute('UPDATE sessions SET pruned_at=1 WHERE key=?', (CC,))
    assert h.write_session(world.con, stored, reduced, settings=world.settings) is False


def test_optional_fact_errors_are_explicit_and_body_capture_continues(world, monkeypatch):
    errors = []

    def broken(*args, **kwargs):
        raise RuntimeError('optional facts are unavailable')

    reader = SimpleNamespace(claude_facts=broken)
    path = transcript(world)
    assert REAL_COMPACT_FACTS('claude', CC, path=path, errors=errors, facts_reader=reader) is None
    assert errors == [{'key': CC, 'error': 'RuntimeError: optional facts are unavailable'}]
    monkeypatch.setattr(h, 'compact_facts', lambda *args, **kwargs: REAL_COMPACT_FACTS(
        *args, **kwargs, facts_reader=reader))
    result = copy(world)
    assert result['archived'] == 1 and not result['failures'] and result['facts_error']


@pytest.mark.xfail(reason='Unit 9 must rebuild usage facts without the deleted engine.meta reader', strict=True)
def test_usage_facts_owner_import_is_pending_unit9():
    import usage_db_turns
    assert not hasattr(usage_db_turns, 'host_receipts')


def test_real_room_multipage_pagination_for_names_and_purges_active(tmp_path):
    """Prove _room_names, _neon_inventory_from_room, _page_active_rowed_purges, and _program_mark_kinds
    traverse real Room._answer(has_more, next_cursor) pages on a tmp_path Store without truncation."""
    import history_trim as trim
    from engine.mark import schema as mark_schema
    from engine.purge import ensure as ensure_purge
    from engine.room import Room as RealRoom
    from engine.state import schema as state_schema
    from engine.store import Store

    store = Store.open(create=True)
    try:
        state_schema.ensure(store)
        mark_schema.ensure(store)
        ensure_purge(store)
        # Seed 105 name marks (> limit=100) and 205 closed Neon sessions + active purges (> limit=200).
        with store.write('mark') as tx:
            for i in range(105):
                tx.execute(
                    "INSERT INTO mark_marks (subject, kind, value, set_at) VALUES (?, 'name', ?, 100.0)",
                    (f'session:ses_named_{i:03d}', f'Title {i:03d}'),
                )
            tx.execute(
                "INSERT INTO mark_marks (subject, kind, value, set_at) VALUES ('program:[ap:PROG99]', 'keep', '1', 100.0)"
            )
        with store.write(('purge', 'state')) as tx:
            for i in range(205):
                sid = f'agy-{i:08x}-2222-4333-8444-555555555555'
                tx.execute(
                    'INSERT INTO sessions (id, engine, role, generation, holds_seat, covered_seq, '
                    'started_at, close_requested_at, program_kind, close_on_done) '
                    "VALUES (?, 'antigravity', 'worker', 1, 0, 0, 100.0, 200.0, 'freestanding', 0)",
                    (sid,),
                )
                tx.execute(
                    "INSERT INTO purges (target, engine, engine_session_id, state, plan_count) "
                    "VALUES (?, 'antigravity', NULL, 'pending', 0)",
                    (sid,),
                )
        real_room = RealRoom.over(store)

        names = h._room_names(real_room)
        assert len(names) == 105 and names['ses_named_104'] == 'Title 104'

        neon_inv = h._neon_inventory_from_room(real_room)
        assert len(neon_inv) == 205

        active_rowed = trim._page_active_rowed_purges(real_room)
        assert len(active_rowed) == 205

        failures = []
        prog_marks = trim._program_mark_kinds(real_room, '[ap:PROG99]', failures)
        assert failures == [] and prog_marks == {'keep'}
    finally:
        store.close()


def test_wo1_default_capture_and_sweep_open_writable_store_when_room_is_readonly(world, tmp_path):
    """WO-1 (F24): capture() and sweep() with room=None, engine_store=None use real Room.open()
    (Store.reader, read_only=True) and open a dedicated writable Store.open() for history_captures."""
    from engine.mark import schema as mark_schema
    from engine.purge import ensure as ensure_purge
    from engine.room import Room as RealRoom
    from engine.state import schema as state_schema
    from engine.store import Store

    store = Store.open(create=True)
    state_schema.ensure(store)
    mark_schema.ensure(store)
    ensure_purge(store)
    caller_sid = 'ses_wo1_caller_open'
    sid = 'agy-' + NATIVE
    key = 'antigravity:' + sid
    tpath = jsonl(tmp_path / 'brain' / ENGINE_NATIVE / 'transcript_full.jsonl', [
        {'step_index': 1, 'type': 'USER_INPUT', 'source': 'USER_EXPLICIT',
         'created_at': '2026-10-01T12:34:56.789Z', 'content': 'Default path turn 1'}])
    _seed_store_session(store, caller_sid, engine='opencode', close_requested_at=None)
    _seed_store_session(
        store, sid, engine='antigravity', engine_session_id=ENGINE_NATIVE,
        transcript_path=str(tpath), close_requested_at=None,
    )
    store.close()

    # Verify default Room.open() really returns a read_only Store.
    ro_check = RealRoom.open()
    try:
        assert getattr(ro_check.store, 'read_only', False) is True
    finally:
        ro_check.store.close()

    caller_env = {'OPENCODE_SESSION_ID': caller_sid}
    default_sources = h.Sources(world.projects, opencode=world.client)
    cap_res = h.capture(
        world.con, world.settings, sources=default_sources, room=None, engine_store=None,
        require_caller=True, env=caller_env,
    )
    assert cap_res['failed'] == 0, cap_res['failures']
    assert cap_res['archived'] == 1
    assert cap_res['state'] == 'ok'

    ro_after_cap = RealRoom.open()
    try:
        hc1 = ro_after_cap.history_capture(sid)
        assert hc1['ok'] is True
        assert hc1['data']['status'] == 'captured'
        assert hc1['data']['recorded_by'] == caller_sid
        assert hc1['data']['archive_key'] == key
        assert hc1['data']['source_sha256'] == hashlib.sha256(tpath.read_bytes()).hexdigest()
        assert hc1['data']['body_sha256'] == row(world, key)['body_sha256']
    finally:
        ro_after_cap.store.close()

    # Append a second turn and verify sweep() with room=None, engine_store=None also succeeds.
    with tpath.open('ab') as fh:
        fh.write((json.dumps({
            'step_index': 2, 'type': 'PLANNER_RESPONSE', 'source': 'MODEL',
            'created_at': '2026-10-01T12:35:00Z', 'content': 'Default path turn 2', 'status': 'DONE',
        }) + '\n').encode())
    sweep_res = h.sweep(
        world.con, world.settings, sources=default_sources, room=None, engine_store=None,
        blocking=False, require_caller=True, env=caller_env,
    )
    assert sweep_res['failed'] == 0, sweep_res['failures']
    assert sweep_res['state'] == 'ok'

    ro_after_sweep = RealRoom.open()
    try:
        hc2 = ro_after_sweep.history_capture(sid)
        assert hc2['ok'] is True
        assert hc2['data']['source_sha256'] == hashlib.sha256(tpath.read_bytes()).hexdigest()
        assert hc2['data']['body_sha256'] == row(world, key)['body_sha256']
        assert hc2['data']['source_sha256'] != hc1['data']['source_sha256']
    finally:
        ro_after_sweep.store.close()


REAL_COMPACT_FACTS = h.compact_facts
