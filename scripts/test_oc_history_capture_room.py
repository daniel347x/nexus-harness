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
    def __init__(self, rows=None, names=None, *, open_neon=None, active_purges=None, captures=None, purges=None,
                 parked_neon=None):
        self.rows = {} if rows is None else rows
        self.parked_neon = [] if parked_neon is None else list(parked_neon)
        self.names = [] if names is None else names
        self.open_neon = [] if open_neon is None else list(open_neon)
        self.active_purges = [] if active_purges is None else list(active_purges)
        self.captures = {} if captures is None else dict(captures)
        self.purges = {} if purges is None else dict(purges)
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

    def marks(self, *, kind, limit, cursor, subject_prefix=None):
        self.calls.append(('marks', kind, cursor))
        names = self.names if subject_prefix is None else [
            row for row in self.names if str(row.get('subject', '')).startswith(subject_prefix)]
        if cursor is None and len(names) > 1:
            return answer(items=names[:1], has_more=True, next_cursor='second page')
        return answer(items=names[1:] if cursor is not None else names)

    def running_sessions(self, *, engine=None, live=True, **kwargs):
        self.calls.append(('running_sessions', engine, live))
        items = list(self.open_neon) if engine == 'antigravity' else []
        if self.on_open_sessions is not None:
            self.on_open_sessions()
        return answer(items=items)

    def stopped_sessions(self, *, engine=None, limit=200, cursor=None, live=True):
        self.calls.append(('stopped_sessions', engine, live))
        return answer(items=list(self.parked_neon) if engine == 'antigravity' else [])

    def purges_active(self, *, engine=None, rowed_only=False, limit=200, cursor=None):
        self.calls.append(('purges_active', limit, cursor))
        selected = [row for row in self.active_purges
                    if (engine is None or row["engine"] == engine)
                    and (not rowed_only or not row["target"].startswith("foreign:"))]
        idx = 0 if cursor is None else int(cursor)
        page_size = 1 if len(selected) > 1 else max(1, limit)
        chunk = selected[idx:idx + page_size]
        more = idx + page_size < len(selected)
        return answer(items=chunk, has_more=more, next_cursor=str(idx + page_size) if more else None)

    def history_capture(self, sid):
        self.calls.append(('history_capture', sid))
        return answer(self.captures[sid]) if sid in self.captures else not_found()

    def purge(self, target):
        self.calls.append(('purge', target))
        return answer(self.purges[target]) if target in self.purges else not_found()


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
        tx.execute(
            "UPDATE sessions SET live_state=?, last_activity_at=100.0, close_requested_at=NULL WHERE id=?",
            ('stopped' if close_requested_at is not None else 'running', sid),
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
    # Verify exact call ordering: logical-open open_sessions(engine='antigravity', live=False), then the parked
    # read, BEFORE purges_active (the set union of spec [ap:8A9S5O] rev 14).
    call_kinds = [call[0] for call in world.room.calls]
    open_idx = call_kinds.index('running_sessions')
    parked_idx = call_kinds.index('stopped_sessions')
    purge_idx = call_kinds.index('purges_active')
    assert open_idx < parked_idx < purge_idx
    assert ('running_sessions', 'antigravity', False) in world.room.calls
    assert ('stopped_sessions', 'antigravity', False) in world.room.calls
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
            tx.execute("UPDATE sessions SET live_state='stopped' WHERE id=?", (sid_a,))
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
    # 1. Exact witness match is idempotent False.
    assert h.write_session(world.con, stored, reduced, settings=world.settings) is False
    # 2. Legacy pruned_at no longer blocks write_session when a non-older witness arrives;
    #    archived_at advances past legacy pruned_at and pruned_at is cleared to NULL.
    old_pruned_at = h.now_ms() + 5_000
    older_witness = json.loads(reduced.witness)
    older_witness['mtime_ns'] -= 100
    world.con.execute(
        'UPDATE sessions SET witness=?, pruned_at=? WHERE key=?',
        (h.compact(older_witness, sort_keys=True), old_pruned_at, CC),
    )
    assert h.write_session(world.con, stored, reduced, settings=world.settings) is True
    refreshed = dict(row(world))
    assert refreshed['pruned_at'] is None
    assert refreshed['archived_at'] > old_pruned_at
    # 3. Strictly older witness raises typed ArchiveWriteRefused('older_capture', ...) — never bare False.
    newer_witness = json.loads(reduced.witness)
    newer_witness['mtime_ns'] += 100
    newer_witness_json = h.compact(newer_witness, sort_keys=True)
    world.con.execute('UPDATE sessions SET witness=? WHERE key=?', (newer_witness_json, CC))
    with pytest.raises(h.ArchiveWriteRefused) as older_err:
        h.write_session(world.con, stored, reduced, settings=world.settings)
    assert older_err.value.code == 'older_capture'
    assert row(world)['witness'] == newer_witness_json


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


def _seed_legacy_stamped_neon_archive_row(con, *, sid, cid, pruned_at, archived_at=AT, text='Legacy v3 body'):
    key = 'antigravity:' + sid
    legacy_turns = [{'seq': 0, 'role': 'user', 'ts': AT, 'text': text, 'id': 'legacy-1'}]
    raw = h.compact(legacy_turns).encode('utf-8')
    compressed = zlib.compress(raw, 6)
    legacy_witness = h.compact(
        {'kind': 'antigravity-native', 'files': [{'path': f'/legacy/{cid}/steps.jsonl', 'offset': 42, 'prefix_sha256': '0' * 64}]},
        sort_keys=True,
    )
    row_dict = {
        'key': key,
        'backend': 'antigravity',
        'id': sid,
        'parent_key': None,
        'kind': 'session',
        'unit_key': 'session:' + key,
        'program_core': None,
        'manager_session': None,
        'role': 'worker',
        'socket': None,
        'cwd': None,
        'title': sid,
        'chosen_name': None,
        'created_at': AT,
        'first_at': AT,
        'last_at': AT,
        'archived_at': archived_at,
        'pruned_at': pruned_at,
        'restored_at': None,
        'outcome': None,
        'turns': len(legacy_turns),
        'cost_usd': None,
        'tokens_json': None,
        'models_json': '[]',
        'levels_json': '[]',
        'raw_bytes': len(raw),
        'body_bytes': len(compressed),
        'body_sha256': hashlib.sha256(raw).hexdigest(),
        'witness': legacy_witness,
        'archive_version': 3,
        'source_json': h.compact({'kind': 'antigravity_native'}),
        'telemetry_json': None,
        'turn_facts_json': '{}',
        'notes_json': '{}',
        'is_subagent': 0,
        'agent_id': None,
    }
    row_dict = h._prepare_session_row(row_dict)
    con.execute('BEGIN IMMEDIATE')
    try:
        h._upsert(con, 'sessions', h.SESSION_COLUMNS, row_dict)
        h._upsert(con, 'bodies', ('key', 'codec', 'body'), {'key': key, 'codec': 'zlib-json', 'body': compressed})
        h.refresh_unit(con, row_dict['unit_key'], at=archived_at)
        con.commit()
    except BaseException:
        con.rollback()
        raise
    return key, row_dict


def _make_file_f2_store(db_path):
    from engine.mark import schema as mark_schema
    from engine.purge import ensure as ensure_purge
    from engine.state import schema as state_schema
    from engine.store import Store

    store = Store.open(db_path, create=True)
    state_schema.ensure(store)
    mark_schema.ensure(store)
    ensure_purge(store)
    return store


def test_write_session_ignores_legacy_pruned_at_advances_archived_at_and_raises_on_older_capture(world, tmp_path):
    """P1 acceptance test (§5.2): write_session ignores legacy pruned_at, advances archived_at past it for
    export/rebuild monotonicity, preserves exact-witness False, and raises ArchiveWriteRefused('older_capture')."""
    sid = 'agy-' + NATIVE
    old_pruned_at = h.now_ms() + 10_000
    key, _ = _seed_legacy_stamped_neon_archive_row(
        world.con, sid=sid, cid=ENGINE_NATIVE, pruned_at=old_pruned_at, archived_at=AT,
    )
    # Export legacy stamped image first so offline rebuild tie-breaker can be proven against it.
    exp_legacy = h.export_archive(world.con, world.settings)
    assert exp_legacy['failures'] == [] and len(exp_legacy['exported']) == 1
    legacy_image = Path(exp_legacy['exported'][0]['path'])
    legacy_image_bytes = legacy_image.read_bytes()

    turn1 = {'step_index': 1, 'type': 'USER_INPUT', 'source': 'USER_EXPLICIT',
             'created_at': '2026-10-01T12:34:56.789Z', 'content': 'Fresh v5 turn 1'}
    turn2 = {'step_index': 2, 'type': 'PLANNER_RESPONSE', 'source': 'MODEL',
             'created_at': '2026-10-01T12:35:05.000Z', 'content': 'Fresh v5 turn 2', 'status': 'DONE'}
    tpath_full = jsonl(tmp_path / 'v5-full/transcript_full.jsonl', [turn1, turn2])
    reduced_full = h.reduce_antigravity(tpath_full, engine_session_id=ENGINE_NATIVE, host_session_id=sid)
    archive_row_full = h._archive_row(
        key, 'antigravity', sid, None, reduced_full,
        role='worker', source_json=h.compact({'kind': 'antigravity_transcript'}),
    )

    # 1. Fresh v5 antigravity-transcript replaces legacy stamped v3 row, clears pruned_at, advances archived_at > old_pruned_at.
    written = h.write_session(world.con, archive_row_full, reduced_full, settings=world.settings)
    assert written is True
    stored = dict(row(world, key))
    assert stored['archive_version'] == 5
    assert stored['pruned_at'] is None
    assert stored['archived_at'] > old_pruned_at
    assert json.loads(stored['witness'])['kind'] == 'antigravity-transcript'
    _, stored_t = h.stored_turns(world.con, key)
    assert stored_t == reduced_full.turns

    # Export republishes period image because archived_at > old_pruned_at, and offline rebuild selects v5 over legacy export
    # regardless of file sort order (both legacy-then-v5 and v5-then-legacy).
    exp_v5 = h.export_archive(world.con, world.settings)
    assert exp_v5['failures'] == [] and len(exp_v5['exported']) == 1
    v5_image_bytes = legacy_image.read_bytes()
    assert v5_image_bytes != legacy_image_bytes
    for order_name, first_bytes, second_bytes in (
        ('legacy_then_v5', legacy_image_bytes, v5_image_bytes),
        ('v5_then_legacy', v5_image_bytes, legacy_image_bytes),
    ):
        merge_dir = tmp_path / f'merge-{order_name}'
        merge_dir.mkdir(parents=True)
        (merge_dir / 'session-history-2026-10-a.jsonl.gz').write_bytes(first_bytes)
        (merge_dir / 'session-history-2026-10-b.jsonl.gz').write_bytes(second_bytes)
        rebuilt_path = tmp_path / f'rebuilt-{order_name}/archive.sqlite3'
        h.rebuild(merge_dir, rebuilt_path)
        rebuilt = h.open_archive(rebuilt_path, readonly=True)
        try:
            rrow = dict(rebuilt.execute('SELECT * FROM sessions WHERE key=?', (key,)).fetchone())
            assert rrow['archive_version'] == 5
            assert rrow['pruned_at'] is None
            assert rrow['archived_at'] == stored['archived_at']
            assert h.stored_turns(rebuilt, key)[1] == reduced_full.turns
        finally:
            rebuilt.close()

    # 2. Exact same witness returns False (strictly idempotent no-op).
    assert h.write_session(world.con, archive_row_full, reduced_full, settings=world.settings) is False

    # 3. Strictly older 1-turn prefix raises ArchiveWriteRefused('older_capture') and leaves 2-turn body untouched.
    tpath_prefix = jsonl(tmp_path / 'v5-prefix/transcript_full.jsonl', [turn1])
    reduced_prefix = h.reduce_antigravity(tpath_prefix, engine_session_id=ENGINE_NATIVE, host_session_id=sid)
    archive_row_prefix = h._archive_row(
        key, 'antigravity', sid, None, reduced_prefix,
        role='worker', source_json=h.compact({'kind': 'antigravity_transcript'}),
    )
    with pytest.raises(h.ArchiveWriteRefused) as older_exc:
        h.write_session(world.con, archive_row_prefix, reduced_prefix, settings=world.settings)
    assert older_exc.value.code == 'older_capture'
    assert h.stored_turns(world.con, key)[1] == reduced_full.turns


def test_capture_neon_replaces_legacy_stamped_pending_row_and_verifies_readback(world, tmp_path):
    """P1 acceptance test (§5.2): capture_neon replaces a legacy v3 stamped row whose canonical Room.purge
    is pending, clears pruned_at, advances archived_at, verifies stored_turns, and records history_captures."""
    from engine.room import Room as RealRoom

    store = _make_file_f2_store(tmp_path / 'engine-legacy-pending.sqlite3')
    try:
        sid = 'agy-' + NATIVE
        legacy_pruned_at = 1797041106969
        key, _ = _seed_legacy_stamped_neon_archive_row(
            world.con, sid=sid, cid=ENGINE_NATIVE, pruned_at=legacy_pruned_at, archived_at=AT,
        )
        tpath = jsonl(tmp_path / 'brain' / ENGINE_NATIVE / 'transcript_full.jsonl', [
            {'step_index': 1, 'type': 'USER_INPUT', 'source': 'USER_EXPLICIT',
             'created_at': '2026-10-01T12:34:56.789Z', 'content': 'Legacy pending prompt'},
            {'step_index': 2, 'type': 'PLANNER_RESPONSE', 'source': 'MODEL',
             'created_at': '2026-10-01T12:35:00.000Z', 'content': 'Legacy pending answer', 'status': 'DONE'},
        ])
        _seed_store_session(
            store, sid, engine='antigravity', engine_session_id=ENGINE_NATIVE,
            transcript_path=None, close_requested_at=200.0,
        )
        with store.write('purge') as tx:
            tx.execute(
                "INSERT INTO purges (target, engine, engine_session_id, state, plan_count) "
                "VALUES (?, 'antigravity', ?, 'pending', 0)",
                (sid, ENGINE_NATIVE),
            )
        real_room = RealRoom.over(store)

        cap = h.capture_neon(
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
        assert cap['status'] == 'captured'
        assert cap['written'] is True
        stored = dict(row(world, key))
        assert stored['archive_version'] == 5
        assert stored['pruned_at'] is None
        assert stored['archived_at'] > legacy_pruned_at
        assert json.loads(stored['witness'])['kind'] == 'antigravity-transcript'
        stored_row, turns = h.stored_turns(world.con, key)
        assert stored_row['body_sha256'] == cap['body_sha256']
        assert len(turns) == 2
        hc = real_room.history_capture(sid)
        assert hc['ok'] is True and hc['data']['status'] == 'captured'
        assert hc['data']['body_sha256'] == cap['body_sha256']
    finally:
        store.close()


def test_capture_neon_refuses_canonical_purged_and_older_capture_without_checksum_lie(world, tmp_path):
    """P1 acceptance test (§5.2): capture_neon refuses canonical purged/deleting (even when pruned_at IS NULL),
    refuses older_capture as archive_write_refused without misleading body_sha256 mismatch, and fails closed
    when Room.purge is unreadable."""
    from engine.room import Room as RealRoom
    from engine.state import schema as state_schema
    from engine.store import Store

    store = _make_file_f2_store(tmp_path / 'engine-refuse.sqlite3')
    bad_store = Store.open(tmp_path / 'engine-no-purges.sqlite3', create=True)
    state_schema.ensure(bad_store)
    try:
        real_room = RealRoom.over(store)
        turn1 = {'step_index': 1, 'type': 'USER_INPUT', 'source': 'USER_EXPLICIT',
                 'created_at': '2026-10-01T12:34:56.789Z', 'content': 'Turn one'}
        turn2 = {'step_index': 2, 'type': 'PLANNER_RESPONSE', 'source': 'MODEL',
                 'created_at': '2026-10-01T12:35:05.000Z', 'content': 'Turn two', 'status': 'DONE'}
        tpath_1 = jsonl(tmp_path / 'case-1/transcript_full.jsonl', [turn1])
        tpath_2 = jsonl(tmp_path / 'case-2/transcript_full.jsonl', [turn1, turn2])

        # Case A: canonical purges.state == 'purged' with archive pruned_at IS NULL -> refused, no overwrite!
        # Also test with room=None, store=store, session_row=... to verify reading=Room.over(store) resolution.
        sid_a = 'agy-11111111-aaaa-4333-8444-555555555555'
        key_a = 'antigravity:' + sid_a
        _seed_store_session(store, sid_a, engine='antigravity', engine_session_id=ENGINE_NATIVE, close_requested_at=200.0)
        red_a = h.reduce_antigravity(tpath_1, engine_session_id=ENGINE_NATIVE, host_session_id=sid_a)
        row_a = h._archive_row(key_a, 'antigravity', sid_a, None, red_a, source_json=h.compact({'kind': 'antigravity_transcript'}))
        assert h.write_session(world.con, row_a, red_a, settings=world.settings) is True
        body_a_before = row(world, key_a)['body_sha256']
        assert row(world, key_a)['pruned_at'] is None
        with store.write('purge') as tx:
            tx.execute(
                "INSERT INTO purges (target, engine, engine_session_id, state, plan_count, members_json) "
                "VALUES (?, 'antigravity', ?, 'purged', 1, '[]')",
                (sid_a, ENGINE_NATIVE),
            )
        with pytest.raises(h.NeonCaptureError) as err_a:
            h.capture_neon(
                sid_a, source_path=tpath_2, engine_session_id=ENGINE_NATIVE,
                con=world.con, settings=world.settings, room=None, store=store,
                session_row={'id': sid_a, 'program': None, 'role': 'worker', 'socket': None, 'parent': None},
                caller='job:oc-history-capture', under_purge_lock=True,
            )
        assert err_a.value.code == 'archive_write_refused'
        assert 'canonical purge state is purged' in err_a.value.message
        assert 'body_sha256 mismatch' not in err_a.value.message
        assert row(world, key_a)['body_sha256'] == body_a_before
        assert real_room.history_capture(sid_a)['ok'] is False

        # Case B: canonical purges.state == 'deleting' with archive pruned_at IS NULL -> refused, no overwrite!
        sid_b = 'agy-22222222-bbbb-4333-8444-555555555555'
        key_b = 'antigravity:' + sid_b
        _seed_store_session(store, sid_b, engine='antigravity', engine_session_id=ENGINE_NATIVE, close_requested_at=200.0)
        red_b = h.reduce_antigravity(tpath_1, engine_session_id=ENGINE_NATIVE, host_session_id=sid_b)
        row_b = h._archive_row(key_b, 'antigravity', sid_b, None, red_b, source_json=h.compact({'kind': 'antigravity_transcript'}))
        assert h.write_session(world.con, row_b, red_b, settings=world.settings) is True
        body_b_before = row(world, key_b)['body_sha256']
        with store.write('purge') as tx:
            tx.execute(
                "INSERT INTO purges (target, engine, engine_session_id, state, plan_count, members_json) "
                "VALUES (?, 'antigravity', ?, 'deleting', 1, '[]')",
                (sid_b, ENGINE_NATIVE),
            )
        with pytest.raises(h.NeonCaptureError) as err_b:
            h.capture_neon(
                sid_b, source_path=tpath_2, engine_session_id=ENGINE_NATIVE,
                con=world.con, settings=world.settings, room=real_room, store=store,
                caller='job:oc-history-capture', under_purge_lock=True,
            )
        assert err_b.value.code == 'archive_write_refused'
        assert 'canonical purge state is deleting' in err_b.value.message
        assert 'body_sha256 mismatch' not in err_b.value.message
        assert row(world, key_b)['body_sha256'] == body_b_before
        assert real_room.history_capture(sid_b)['ok'] is False

        # Case C: purges.state == 'pending', archive holds 2-turn v5, incoming has 1-turn prefix -> older_capture!
        sid_c = 'agy-33333333-cccc-4333-8444-555555555555'
        key_c = 'antigravity:' + sid_c
        _seed_store_session(store, sid_c, engine='antigravity', engine_session_id=ENGINE_NATIVE, close_requested_at=200.0)
        with store.write('purge') as tx:
            tx.execute(
                "INSERT INTO purges (target, engine, engine_session_id, state, plan_count) "
                "VALUES (?, 'antigravity', ?, 'pending', 0)",
                (sid_c, ENGINE_NATIVE),
            )
        red_c_full = h.reduce_antigravity(tpath_2, engine_session_id=ENGINE_NATIVE, host_session_id=sid_c)
        row_c_full = h._archive_row(key_c, 'antigravity', sid_c, None, red_c_full, source_json=h.compact({'kind': 'antigravity_transcript'}))
        assert h.write_session(world.con, row_c_full, red_c_full, settings=world.settings) is True
        body_c_before = row(world, key_c)['body_sha256']
        with pytest.raises(h.NeonCaptureError) as err_c:
            h.capture_neon(
                sid_c, source_path=tpath_1, engine_session_id=ENGINE_NATIVE,
                con=world.con, settings=world.settings, room=real_room, store=store,
                caller='job:oc-history-sweep', under_purge_lock=True,
            )
        assert err_c.value.code == 'archive_write_refused'
        assert 'older_capture' in err_c.value.message
        assert 'body_sha256 mismatch' not in err_c.value.message
        assert row(world, key_c)['body_sha256'] == body_c_before
        assert real_room.history_capture(sid_c)['ok'] is False

        # Case D: unreadable Room.purge (real Store lacking purges table -> unknown_coverage) -> fail closed!
        sid_d = 'agy-44444444-dddd-4333-8444-555555555555'
        key_d = 'antigravity:' + sid_d
        _seed_store_session(bad_store, sid_d, engine='antigravity', engine_session_id=ENGINE_NATIVE, close_requested_at=200.0)
        bad_room = RealRoom.over(bad_store)
        with pytest.raises(RuntimeError, match="unknown_coverage") as err_d:
            h.capture_neon(
                sid_d, source_path=tpath_2, engine_session_id=ENGINE_NATIVE,
                con=world.con, settings=world.settings, room=bad_room, store=bad_store,
                caller='job:oc-history-capture', under_purge_lock=True,
            )
        assert 'purges' in str(err_d.value)
        assert row(world, key_d) is None
    finally:
        bad_store.close()
        store.close()


def test_archive_body_guards_claude_and_opencode_by_canonical_room_purge_not_pruned_at(world, tmp_path):
    """P1 acceptance test (§5.2): _archive_body guards Claude (parent + subagent) and OpenCode writes by
    canonical Room.purge state, clears legacy pruned_at on pending rows, and surfaces older_capture as failure."""
    from engine.room import Room as RealRoom

    store = _make_file_f2_store(tmp_path / 'engine-archive-body.sqlite3')
    try:
        real_room = RealRoom.over(store)
        # (a) Post-C7 purged Claude parent + subagent and purged OpenCode session (all with pruned_at IS NULL).
        purged_native = '11111111-1111-4111-8111-111111111111'
        purged_cc_id = 'cc-' + purged_native
        purged_cc_key = 'claude:' + purged_cc_id
        purged_sub_key = purged_cc_key + '/agent-sub1'
        purged_oc_id = 'ses_purged_oc_0001'
        purged_oc_key = 'opencode:' + purged_oc_id

        p_cc_path = jsonl(world.projects / 'proj' / f'{purged_native}.jsonl', [prompt('Original Claude')])
        p_sub_path = jsonl(world.projects / 'proj' / purged_native / 'subagents/agent-sub1.jsonl', [prompt('Original Subagent')])
        _seed_store_session(store, purged_cc_id, engine='claude', close_requested_at=200.0)
        _seed_store_session(store, purged_oc_id, engine='opencode', close_requested_at=200.0)
        client = OpenCode(infos=[info(sid=purged_oc_id)], messages={purged_oc_id: [message('Original OC')]})
        sources = h.Sources(world.projects, room=real_room, opencode=client)

        init_res = h.archive(world.con, h.Selection(), sources=sources, room=real_room, settings=world.settings)
        assert init_res['archived'] == 3 and init_res['failed'] == 0
        orig_cc_sha = row(world, purged_cc_key)['body_sha256']
        orig_sub_sha = row(world, purged_sub_key)['body_sha256']
        orig_oc_sha = row(world, purged_oc_key)['body_sha256']
        assert row(world, purged_cc_key)['pruned_at'] is None

        # Mark canonical purges.state = 'purged' while archive pruned_at remains NULL; mutate native transcripts.
        with store.write('purge') as tx:
            tx.execute(
                "INSERT INTO purges (target, engine, state, plan_count, members_json) "
                "VALUES (?, 'claude', 'purged', 1, '[]')",
                (purged_cc_id,),
            )
            tx.execute(
                "INSERT INTO purges (target, engine, state, plan_count, members_json) "
                "VALUES (?, 'opencode', 'purged', 1, '[]')",
                (purged_oc_id,),
            )
        jsonl(p_cc_path, [prompt('Mutated after purge')])
        os.utime(p_cc_path, (p_cc_path.stat().st_atime, p_cc_path.stat().st_mtime + 10))
        jsonl(p_sub_path, [prompt('Mutated subagent after purge')])
        os.utime(p_sub_path, (p_sub_path.stat().st_atime, p_sub_path.stat().st_mtime + 10))
        client.infos = [info(sid=purged_oc_id)]
        client.infos[0]['time']['updated'] = AT + 5000
        client.messages[purged_oc_id] = [message('Mutated OC after purge')]

        # Unscoped archive skips canonically purged sessions cleanly without overwriting or failing.
        unscoped = h.archive(world.con, h.Selection(), sources=sources, room=real_room, settings=world.settings)
        assert unscoped['failed'] == 0
        assert unscoped['archived'] == 0
        assert unscoped['skipped'] >= 3
        assert row(world, purged_cc_key)['body_sha256'] == orig_cc_sha
        assert row(world, purged_sub_key)['body_sha256'] == orig_sub_sha
        assert row(world, purged_oc_key)['body_sha256'] == orig_oc_sha

        # Explicit --session fails with archive_write_refused for purged Claude and OpenCode rows.
        explicit_cc = h.archive(
            world.con, h.Selection(sessions={purged_cc_key}), sources=sources, room=real_room, settings=world.settings,
        )
        assert explicit_cc['failed'] == 1
        assert explicit_cc['failures'][0]['code'] == 'archive_write_refused'
        assert row(world, purged_cc_key)['body_sha256'] == orig_cc_sha

        explicit_oc = h.archive(
            world.con, h.Selection(sessions={purged_oc_key}), sources=sources, room=real_room, settings=world.settings,
        )
        assert explicit_oc['failed'] == 1
        assert explicit_oc['failures'][0]['code'] == 'archive_write_refused'
        assert row(world, purged_oc_key)['body_sha256'] == orig_oc_sha

        # (b) Legacy stamped non-purged Claude row (purges.state='pending', pruned_at=1797041106969) updates & clears pruned_at.
        pending_native = '22222222-2222-4222-8222-222222222222'
        pending_cc_id = 'cc-' + pending_native
        pending_cc_key = 'claude:' + pending_cc_id
        pend_path = jsonl(world.projects / 'proj' / f'{pending_native}.jsonl', [prompt('Pending initial')])
        _seed_store_session(store, pending_cc_id, engine='claude', close_requested_at=200.0)
        with store.write('purge') as tx:
            tx.execute(
                "INSERT INTO purges (target, engine, state, plan_count) VALUES (?, 'claude', 'pending', 0)",
                (pending_cc_id,),
            )
        assert h.archive(world.con, h.Selection(sessions={pending_cc_key}), sources=sources, room=real_room, settings=world.settings)['archived'] == 1
        legacy_pruned_at = 1797041106969
        world.con.execute('UPDATE sessions SET pruned_at=? WHERE key=?', (legacy_pruned_at, pending_cc_key))
        jsonl(pend_path, [prompt('Pending initial'), prompt('Pending appended turn', uuid='input-2')])
        os.utime(pend_path, (pend_path.stat().st_atime, pend_path.stat().st_mtime + 10))
        res_pend = h.archive(
            world.con, h.Selection(sessions={pending_cc_key}), sources=sources, room=real_room, settings=world.settings,
        )
        assert res_pend['archived'] == 1 and res_pend['failed'] == 0
        pend_row = dict(row(world, pending_cc_key))
        assert pend_row['pruned_at'] is None
        assert pend_row['archived_at'] > legacy_pruned_at
        assert pend_row['turns'] == 2

        # (c) Live Claude row with older_capture witness records archive_write_refused failure instead of silent unchanged.
        newer_w = json.loads(pend_row['witness'])
        newer_w['mtime_ns'] += 1_000_000_000
        world.con.execute(
            'UPDATE sessions SET witness=? WHERE key=?',
            (h.compact(newer_w, sort_keys=True), pending_cc_key),
        )
        res_older = h.archive(
            world.con, h.Selection(sessions={pending_cc_key}), sources=sources, room=real_room, settings=world.settings,
        )
        assert res_older['failed'] == 1 and res_older['unchanged'] == 0
        assert res_older['failures'][0]['code'] == 'archive_write_refused'
        assert 'older_capture' in res_older['failures'][0]['reason']
    finally:
        store.close()


def test_reduce_antigravity_and_capture_neon_parallel_batch_raw_bytes_and_witness_prefix_monotonicity(world, tmp_path):
    """T5: Physical-offset witness ordering, exact committed_end raw_bytes, and monotonic _older_capture across append."""
    from engine.room import Room as RealRoom

    store = _make_file_f2_store(tmp_path / 'engine-t5.sqlite3')
    try:
        sid = 'agy-' + NATIVE
        key = 'antigravity:' + sid
        tpath = tmp_path / 'brain' / ENGINE_NATIVE / 'transcript_full.jsonl'
        r0 = {'step_index': 0, 'type': 'USER_INPUT', 'source': 'USER_EXPLICIT',
              'created_at': '2026-10-01T12:34:56.789Z', 'content': 'Prompt zero'}
        r1 = {'step_index': 1, 'type': 'PLANNER_RESPONSE', 'source': 'MODEL',
              'created_at': '2026-10-01T12:35:00.000Z', 'content': 'Plan one', 'status': 'DONE'}
        jsonl(tpath, [r0, r1])
        size_1 = tpath.stat().st_size
        _seed_store_session(store, sid, engine='antigravity', engine_session_id=ENGINE_NATIVE, transcript_path=str(tpath))
        real_room = RealRoom.over(store)

        # Phase 1: pre-batch capture.
        cap1 = h.capture_neon(
            sid, source_path=tpath, engine_session_id=ENGINE_NATIVE, con=world.con,
            settings=world.settings, room=real_room, store=store, caller='job:oc-history-capture',
            allow_incomplete=False,
        )
        assert cap1['written'] is True
        stored_1 = dict(row(world, key))
        witness_1 = stored_1['witness']
        assert len(json.loads(witness_1)['records']) == 2
        assert stored_1['raw_bytes'] == size_1

        # Phase 2: complete parallel batch AT EOF where physical step 2 is LARGER than step 3 (end(2) > end(3)).
        r3 = {'step_index': 3, 'type': 'GENERIC', 'source': 'MODEL', 'status': 'INVALID',
              'created_at': '2026-10-01T12:35:01.000Z', 'content': 'short'}
        r2 = {'step_index': 2, 'type': 'GENERIC', 'source': 'MODEL', 'status': 'ERROR',
              'created_at': '2026-10-01T12:35:02.000Z', 'content': 'large-' + ('x' * 512)}
        with tpath.open('ab') as fh:
            fh.write((json.dumps(r3) + '\n').encode('utf-8'))
            fh.write((json.dumps(r2) + '\n').encode('utf-8'))
        size_2 = tpath.stat().st_size

        reduced_2 = h.reduce_antigravity(tpath, engine_session_id=ENGINE_NATIVE, host_session_id=sid)
        assert reduced_2.raw_bytes == size_2
        cap2 = h.capture_neon(
            sid, source_path=tpath, engine_session_id=ENGINE_NATIVE, con=world.con,
            settings=world.settings, room=real_room, store=store, caller='job:oc-history-capture',
            allow_incomplete=False,
        )
        assert cap2['written'] is True
        stored_2 = dict(row(world, key))
        witness_2 = stored_2['witness']
        recs_2 = json.loads(witness_2)['records']
        assert len(recs_2) == 4
        assert [r[0] for r in recs_2] == sorted(r[0] for r in recs_2)
        raw_offsets = [off for off, _, _, _ in h.agy_records.read_transcript(tpath)]
        assert [r[0] for r in recs_2] == raw_offsets
        assert stored_2['raw_bytes'] == size_2
        assert h._older_capture(witness_1, witness_2) is True
        assert h._older_capture(witness_2, witness_1) is False

        # Exact-witness idempotence.
        cap2_again = h.capture_neon(
            sid, source_path=tpath, engine_session_id=ENGINE_NATIVE, con=world.con,
            settings=world.settings, room=real_room, store=store, caller='job:oc-history-capture',
            allow_incomplete=False,
        )
        assert cap2_again['written'] is False

        # Stale witness_1 refused with ArchiveWriteRefused('older_capture').
        tpath_stale = jsonl(tmp_path / 'stale/transcript_full.jsonl', [r0, r1])
        reduced_stale = h.reduce_antigravity(tpath_stale, engine_session_id=ENGINE_NATIVE, host_session_id=sid)
        stale_row = h._archive_row(key, 'antigravity', sid, None, reduced_stale,
                                   source_json=h.compact({'kind': 'antigravity_transcript'}))
        with pytest.raises(h.ArchiveWriteRefused) as older_err:
            h.write_session(world.con, stale_row, reduced_stale, settings=world.settings)
        assert older_err.value.code == 'older_capture'

        # Phase 3: append final turn 4 -> witness_2 is exact prefix of witness_3, all turns + UUIDs preserved.
        r4 = {'step_index': 4, 'type': 'PLANNER_RESPONSE', 'source': 'MODEL', 'status': 'DONE',
              'created_at': '2026-10-01T12:35:05.000Z', 'content': 'Final reply'}
        with tpath.open('ab') as fh:
            fh.write((json.dumps(r4) + '\n').encode('utf-8'))
        size_3 = tpath.stat().st_size
        cap3 = h.capture_neon(
            sid, source_path=tpath, engine_session_id=ENGINE_NATIVE, con=world.con,
            settings=world.settings, room=real_room, store=store, caller='job:oc-history-capture',
            allow_incomplete=False,
        )
        assert cap3['written'] is True
        stored_3 = dict(row(world, key))
        witness_3 = stored_3['witness']
        assert stored_3['raw_bytes'] == size_3
        assert h._older_capture(witness_2, witness_3) is True
        _, turns = h.stored_turns(world.con, key)
        assert [t['text'] for t in turns] == ['Prompt zero', 'Plan one', 'Final reply']
        assert [t['id'] for t in turns] == [
            h.agy_records.agy_row_uuid(sid, ENGINE_NATIVE, 0),
            h.agy_records.agy_row_uuid(sid, ENGINE_NATIVE, 1),
            h.agy_records.agy_row_uuid(sid, ENGINE_NATIVE, 4),
        ]
    finally:
        store.close()


def test_capture_neon_incomplete_parallel_batch_eof_defers_live_but_holds_final_purge(world, tmp_path, monkeypatch):
    """T6: Incomplete mid-batch EOF defers live & dry-run capture as IncompleteTranscript, holds strict purge_one."""
    import history_trim as trim
    from engine.room import Room as RealRoom
    from engine.state import process as state_process

    store = _make_file_f2_store(tmp_path / 'engine-t6.sqlite3')
    try:
        sid = 'agy-' + NATIVE
        key = 'antigravity:' + sid
        agy_root = tmp_path / 'home' / '.gemini' / 'antigravity-cli'
        tpath = agy_root / 'brain' / ENGINE_NATIVE / '.system_generated' / 'logs' / 'transcript_full.jsonl'
        conv_db = agy_root / 'conversations' / f'{ENGINE_NATIVE}.db'
        conv_db.parent.mkdir(parents=True, exist_ok=True)
        conv_db.write_bytes(b'sqlite-placeholder')
        run_dir = tmp_path / 'host-state' / 'antigravity' / NATIVE
        run_dir.mkdir(parents=True, exist_ok=True)
        (tmp_path / 'tmp').mkdir(parents=True, exist_ok=True)
        cgroup_root = tmp_path / 'cgroup'
        scope = '/engine-room.slice/agy-t6-g1.scope'
        scope_dir = cgroup_root / scope.lstrip('/')
        scope_dir.mkdir(parents=True, exist_ok=True)
        (scope_dir / 'cgroup.events').write_text('populated 0\n', encoding='utf-8')
        proc_root = tmp_path / 'proc'
        boot_id_path = proc_root / 'sys' / 'kernel' / 'random' / 'boot_id'
        boot_id_path.parent.mkdir(parents=True, exist_ok=True)
        boot_id = '11111111-1111-4111-8111-111111111111'
        boot_id_path.write_text(boot_id + '\n', encoding='utf-8')
        monkeypatch.setattr(state_process, 'PROC', proc_root)
        monkeypatch.setattr(state_process, 'BOOT_ID_PATH', boot_id_path)

        jsonl(tpath, [
            {'step_index': 0, 'type': 'USER_INPUT', 'source': 'USER_EXPLICIT',
             'created_at': '2026-10-01T12:34:56.789Z', 'content': 'Prompt'},
            {'step_index': 1, 'type': 'PLANNER_RESPONSE', 'source': 'MODEL', 'status': 'DONE',
             'created_at': '2026-10-01T12:35:00.000Z', 'content': 'Plan'},
            {'step_index': 4, 'type': 'GENERIC', 'source': 'MODEL', 'status': 'INVALID',
             'created_at': '2026-10-01T12:35:01.000Z', 'content': 'out of order'},
        ])
        with store.write(('purge', 'state')) as tx:
            tx.execute(
                'INSERT INTO sessions (id, engine, role, generation, holds_seat, covered_seq, '
                'started_at, close_requested_at, engine_session_id, program_kind, transcript_path, '
                'run_dir, run_scope, drained_generation, boot_id, pid, pid_start, close_on_done) '
                "VALUES (?, 'antigravity', 'worker', 1, 0, 0, 100.0, 200.0, ?, 'freestanding', ?, ?, ?, 1, ?, 999999, 12345, 0)",
                (sid, ENGINE_NATIVE, str(tpath), str(run_dir), scope, boot_id),
            )
            tx.execute(
                "UPDATE sessions SET live_state='stopped', last_activity_at=200.0, close_requested_at=NULL WHERE id=?",
                (sid,),
            )
            tx.execute(
                "INSERT INTO purges (target, engine, engine_session_id, state, plan_count) "
                "VALUES (?, 'antigravity', ?, 'pending', 0)",
                (sid, ENGINE_NATIVE),
            )
        real_room = RealRoom.over(store)

        # 1. Direct live capture_neon(allow_incomplete=True) raises IncompleteTranscript (not swallowed as ValueError).
        with pytest.raises(h.IncompleteTranscript) as inc_err:
            h.capture_neon(
                sid, source_path=tpath, engine_session_id=ENGINE_NATIVE, con=world.con,
                settings=world.settings, room=real_room, store=store, caller='job:oc-history-capture',
                allow_incomplete=True,
            )
        assert 'incomplete-parallel-batch' in str(inc_err.value)
        assert row(world, key) is None
        assert real_room.history_capture(sid)['ok'] is False

        # 2. Live 15m capture (_archive_body) AND dry-run both classify into report['incomplete'], zero failures/writes.
        sources = h.Sources(world.projects, room=real_room, opencode=world.client)
        dry_res = h.archive(
            world.con, h.Selection(sessions={key}, dry_run=True),
            sources=sources, room=real_room, settings=world.settings, engine_store=store,
            recorded_by='job:oc-history-capture',
        )
        assert dry_res['incomplete'] == [key] and dry_res['failures'] == [] and dry_res['archived'] == 0

        live_res = h.archive(
            world.con, h.Selection(sessions={key}),
            sources=sources, room=real_room, settings=world.settings, engine_store=store,
            recorded_by='job:oc-history-capture',
        )
        assert live_res['incomplete'] == [key] and live_res['failures'] == [] and live_res['archived'] == 0
        assert row(world, key) is None
        assert real_room.history_capture(sid)['ok'] is False

        # 3. Strict capture_neon(allow_incomplete=False) raises capture_decode_failed:step_order_invalid.
        with pytest.raises(h.NeonCaptureError) as strict_err:
            h.capture_neon(
                sid, source_path=tpath, engine_session_id=ENGINE_NATIVE, con=world.con,
                settings=world.settings, room=real_room, store=store, caller='job:oc-history-sweep',
                allow_incomplete=False, under_purge_lock=True,
            )
        assert strict_err.value.code == 'capture_decode_failed'
        assert 'step_order_invalid' in strict_err.value.message

        # 4. Real history_trim.purge_one gate holds cleanly with capture_decode_failed:step_order_invalid.
        purge_res = trim.purge_one(
            sid,
            con=world.con,
            settings=world.settings,
            room=real_room,
            store=store,
            sources=sources,
            opencode=world.client,
            antigravity_root=agy_root,
            claude_sessions_dir=tmp_path / 'home' / '.claude' / 'sessions',
            tmp_root=tmp_path / 'tmp',
            proc_root=proc_root,
            cgroup_root=cgroup_root,
            boot_id_path=boot_id_path,
            caller='job:oc-history-sweep',
        )
        assert purge_res['outcome'] == 'held'
        assert purge_res['reason'].startswith('capture_decode_failed:step_order_invalid')
        assert tpath.exists() and conv_db.exists() and run_dir.exists()
        assert real_room.purge(sid)['data']['state'] == 'pending'

        # 5. Appending steps 2 & 3 closes the batch -> strict capture_neon succeeds and verifies checksum.
        with tpath.open('ab') as fh:
            fh.write((json.dumps({'step_index': 2, 'type': 'GENERIC', 'source': 'MODEL', 'status': 'ERROR',
                                  'created_at': '2026-10-01T12:35:02.000Z', 'content': 'e2'}) + '\n').encode('utf-8'))
            fh.write((json.dumps({'step_index': 3, 'type': 'GENERIC', 'source': 'MODEL', 'status': 'DONE',
                                  'created_at': '2026-10-01T12:35:03.000Z', 'content': 'd3'}) + '\n').encode('utf-8'))
        cap_ok = h.capture_neon(
            sid, source_path=tpath, engine_session_id=ENGINE_NATIVE, con=world.con,
            settings=world.settings, room=real_room, store=store, caller='job:oc-history-sweep',
            allow_incomplete=False, under_purge_lock=True,
        )
        assert cap_ok['status'] == 'captured' and cap_ok['written'] is True
        stored_row, turns = h.stored_turns(world.con, key)
        assert stored_row['body_sha256'] == cap_ok['body_sha256']
        assert [t['text'] for t in turns] == ['Prompt', 'Plan']
    finally:
        store.close()


def test_capture_neon_replaces_legacy_v3_with_parallel_batch_preserving_missing_turns(world, tmp_path):
    """T7: Legacy stamped v3 archive row with 2 turns is replaced cleanly by v5 capture containing batch + step 353."""
    from engine.room import Room as RealRoom

    store = _make_file_f2_store(tmp_path / 'engine-t7.sqlite3')
    try:
        sid = 'agy-' + NATIVE
        old_pruned_at = 1797041106969
        key = 'antigravity:' + sid
        # Seed legacy v3 row with 2 turns (missing final assistant step 353).
        legacy_turns = [
            {'seq': 0, 'role': 'user', 'ts': AT, 'text': 'Original prompt', 'id': 'legacy-0'},
            {'seq': 1, 'role': 'assistant', 'ts': AT + 1000, 'text': 'Earlier plan', 'id': 'legacy-1'},
        ]
        raw = h.compact(legacy_turns).encode('utf-8')
        compressed = zlib.compress(raw, 6)
        _seed_legacy_stamped_neon_archive_row(
            world.con, sid=sid, cid=ENGINE_NATIVE, pruned_at=old_pruned_at, archived_at=AT,
        )
        world.con.execute(
            'UPDATE sessions SET turns=?, body_sha256=?, body_bytes=? WHERE key=?',
            (len(legacy_turns), hashlib.sha256(raw).hexdigest(), len(compressed), key),
        )
        world.con.execute('UPDATE bodies SET body=? WHERE key=?', (compressed, key))
        world.con.commit()

        tpath = jsonl(tmp_path / 'brain' / ENGINE_NATIVE / 'transcript_full.jsonl', [
            {'step_index': 0, 'type': 'USER_INPUT', 'source': 'USER_EXPLICIT',
             'created_at': '2026-10-01T12:34:56.789Z', 'content': 'Original prompt'},
            {'step_index': 221, 'type': 'PLANNER_RESPONSE', 'source': 'MODEL', 'status': 'DONE',
             'created_at': '2026-10-01T12:35:00.000Z', 'content': 'Earlier plan'},
            {'step_index': 224, 'type': 'GENERIC', 'source': 'MODEL', 'status': 'INVALID',
             'created_at': '2026-10-01T12:35:01.000Z', 'content': 'inv 224'},
            {'step_index': 225, 'type': 'GENERIC', 'source': 'MODEL', 'status': 'INVALID',
             'created_at': '2026-10-01T12:35:01.000Z', 'content': 'inv 225'},
            {'step_index': 222, 'type': 'GENERIC', 'source': 'MODEL', 'status': 'ERROR',
             'created_at': '2026-10-01T12:35:09.000Z', 'content': 'err 222'},
            {'step_index': 223, 'type': 'GENERIC', 'source': 'MODEL', 'status': 'DONE',
             'created_at': '2026-10-01T12:35:18.000Z', 'content': 'done 223'},
            {'step_index': 353, 'type': 'PLANNER_RESPONSE', 'source': 'MODEL', 'status': 'DONE',
             'created_at': '2026-10-01T12:36:00.000Z', 'content': 'Missing final turn 353'},
        ])
        _seed_store_session(
            store, sid, engine='antigravity', engine_session_id=ENGINE_NATIVE,
            transcript_path=str(tpath), close_requested_at=200.0,
        )
        with store.write('purge') as tx:
            tx.execute(
                "INSERT INTO purges (target, engine, engine_session_id, state, plan_count) "
                "VALUES (?, 'antigravity', ?, 'pending', 0)",
                (sid, ENGINE_NATIVE),
            )
        real_room = RealRoom.over(store)

        cap = h.capture_neon(
            sid, source_path=tpath, engine_session_id=ENGINE_NATIVE, con=world.con,
            settings=world.settings, room=real_room, store=store, caller='job:oc-history-sweep',
            under_purge_lock=True, allow_incomplete=False,
        )
        assert cap['status'] == 'captured' and cap['written'] is True
        stored = dict(row(world, key))
        assert stored['archive_version'] == 5
        assert stored['pruned_at'] is None
        assert stored['archived_at'] > old_pruned_at
        stored_row, turns = h.stored_turns(world.con, key)
        assert stored_row['body_sha256'] == cap['body_sha256']
        assert len(turns) == 3
        assert [t['text'] for t in turns] == ['Original prompt', 'Earlier plan', 'Missing final turn 353']
        assert turns[-1]['id'] == h.agy_records.agy_row_uuid(sid, ENGINE_NATIVE, 353)
    finally:
        store.close()


def test_neon_capture_checks_room_purge_before_transcript_access_and_preserves_unpurged_errors(
    world, tmp_path, monkeypatch
):
    """Proof ([ap:EV99EG]): ordinary unscoped Neon capture consults canonical Room.purge disposition
    before any transcript_path check or file access, skipping purged/deleting subjects cleanly while
    preserving explicit-selection refusal, stopped-unpurged capture, genuine capture_source_missing
    failures for unpurged subjects, and fail-closed Room.purge errors."""
    from engine.mark import schema as mark_schema
    from engine.room import Room as RealRoom
    from engine.state import schema as state_schema
    from engine.store import Store

    store = _make_file_f2_store(tmp_path / 'engine-purge-order.sqlite3')
    bad_store = Store.open(tmp_path / 'engine-missing-purges.sqlite3', create=True)
    state_schema.ensure(bad_store)
    mark_schema.ensure(bad_store)
    try:
        real_room = RealRoom.over(store)
        bad_room = RealRoom.over(bad_store)
        empty_sources = h.Sources(world.projects, room=real_room, opencode=OpenCode())

        def make_transcript(name, text):
            return jsonl(tmp_path / name / 'transcript_full.jsonl', [
                {'step_index': 1, 'type': 'USER_INPUT', 'source': 'USER_EXPLICIT',
                 'created_at': '2026-10-01T12:34:56.789Z', 'content': text},
                {'step_index': 2, 'type': 'PLANNER_RESPONSE', 'source': 'MODEL',
                 'created_at': '2026-10-01T12:35:05.000Z', 'content': 'Answer: ' + text, 'status': 'DONE'},
            ])

        cid_purged_gone = '11111111-aaaa-4333-8444-111111111111'
        sid_purged_gone = 'agy-' + cid_purged_gone
        tpath_purged_gone = make_transcript('purged-gone', 'Purged gone turn')

        cid_del_gone = '22222222-bbbb-4333-8444-222222222222'
        sid_del_gone = 'agy-' + cid_del_gone
        tpath_del_gone = make_transcript('deleting-gone', 'Deleting gone turn')

        cid_del_present = '33333333-cccc-4333-8444-333333333333'
        sid_del_present = 'agy-' + cid_del_present
        tpath_del_present = make_transcript('deleting-present', 'Deleting present turn')

        cid_purged_null = '44444444-dddd-4333-8444-444444444444'
        sid_purged_null = 'agy-' + cid_purged_null

        cid_stopped_unpurged = '55555555-eeee-4333-8444-555555555555'
        sid_stopped_unpurged = 'agy-' + cid_stopped_unpurged
        tpath_stopped_unpurged = make_transcript('stopped-unpurged', 'Stopped unpurged turn')

        cid_stopped_pending = '66666666-ffff-4333-8444-666666666666'
        sid_stopped_pending = 'agy-' + cid_stopped_pending
        tpath_stopped_pending = make_transcript('stopped-pending', 'Stopped pending turn')

        # 1. Seed three sessions and capture them before purge (matching real post-sweep state
        #    where archive.sqlite3 + history_captures(status='captured') already exist).
        for sid, cid, tpath in (
            (sid_purged_gone, cid_purged_gone, tpath_purged_gone),
            (sid_del_gone, cid_del_gone, tpath_del_gone),
            (sid_del_present, cid_del_present, tpath_del_present),
        ):
            _seed_store_session(
                store, sid, engine='antigravity', engine_session_id=cid,
                transcript_path=str(tpath), close_requested_at=200.0,
            )
            cap = h.capture_neon(
                sid, source_path=tpath, engine_session_id=cid,
                con=world.con, settings=world.settings, room=real_room, store=store,
                caller='job:oc-history-capture', under_purge_lock=True,
            )
            assert cap['status'] == 'captured' and cap['written'] is True

        sha_purged_gone = row(world, 'antigravity:' + sid_purged_gone)['body_sha256']
        sha_del_gone = row(world, 'antigravity:' + sid_del_gone)['body_sha256']
        sha_del_present = row(world, 'antigravity:' + sid_del_present)['body_sha256']

        # Mark canonical purges rows and unlink the already-deleted transcripts.
        _seed_store_session(
            store, sid_purged_null, engine='antigravity', engine_session_id=cid_purged_null,
            transcript_path=None, close_requested_at=200.0,
        )
        _seed_store_session(
            store, sid_stopped_unpurged, engine='antigravity', engine_session_id=cid_stopped_unpurged,
            transcript_path=str(tpath_stopped_unpurged), close_requested_at=200.0,
        )
        _seed_store_session(
            store, sid_stopped_pending, engine='antigravity', engine_session_id=cid_stopped_pending,
            transcript_path=str(tpath_stopped_pending), close_requested_at=200.0,
        )
        with store.write(('purge', 'state')) as tx:
            tx.execute("UPDATE sessions SET boot_id='boot-purged-null' WHERE id=?", (sid_purged_null,))
            tx.execute(
                "INSERT INTO purges (target, engine, engine_session_id, state, plan_count, members_json) "
                "VALUES (?, 'antigravity', ?, 'purged', 1, '[]')",
                (sid_purged_gone, cid_purged_gone),
            )
            tx.execute(
                "INSERT INTO purges (target, engine, engine_session_id, state, plan_count, members_json) "
                "VALUES (?, 'antigravity', ?, 'deleting', 1, '[]')",
                (sid_del_gone, cid_del_gone),
            )
            tx.execute(
                "INSERT INTO purges (target, engine, engine_session_id, state, plan_count, members_json) "
                "VALUES (?, 'antigravity', ?, 'deleting', 1, '[]')",
                (sid_del_present, cid_del_present),
            )
            tx.execute(
                "INSERT INTO purges (target, engine, engine_session_id, state, plan_count, members_json) "
                "VALUES (?, 'antigravity', ?, 'purged', 1, '[]')",
                (sid_purged_null, cid_purged_null),
            )
            tx.execute(
                "INSERT INTO purges (target, engine, engine_session_id, state, plan_count) "
                "VALUES (?, 'antigravity', ?, 'pending', 0)",
                (sid_stopped_pending, cid_stopped_pending),
            )
        tpath_purged_gone.unlink()
        tpath_del_gone.unlink()

        read_paths = []
        reduce_paths = []
        real_read_and_hash = h._read_and_hash_neon_source
        real_reduce = h.reduce_antigravity

        def spy_read_and_hash(path, *args, **kwargs):
            read_paths.append(str(path))
            return real_read_and_hash(path, *args, **kwargs)

        def spy_reduce(path, *args, **kwargs):
            reduce_paths.append(str(path))
            return real_reduce(path, *args, **kwargs)

        monkeypatch.setattr(h, '_read_and_hash_neon_source', spy_read_and_hash)
        monkeypatch.setattr(h, 'reduce_antigravity', spy_reduce)

        forbidden_paths = {str(tpath_purged_gone), str(tpath_del_gone), str(tpath_del_present)}

        # 2. Unscoped capture: skips all 4 purged/deleting rows with zero transcript access,
        #    captures both stopped-but-unpurged rows, exits ok with zero failures.
        cap_res = h.capture(
            world.con, world.settings, sources=empty_sources, room=real_room,
            engine_store=store, recorded_by='job:oc-history-capture',
        )
        assert cap_res['state'] == 'ok', cap_res
        assert cap_res['failed'] == 0 and cap_res['failures'] == []
        assert cap_res['skipped'] == 4
        assert cap_res['archived'] == 2
        assert set(cap_res['written']) == {
            'antigravity:' + sid_stopped_unpurged,
            'antigravity:' + sid_stopped_pending,
        }
        assert sid_purged_null not in cap_res['neon_without_transcript_path']
        assert forbidden_paths.isdisjoint(read_paths)
        assert forbidden_paths.isdisjoint(reduce_paths)
        assert row(world, 'antigravity:' + sid_purged_gone)['body_sha256'] == sha_purged_gone
        assert row(world, 'antigravity:' + sid_del_gone)['body_sha256'] == sha_del_gone
        assert row(world, 'antigravity:' + sid_del_present)['body_sha256'] == sha_del_present
        assert real_room.history_capture(sid_stopped_unpurged)['ok'] is True
        assert real_room.history_capture(sid_stopped_pending)['ok'] is True

        # 3. Unscoped dry-run: skips all 4 purged/deleting rows with zero transcript access.
        read_paths.clear()
        reduce_paths.clear()
        dry_res = h.archive(
            world.con, h.Selection(dry_run=True), sources=empty_sources, room=real_room,
            settings=world.settings, engine_store=store, recorded_by='job:oc-history-capture',
        )
        assert dry_res['failed'] == 0 and dry_res['failures'] == []
        assert dry_res['skipped'] == 4
        assert dry_res['unchanged'] == 2 and dry_res['archived'] == 0
        assert forbidden_paths.isdisjoint(read_paths)
        assert forbidden_paths.isdisjoint(reduce_paths)

        # 4. Explicit --session (live and dry-run): refuses purged/deleting with archive_write_refused
        #    before any transcript access (even when file is absent, unchanged on disk, or path is null).
        for sid, expected_state in (
            (sid_purged_gone, 'purged'),
            (sid_del_present, 'deleting'),
            (sid_purged_null, 'purged'),
        ):
            for dry_run in (False, True):
                read_paths.clear()
                reduce_paths.clear()
                exp_res = h.archive(
                    world.con, h.Selection(sessions={'antigravity:' + sid}, dry_run=dry_run),
                    sources=empty_sources, room=real_room, settings=world.settings,
                    engine_store=store, recorded_by='job:oc-history-capture',
                )
                assert exp_res['failed'] == 1, (sid, dry_run, exp_res)
                assert exp_res['unchanged'] == 0 and exp_res['archived'] == 0
                assert exp_res['failures'][0]['code'] == 'archive_write_refused'
                assert f'canonical purge state is {expected_state}' in exp_res['failures'][0]['reason']
                assert read_paths == [] and reduce_paths == []

        # 5. Direct capture_neon with absent file refuses archive_write_refused before touching disk
        #    (both with room=real_room and with room=None, store=store, session_row=...).
        for sid, cid, missing_path, expected_state, call_kwargs in (
            (sid_purged_gone, cid_purged_gone, tpath_purged_gone, 'purged', {'room': real_room}),
            (sid_del_gone, cid_del_gone, tpath_del_gone, 'deleting', {'room': real_room}),
            (
                sid_purged_gone, cid_purged_gone, tpath_purged_gone, 'purged',
                {'room': None, 'session_row': {'id': sid_purged_gone, 'program': None, 'role': 'worker', 'socket': None, 'parent': None}},
            ),
        ):
            read_paths.clear()
            reduce_paths.clear()
            with pytest.raises(h.NeonCaptureError) as direct_err:
                h.capture_neon(
                    sid, source_path=missing_path, engine_session_id=cid,
                    con=world.con, settings=world.settings, store=store,
                    caller='job:oc-history-capture', under_purge_lock=True, **call_kwargs,
                )
            assert direct_err.value.code == 'archive_write_refused'
            assert f'canonical purge state is {expected_state}' in direct_err.value.message
            assert read_paths == [] and reduce_paths == []

        # 6. Genuine missing-source error on an unpurged stopped session still fails capture_source_missing.
        cid_missing = '77777777-aaaa-4333-8444-777777777777'
        sid_missing = 'agy-' + cid_missing
        tpath_missing = tmp_path / 'unpurged-missing' / 'transcript_full.jsonl'
        _seed_store_session(
            store, sid_missing, engine='antigravity', engine_session_id=cid_missing,
            transcript_path=str(tpath_missing), close_requested_at=200.0,
        )
        read_paths.clear()
        reduce_paths.clear()
        res_missing = h.capture(
            world.con, world.settings, sources=empty_sources, room=real_room,
            engine_store=store, recorded_by='job:oc-history-capture',
        )
        assert res_missing['state'] == 'failed'
        assert res_missing['failed'] == 1
        assert res_missing['skipped'] == 4
        assert res_missing['failures'][0]['key'] == 'antigravity:' + sid_missing
        assert res_missing['failures'][0]['code'] == 'capture_source_missing'
        assert str(tpath_missing) in read_paths
        assert forbidden_paths.isdisjoint(read_paths)

        # 7. Unreadable Room.purge (unknown_coverage from store missing purges table) fails closed
        #    in _archive_body (both explicit and unscoped, live and dry-run) with zero transcript access.
        cid_bad = '88888888-bbbb-4333-8444-888888888888'
        sid_bad = 'agy-' + cid_bad
        tpath_bad = make_transcript('unreadable-purge', 'Unreadable purge turn')
        _seed_store_session(
            bad_store, sid_bad, engine='antigravity', engine_session_id=cid_bad,
            transcript_path=str(tpath_bad), close_requested_at=200.0,
        )
        bad_sources = h.Sources(world.projects, room=bad_room, opencode=OpenCode())
        for dry_run in (False, True):
            read_paths.clear()
            reduce_paths.clear()
            bad_exp = h.archive(
                world.con, h.Selection(sessions={'antigravity:' + sid_bad}, dry_run=dry_run),
                sources=bad_sources, room=bad_room, settings=world.settings,
                engine_store=bad_store, recorded_by='job:oc-history-capture',
            )
            assert bad_exp['failed'] == 1 and bad_exp['skipped'] == 0
            assert 'unknown_coverage' in bad_exp['failures'][0]['reason']
            assert read_paths == [] and reduce_paths == []

        monkeypatch.setattr(real_room, 'purge', bad_room.purge)
        for dry_run in (False, True):
            read_paths.clear()
            reduce_paths.clear()
            bad_explicit_purge = h.archive(
                world.con, h.Selection(sessions={'antigravity:' + sid_stopped_unpurged}, dry_run=dry_run),
                sources=empty_sources, room=real_room, settings=world.settings,
                engine_store=store, recorded_by='job:oc-history-capture',
            )
            assert bad_explicit_purge['failed'] == 1 and bad_explicit_purge['skipped'] == 0
            assert bad_explicit_purge['failures'][0]['code'] == 'archive_write_failed'
            assert 'unknown_coverage' in bad_explicit_purge['failures'][0]['reason']
            assert read_paths == [] and reduce_paths == []

            read_paths.clear()
            reduce_paths.clear()
            bad_unscoped = h.archive(
                world.con, h.Selection(dry_run=dry_run),
                sources=empty_sources, room=real_room, settings=world.settings,
                engine_store=store, recorded_by='job:oc-history-capture',
            )
            assert bad_unscoped['failed'] == 7 and bad_unscoped['skipped'] == 0
            assert all(item['code'] == 'archive_write_failed' for item in bad_unscoped['failures'])
            assert all('unknown_coverage' in item['reason'] for item in bad_unscoped['failures'])
            assert read_paths == [] and reduce_paths == []
    finally:
        bad_store.close()
        store.close()


REAL_COMPACT_FACTS = h.compact_facts
