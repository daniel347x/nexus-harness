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


def answer(data=None, *, items=None, more=False, cursor=None):
    return {'ok': True, 'error': None, 'data': data,
            'items': [] if items is None else items, 'more': more, 'cursor': cursor}


def not_found():
    return {'ok': False, 'error': {'code': 'not_found', 'message': 'not recorded'}, 'data': None}


class Room:
    def __init__(self, rows=None, names=None):
        self.rows = {} if rows is None else rows
        self.names = [] if names is None else names
        self.calls = []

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
            return answer(items=self.names[:1], more=True, cursor='second page')
        return answer(items=self.names[1:] if cursor is not None else self.names)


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


@pytest.mark.xfail(reason='Checkpoint 7i owns the first-class Neon capture fact store', strict=True)
def test_antigravity_recorded_fact_store_is_pending_7i(world):
    assert False, 'No capture-fact store is allocated in this block'


def test_complete_neon_inventory_stays_unresolved_without_an_invented_source(world):
    result = copy(world)
    assert result['unresolved'][0]['feature'] == 'complete Neon reduced History capture'
    assert not any(call[0] == 'open_sessions' for call in world.room.calls)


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
    pytest.param({}, None, marks=pytest.mark.xfail(
        reason='Unit 9 queued_delivery must return None without a typed origin', strict=True)),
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
    path = Path(world.settings.lock_dir) / h.HISTORY_CAPTURE_LOCK_NAME
    path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(path, os.O_RDWR | os.O_CREAT, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        with pytest.raises(h.HistoryBusy):
            with h.history_capture_lock(world.settings):
                pytest.fail('a held capture lock was admitted')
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
    assert acquisitions == [fcntl.LOCK_EX, fcntl.LOCK_SH]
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


REAL_COMPACT_FACTS = h.compact_facts
