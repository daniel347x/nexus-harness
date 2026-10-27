"""Synthetic history only: no live transcript, host, API, cache or backup-folder writes."""
import copy
import hashlib
import json
import os
from pathlib import Path
import sqlite3
from types import SimpleNamespace
import zlib

import pytest

import oc_history as h


UUID = '11111111-2222-4333-8444-555555555555'
CC = 'claude:cc-' + UUID
SID = 'ses_test12345678'
OC = 'opencode:' + SID
TS = '2026-10-01T12:34:56.789Z'
MS = 1790858096789


@pytest.fixture(autouse=True)
def isolated_settings(tmp_path, monkeypatch):
    config = tmp_path / 'config.json'
    config.write_text(json.dumps({key: str(tmp_path / name) for key, name in (
        ('archive_path', 'archive/archive.sqlite3'), ('export_dir', 'exports'),
        ('seal_ledger_path', 'seals.jsonl'), ('pins_path', 'pins.json'))}))
    monkeypatch.setenv('OC_SESSION_HISTORY_CONFIG', str(config))
    monkeypatch.setenv('OC_TELEMETRY_DIR', str(tmp_path / 'telemetry'))


def record(kind, content=None, **extra):
    out = {'type': kind, 'uuid': f'record-{kind}', 'timestamp': TS, 'cwd': '/synthetic', **extra}
    if content is not None:
        out['message'] = {'content': content}
    return out


def assistant(ident, blocks, **extra):
    out = record('assistant', **extra)
    out['message'] = {'id': ident, 'model': 'claude-fixture', 'content': blocks, 'usage': {'input_tokens': 99}}
    return out


def jsonl(path, rows, suffix=b''):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b''.join((json.dumps(r, ensure_ascii=False) + '\n').encode() for r in rows) + suffix)
    return path


class FakeSources(h.Sources):
    def __init__(self, projects, infos=None, messages=None, records=None):
        super().__init__(projects)
        self.infos = infos or []
        self.messages = messages or {}
        self.records = records or []
        self.message_reads, self.info_reads = [], []
        self.host_error = None

    def host_list(self, **selector):
        self.metrics.host_calls.append(selector)
        if self.host_error:
            raise OSError(self.host_error)
        if 'programs' in selector:
            return self.records  # deliberately an old host ignoring programs: archiver must re-filter
        return [r for r in self.records if r['execution_id'] in selector['execution_ids']]

    def opencode_sessions(self):
        return copy.deepcopy(self.infos)

    def opencode_session(self, sid):
        self.info_reads.append(sid)
        info = next((r for r in self.infos if r['id'] == sid), None)
        if info is None:
            raise oc_error(404)
        return copy.deepcopy(info)

    def opencode_messages(self, sid):
        self.message_reads.append(sid)
        return copy.deepcopy(self.messages[sid])


def oc_error(status):
    return h.oc_client.OpenCodeError(status, 'fixture', 'synthetic error')


class FakeTelemetry:
    def __init__(self):
        self.sessions, self.programs = [], []

    def session(self, sid):
        self.sessions.append(sid)
        return {'sid': sid, 'fixture': True}

    def program(self, core):
        self.programs.append(core)
        return {'program': '[ap:' + core + ']', 'sessions': {}, 'timing_ms': 1}


def oc_info(sid=SID, **extra):
    return {'id': sid, 'title': 'fixture', 'time': {'created': MS, 'updated': MS + 1000, 'idle': MS + 2000},
            'metadata': {'program': '[ap:ABC123]', 'kind': 'worker'}, **extra}


@pytest.fixture
def archive_env(tmp_path):
    path = tmp_path / 'projects' / 'project' / (UUID + '.jsonl')
    jsonl(path, [record('user', 'prompt'), assistant('answer', [{'type': 'text', 'text': 'answer'}], effort='high')])
    info = oc_info()
    sources = FakeSources(tmp_path / 'projects', [info], {SID: [
        {'id': 'u1', 'type': 'user', 'text': 'OC prompt', 'time': {'created': MS}},
        {'id': 'a1', 'type': 'assistant', 'content': [{'type': 'text', 'text': 'OC answer'}],
         'model': {'id': 'fixture-sol', 'variant': 'high'}, 'time': {'created': MS + 1000},
         'cost': 1.25, 'tokens': {'input': 2, 'output': 3}},
    ]}, [{'execution_id': 'cc-' + UUID, 'native_uuid': UUID, 'program': '[ap:ABC123]',
          'labels': {'title': 'Claude fixture', 'manager_session': '222'}, 'role': 'worker',
          'socket': '[ap:SOCKET]', 'first_launched_at': MS / 1000, 'last_activity_at': MS / 1000,
          'generation': 1, 'state': 'exited'}])
    con = h.open_archive(h.oc_history_settings.load().archive_path)
    yield SimpleNamespace(path=path, sources=sources, con=con, telemetry=FakeTelemetry(), tmp=tmp_path)
    con.close()


def body(con, key):
    return json.loads(zlib.decompress(con.execute('SELECT body FROM bodies WHERE key=?', (key,)).fetchone()[0]))


def test_schema_permissions_and_pragmas(tmp_path):
    path = tmp_path / 'private' / 'archive.sqlite3'
    con = h.open_archive(path)
    assert con.execute('PRAGMA journal_mode').fetchone()[0] == 'wal'
    assert con.execute('PRAGMA synchronous').fetchone()[0] == 2
    assert con.execute('PRAGMA busy_timeout').fetchone()[0] == 10000
    assert {r[1] for r in con.execute('PRAGMA table_info(sessions)')} == set(h.SESSION_COLUMNS)
    assert {r[1] for r in con.execute('PRAGMA table_info(units)')} == set(h.UNIT_COLUMNS)
    assert dict(con.execute('SELECT * FROM meta')) == {'schema_version': '1', 'archive_version': '1',
                                                      'created_at': h.meta_get(con, 'created_at')}
    assert path.stat().st_mode & 0o777 == 0o600
    assert path.parent.stat().st_mode & 0o777 == 0o700
    con.close()
    assert h.open_archive(tmp_path / 'absent', readonly=True) is None


def test_claude_reduction_split_blocks_tools_and_filters(tmp_path):
    path = tmp_path / (UUID + '.jsonl')
    rows = [record('user', 'prompt'),
            assistant('one', [{'type': 'text', 'text': 'second'}], apiBlockIndex=2, effort='high'),
            assistant('one', [{'type': 'thinking', 'thinking': 'SECRET THINKING'},
                              {'type': 'tool_use', 'id': 'call1', 'name': 'run', 'input': {'b': '雪' * 140, 'a': 1}}],
                      apiBlockIndex=1),
            assistant('one', [{'type': 'text', 'text': 'first'}], apiBlockIndex=0),
            record('user', [{'type': 'tool_result', 'tool_use_id': 'call1', 'is_error': True,
                             'content': 'SECRET OUTPUT'}, {'type': 'image', 'data': 'SECRET IMAGE'},
                            {'type': 'document', 'data': 'SECRET DOC'},
                            {'type': 'text', 'text': '  <system-reminder>SECRET REMINDER'}]),
            record('user', 'META', isMeta=True), record('user', 'SIDE', isSidechain=True),
            record('queue-operation', content='DUPLICATE QUEUED'),
            record('user', 'notice', turnOrigin='task_notification'),
            record('user', 'notice2', origin={'kind': 'task-notification'}),
            record('user', '[Request interrupted by user]'),
            assistant('empty', [{'type': 'thinking', 'thinking': 'SECRET'}]),
            record('cost-state', totalCostUSD=2.5, modelUsage={'fixture': {'inputTokens': 20}}),
            record('unfamiliar', 'discarded'), record('api-request-start', 'not unknown')]
    jsonl(path, rows)
    r = h.reduce_claude(path, children={'call1': CC + '/agent-child'}, native_uuid=UUID)
    assert [t['role'] for t in r.turns] == ['user', 'assistant', 'user', 'user', 'user']
    a = r.turns[1]
    assert a['text'] == 'first\nsecond'
    assert a['ts'] == MS and a['model'] == 'claude-fixture' and a['effort'] == 'high'
    tool = a['tools'][0]
    assert list(tool) == ['name', 'status', 'preview', 'child']
    assert tool['status'] == 'error' and tool['child'] == CC + '/agent-child'
    assert tool['preview'] == h.compact({'b': '雪' * 140, 'a': 1})[:120]
    assert len(tool['preview']) == 120 and '雪' in tool['preview']
    assert [t.get('origin') for t in r.turns[2:]] == ['task-notification', 'task-notification', 'interrupt']
    assert r.notes == {'unparsable_lines': 0, 'unknown_record_types': {'unfamiliar': 1}}
    assert r.cost == 2.5 and r.tokens == {'fixture': {'inputTokens': 20}}
    assert r.created_at == r.last_at == MS and r.facts['firstAt'] == MS / 1000
    assert 'SECRET' not in h.compact(r.turns)
    assert list(a) == ['seq', 'role', 'ts', 'text', 'tools', 'model', 'effort']
    assert [t['seq'] for t in r.turns] == list(range(len(r.turns)))


def test_claude_without_all_block_indexes_keeps_file_order_and_tool_status(tmp_path):
    path = jsonl(tmp_path / 'main.jsonl', [
        assistant('m', [{'type': 'text', 'text': 'file first'}], apiBlockIndex=2),
        assistant('m', [{'type': 'text', 'text': 'file second'},
                        {'type': 'tool_use', 'id': 'ok', 'name': 'read', 'input': {}},
                        {'type': 'tool_use', 'id': 'unknown', 'name': 'wait', 'input': {}}]),
        record('user', [{'type': 'tool_result', 'tool_use_id': 'ok', 'content': 'NEVER KEPT'}]),
        assistant('m', [{'type': 'text', 'text': 'nonconsecutive message'}]),
    ])
    r = h.reduce_claude(path)
    assert len(r.turns) == 2 and r.turns[0]['text'] == 'file first\nfile second'
    assert [t['status'] for t in r.turns[0]['tools']] == ['ok', 'unknown']


def test_claude_bad_lines_are_counted_but_incomplete_tail_waits(tmp_path):
    path = jsonl(tmp_path / 'main.jsonl', [record('user', 'keep')])
    with path.open('ab') as f:
        f.write(b'{bad}\n')
        f.write((json.dumps(assistant('m', [{'type': 'text', 'text': 'also keep'}])) + '\n').encode())
    r = h.reduce_claude(path)
    assert len(r.turns) == 2 and r.notes['unparsable_lines'] == 1
    with path.open('ab') as f:
        f.write(b'{"type":"assistant"')
    with pytest.raises(h.IncompleteTranscript):
        h.reduce_claude(path)
    with pytest.raises(h.IncompleteTranscript):
        h.claude_transcript_witness(path)


def test_subagent_meta_links_and_sidechain_is_read(archive_env):
    e = archive_env
    agent_path = e.path.with_suffix('') / 'subagents/agent-child.jsonl'
    jsonl(e.path, [assistant('m', [{'type': 'tool_use', 'id': 'spawn', 'name': 'Agent', 'input': {'task': 'x'}}])])
    jsonl(agent_path, [record('user', 'child prompt', isSidechain=True),
                       assistant('m', [{'type': 'text', 'text': 'child answer'}], isSidechain=True, agentId='child')])
    agent_path.with_suffix('.meta.json').write_text(json.dumps(
        {'toolUseId': 'spawn', 'agentType': 'Explore', 'description': 'child fixture'}))
    result = h.archive(e.con, h.Selection(all=True), sources=e.sources, telemetry=e.telemetry)
    assert result['archived'] == 3 and result['source_counts']['subagents'] == 1
    child = CC + '/agent-child'
    assert body(e.con, CC)[0]['tools'][0]['child'] == child
    assert [t['text'] for t in body(e.con, child)] == ['child prompt', 'child answer']
    row = e.con.execute('SELECT * FROM sessions WHERE key=?', (child,)).fetchone()
    assert row['unit_key'] == 'program:ABC123' and row['parent_key'] == CC
    assert row['role'] == 'subagent' and json.loads(row['source_json'])['agentType'] == 'Explore'


def test_opencode_reduction_shell_tools_models_and_dropped_types():
    child = 'ses_child123456'
    messages = [{'type': 'user', 'text': 'hello', 'files': ['SECRET FILE'], 'time': {'created': MS}},
                {'type': 'shell', 'command': 'pwd', 'output': 'SECRET SHELL OUTPUT', 'time': {'created': MS + 1}},
                {'type': 'assistant', 'model': {'id': 'sol', 'variant': 'max'}, 'cost': 1.5,
                 'tokens': {'input': 10, 'output': 4, 'reasoning': 2, 'cache': {'read': 7, 'write': 8}},
                 'content': [{'type': 'text', 'text': 'answer'}, {'type': 'reasoning', 'text': 'SECRET REASON'},
                             {'type': 'tool', 'name': 'subagent', 'state': {'status': 'completed', 'input': {'x': 1},
                              'content': 'SECRET OUTPUT', 'metadata': {'sessionID': child}}},
                             {'type': 'tool', 'name': 'bad', 'state': {'status': 'error', 'input': 'partial string'}},
                             {'type': 'tool', 'name': 'pending', 'state': {'status': 'running', 'input': {}}}],
                 'time': {'created': MS + 2}},
                {'type': 'assistant', 'cost': 0.5, 'tokens': {'output': 3}, 'content': []}]
    messages += [{'type': kind, 'text': 'SECRET DROPPED'} for kind in (
        'synthetic', 'system', 'skill', 'compaction', 'idle', 'model-switched', 'agent-switched', 'location-switched')]
    r = h.reduce_opencode(oc_info(), messages)
    assert len(r.turns) == 3 and r.turns[1]['origin'] == 'shell' and r.turns[1]['text'] == 'pwd'
    a = r.turns[2]
    assert a['text'] == 'answer' and a['model'] == 'sol' and a['effort'] == 'max'
    assert [t['status'] for t in a['tools']] == ['ok', 'error', 'unknown']
    assert a['tools'][0]['child'] == 'opencode:' + child
    assert a['tools'][1]['preview'] == '"partial string"'
    assert 'SECRET' not in h.compact(r.turns)
    assert r.cost == 2 and r.tokens == {'input': 10, 'output': 7, 'reasoning': 2, 'cache': {'read': 7, 'write': 8}}
    assert r.created_at == MS and r.last_at == MS + 2000  # L-05: idle > updated
    assert r.facts['firstAt'] == MS / 1000 and r.facts['lastAt'] == (MS + 2) / 1000
    assert json.loads(r.witness) == {'kind': 'opencode-session', 'messages': len(messages),
                                   'time_idle': MS + 2000, 'time_updated': MS + 1000}


def test_whole_transcript_witness_and_host_seconds(archive_env):
    e = archive_env
    actual = json.loads(h.claude_transcript_witness(e.path))
    stat = e.path.stat()
    assert actual == {'ino': stat.st_ino, 'kind': 'claude-transcript', 'last_uuid': 'record-assistant',
                      'mtime_ns': stat.st_mtime_ns, 'size': stat.st_size}
    assert h.claude_transcript_witness(e.path) == h.reduce_claude(e.path).witness
    record = {'generation': 3, 'state': 'exited', 'last_activity_at': 12.3, 'last_input_at': 15.5}
    assert json.loads(h.claude_record_witness(record)) == {'kind': 'claude-record', 'generation': 3,
                                                          'last_activity_at': 15.5, 'state': 'exited'}


def test_archive_transaction_unit_telemetry_and_no_write_second_run(archive_env):
    e = archive_env
    first = h.archive(e.con, h.Selection(all=True), sources=e.sources, telemetry=e.telemetry)
    assert first['archived'] == 2 and first['failed'] == 0
    rows = [dict(r) for r in e.con.execute('SELECT * FROM sessions ORDER BY key')]
    unit = dict(e.con.execute('SELECT * FROM units').fetchone())
    assert unit['sessions'] == 2 and json.loads(unit['backends_json']) == ['claude', 'opencode']
    assert unit['first_at'] == MS and unit['last_at'] == MS + 2000 and unit['cost_usd'] == 1.25
    assert all(json.loads(r['telemetry_json'])['fixture'] for r in rows)
    assert json.loads(unit['telemetry_json'])['program'] == '[ap:ABC123]'
    assert json.loads(rows[0]['source_json']) == e.sources.records[0]  # host summary VERBATIM
    changes = e.con.total_changes
    before = e.con.execute('SELECT body FROM bodies ORDER BY key').fetchall()
    second = h.archive(e.con, h.Selection(all=True), sources=e.sources, telemetry=e.telemetry)
    assert second['archived'] == 0 and second['unchanged'] == 2 and second['failed'] == 0
    assert e.con.total_changes == changes  # G5, including units; seeded-fault check selects this test
    assert rows == [dict(r) for r in e.con.execute('SELECT * FROM sessions ORDER BY key')]
    assert before == e.con.execute('SELECT body FROM bodies ORDER BY key').fetchall()
    assert e.sources.message_reads == [SID] and len(e.telemetry.sessions) == 2


def test_changed_source_replaces_only_that_session(archive_env):
    e = archive_env
    h.archive(e.con, h.Selection(all=True), sources=e.sources, telemetry=e.telemetry)
    old = dict(e.con.execute('SELECT * FROM sessions WHERE key=?', (OC,)).fetchone())
    with e.path.open('ab') as f:
        f.write((json.dumps(record('user', 'new prompt')) + '\n').encode())
    result = h.archive(e.con, h.Selection(all=True), sources=e.sources, telemetry=e.telemetry)
    assert result['written'] == [CC] and result['unchanged'] == 1
    assert dict(e.con.execute('SELECT * FROM sessions WHERE key=?', (OC,)).fetchone()) == old
    assert body(e.con, CC)[-1]['text'] == 'new prompt'


def test_session_body_unit_are_one_transaction(archive_env, monkeypatch):
    e = archive_env
    monkeypatch.setattr(h, 'refresh_unit', lambda *a, **kw: (_ for _ in ()).throw(OSError('unit failure')))
    r = h.archive(e.con, h.Selection(all=True), sources=e.sources, telemetry=e.telemetry)
    assert r['failed'] == 2
    for table in ('sessions', 'bodies', 'units'):
        assert e.con.execute('SELECT count(*) FROM ' + table).fetchone()[0] == 0


def test_host_down_fails_claude_not_unmanaged_and_opencode_continues(archive_env):
    e = archive_env
    e.sources.host_error = 'host unavailable'
    result = h.archive(e.con, h.Selection(all=True), sources=e.sources, telemetry=e.telemetry)
    assert result['failed'] == 1 and result['written'] == [OC]
    assert result['source_counts']['claude'] == 1
    assert e.con.execute('SELECT key FROM sessions').fetchone()[0] == OC


def test_telemetry_missing_and_failing_are_optional(monkeypatch):
    metrics = h.Metrics()
    telemetry = h.Telemetry(metrics)
    telemetry.lib = SimpleNamespace(pane_session=lambda *a: None,
                                    pane_program=lambda *a: (_ for _ in ()).throw(SystemExit('missing telemetry')))
    assert telemetry.session('unmanaged') is None and not metrics.telemetry_errors
    assert telemetry.program('ABC123') is None
    assert metrics.telemetry_errors == [{'key': 'ABC123', 'error': 'missing telemetry'}]


def test_program_selection_filters_old_host_and_includes_empty_launch(archive_env):
    e = archive_env
    empty = 'cc-aaaaaaaa-bbbb-4ccc-8ddd-eeeeeeeeeeee'
    e.sources.records += [{'execution_id': empty, 'native_uuid': empty[3:], 'program': '[ap:ABC123]',
                          'role': 'worker', 'generation': 0, 'state': 'launch_failed', 'first_launched_at': 123.456},
                         {'execution_id': 'cc-other', 'program': '[ap:OTHER1]'}]
    result = h.archive(e.con, h.Selection(program='ABC123'), sources=e.sources, telemetry=e.telemetry)
    assert result['failed'] == 0 and result['archived'] == 3
    row = e.con.execute('SELECT * FROM sessions WHERE id=?', (empty,)).fetchone()
    assert row['created_at'] == 123456 and row['last_at'] == 123456 and row['turns'] == 0
    assert json.loads(row['witness'])['kind'] == 'claude-record'
    assert e.sources.metrics.host_calls == [{'programs': ['ABC123']}]


def test_parked_warm_and_freestanding_parent_units(archive_env):
    e = archive_env
    warm, plain, child = oc_info('ses_warm123456', metadata={'kind': 'warm', 'program': '[ap:ABC123]'}), oc_info(
        'ses_plain123456', metadata={}), oc_info('ses_child123456', parentID='ses_plain123456', metadata={})
    e.sources.infos = [warm, plain, child]
    e.sources.messages = {i['id']: [] for i in e.sources.infos}
    result = h.archive(e.con, h.Selection(all=True), sources=e.sources, telemetry=e.telemetry)
    assert result['failed'] == 0
    rows = {r['id']: dict(r) for r in e.con.execute('SELECT * FROM sessions')}
    assert rows[warm['id']]['program_core'] == 'ABC123'
    assert rows[child['id']]['unit_key'] == rows[plain['id']]['unit_key'] == 'session:opencode:' + plain['id']
    assert rows[child['id']]['parent_key'] == 'opencode:' + plain['id']


def test_dry_run_and_idle_selection_do_not_write(archive_env, monkeypatch):
    e = archive_env
    monkeypatch.setattr(h, 'now_ms', lambda: MS + 3600000)
    result = h.archive(e.con, h.Selection(all=True, dry_run=True), sources=e.sources, telemetry=e.telemetry)
    assert result['archived'] == 2 and e.con.execute('SELECT count(*) FROM sessions').fetchone()[0] == 0
    assert not e.telemetry.sessions
    result = h.archive(e.con, h.Selection(idle=24), sources=e.sources, telemetry=e.telemetry)
    assert result['archived'] == 0 and result['skipped'] == 2


def test_witness_read_before_opencode_messages(archive_env):
    e = archive_env
    original = e.sources.opencode_messages

    def finish_during_read(sid):
        e.sources.infos[0]['time']['idle'] += 100
        return original(sid)

    e.sources.opencode_messages = finish_during_read
    h.archive(e.con, h.Selection(all=True), sources=e.sources, telemetry=e.telemetry)
    stored = json.loads(e.con.execute('SELECT witness FROM sessions WHERE key=?', (OC,)).fetchone()[0])
    assert stored['time_idle'] == MS + 2000
    assert json.loads(e.sources.live_witness({'backend': 'opencode', 'id': SID}))['time_idle'] == MS + 2100
