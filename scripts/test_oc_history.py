"""Synthetic history only: no live transcript, host, API, cache or backup-folder writes."""
import copy
from dataclasses import replace
import gzip
import hashlib
import json
import os
from pathlib import Path
import sqlite3
from types import SimpleNamespace
import zlib

import pytest

import history_trim as t
import oc_history as h
REAL_FREESTANDING_KEEPS = t._freestanding_keeps
from oc_pins import SessionPins


class Calls(list):
    """The junk fixture's call log; `.waits` carries each call's transport policy (§10.3)."""


def junk_host(monkeypatch, health, progress=(), error=None):
    import oc_backend
    waits, calls = [], Calls()
    calls.waits = waits
    replies = iter([health, *({'forget': item} for item in progress)])

    class Connection:
        def __init__(self, path):
            assert path == Path('/fixture/host.sock')

        def call(self, method, *, wait=None, **params):
            assert 'wait' not in params          # the transport option is never forwarded to the host
            calls.append((method, params))
            calls.waits.append((method, wait))
            if method == 'forget':
                if error:
                    raise error
                return {'job': 'fixture', 'accepted': [''], 'skipped': []}
            return next(replies)
    monkeypatch.setattr(oc_backend, 'HostConnection', Connection)
    monkeypatch.setattr(oc_backend, 'host_socket', lambda: Path('/fixture/host.sock'))
    monkeypatch.setattr(h.time, 'sleep', lambda seconds: None)
    return calls


def test_junk_old_host_needs_only_its_manager_restart_line(monkeypatch, capsys):
    calls = junk_host(monkeypatch, {'implemented': ['state', 'health']})
    assert h.main(['junk']) == 1
    assert calls == [('health', {})]
    lines = capsys.readouterr().out.splitlines()
    assert len(lines) == 1 and 'needs its guarded restart' in lines[0] and 'Manager' in lines[0]


def test_junk_unknown_method_race_has_the_same_restart_line(monkeypatch, capsys):
    from claude_headless.errors import UNKNOWN_METHOD
    from oc_backend import SeatError
    calls = junk_host(monkeypatch, {'implemented': ['forget']},
                      error=SeatError('ValueError: unknown method', code=UNKNOWN_METHOD))
    assert h.main(['junk']) == 1
    assert calls == [('health', {}), ('forget', {'empty_sid': True})]
    assert len(capsys.readouterr().out.splitlines()) == 1


def test_junk_prints_progress_until_done_without_opening_archive(monkeypatch, capsys):
    progress = [{'status': status, 'queued': 0, 'current': '' if status == 'running' else None,
                 'rows_deleted': n, 'done': int(status == 'complete'), 'failed': []}
                for status, n in [('running', 2000), ('complete', 4000)]]
    calls = junk_host(monkeypatch, {'implemented': ['forget']}, progress)

    def forbidden(*args, **kwargs):
        pytest.fail('junk must not open the archive or read/decode a conversation')
    monkeypatch.setattr(h, 'open_archive', forbidden)
    assert h.main(['junk']) == 0
    assert calls == [('health', {}), ('forget', {'empty_sid': True}), ('health', {}), ('health', {})]
    lines = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
    assert lines[0]['accepted'] == [''] and [row['forget'] for row in lines[1:]] == progress


def test_junk_waits_out_a_host_restart_for_its_admission_and_not_for_progress(monkeypatch, capsys):
    """Starting host-owned cleanup is an explicit control (§10.3): its capability read and admission pass the connect
    wait. The progress display is an observer and must stay a fast lap."""
    progress = [{'status': status, 'queued': 0, 'current': None, 'rows_deleted': n,
                 'done': int(status == 'complete'), 'failed': []}
                for status, n in [('running', 10), ('complete', 20)]]
    calls = junk_host(monkeypatch, {'implemented': ['forget']}, progress)
    assert h.main(['junk']) == 0
    assert calls.waits[:2] == [('health', True), ('forget', True)]
    assert calls.waits[2:] == [('health', False), ('health', False)]


def test_junk_interrupt_stops_only_the_monitor(monkeypatch, capsys):
    calls = junk_host(monkeypatch, {'implemented': ['forget']}, [
        {'status': 'running', 'queued': 0, 'current': '', 'rows_deleted': 1, 'done': 0, 'failed': []}])

    def interrupt(seconds):
        raise KeyboardInterrupt
    monkeypatch.setattr(h.time, 'sleep', interrupt)
    assert h.main(['junk']) == 130
    assert calls == [('health', {}), ('forget', {'empty_sid': True}), ('health', {})]
    assert 'deletion continues on the host' in capsys.readouterr().out


UUID = '11111111-2222-4333-8444-555555555555'
CC = 'claude:cc-' + UUID
SID = 'ses_test12345678'
OC = 'opencode:' + SID
TS = '2026-10-01T12:34:56.789Z'
MS = 1790858096789


@pytest.fixture(autouse=True)
def isolated_settings(tmp_path, monkeypatch, _private_engine_store):
    config = tmp_path / 'config.json'
    config.write_text(json.dumps({key: str(tmp_path / name) for key, name in (
        ('archive_path', 'archive/archive.sqlite3'), ('export_dir', 'exports'),
        ('originals_dir', 'exports/full-originals'), ('library_dir', 'library'),
        ('lock_dir', 'locks'), ('measure_dir', 'measure'))}))
    monkeypatch.setenv('OC_SESSION_HISTORY_CONFIG', str(config))
    monkeypatch.setenv('OC_TELEMETRY_DIR', str(tmp_path / 'telemetry'))
    monkeypatch.setenv('OPENCODE_BASE', 'http://127.0.0.1:1')
    monkeypatch.setenv('OC_CLAUDE_HOST_SOCKET', str(tmp_path / 'host.sock'))
    # The trim's keep directory reads the live Managers, standing agents and doorbells: never from a test.
    monkeypatch.setattr(t, '_freestanding_keeps', lambda: {'conversations': {}, 'targets': [], 'error': None})
    # Nor the live relay store (its legs are kept inside programs not sealed).
    monkeypatch.setattr(t, '_relay_named', lambda cache=None: set())
    monkeypatch.setattr(h, '_send_keep_plan', lambda plan: True, raising=False)
    # History reads the migrated program seal ledger, just as the deployed capture does.
    from engine.prog import ProgRecords
    from engine.store import Store
    with Store.open() as store:
        ProgRecords.ensure(store)
        ProgRecords(store).mark_migrated()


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
        self.status, self.status_ok = {}, True

    def host_list(self, **selector):
        self.metrics.host_calls.append(selector)
        if self.host_error:
            raise OSError(self.host_error)
        if 'programs' in selector or selector.get('all'):
            return self.records  # deliberately an old host ignoring programs: archiver must re-filter
        return [r for r in self.records if r['execution_id'] in selector['execution_ids']]

    def opencode_sessions(self):
        return copy.deepcopy(self.infos)

    def antigravity_list(self, role=None):
        return []

    def antigravity_select(self, by, value):
        rows = self.antigravity_list()
        if by == 'program':
            target = h._core(value)
            return [r for r in rows if isinstance(r, dict) and h._core(r.get('program')) == target]
        if by == 'execution_id':
            return [r for r in rows if isinstance(r, dict) and r.get('execution_id') == value]
        if by == 'role':
            return [r for r in rows if isinstance(r, dict) and r.get('role') == value]
        return []

    def opencode_session(self, sid):
        self.info_reads.append(sid)
        info = next((r for r in self.infos if r['id'] == sid), None)
        if info is None:
            raise oc_error(404)
        return copy.deepcopy(info)

    def opencode_messages(self, sid):
        self.message_reads.append(sid)
        return copy.deepcopy(self.messages[sid])

    def opencode_status(self):
        return self.status_ok, dict(self.status)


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

    def close(self):
        pass


def oc_info(sid=SID, **extra):
    return {'id': sid, 'title': 'fixture', 'time': {'created': MS, 'updated': MS + 1000, 'idle': MS + 2000},
            'metadata': {'program': '[ap:ABC123]', 'kind': 'worker'}, **extra}


def seed_mark_store(store=None, *, when=MS):
    """This test's own migrated engine mark store (W5-A): the stars, keeps, names and notes every
    History read now answers from. Fixture admission records migrated_at through the engine's own
    test hook; production still admits only the one-time import."""
    from engine.mark import MarkStore, schema
    from engine.store import Store
    if store is not None:
        schema.ensure(store)
        return MarkStore(store, clock=lambda: when).mark_migrated_for_test(ts=when)
    with Store.open() as opened:
        schema.ensure(opened)
        return MarkStore(opened, clock=lambda: when).mark_migrated_for_test(ts=when)


def unmigrate_mark_store():
    """Drop the marker the one-time import records: every live mark path must fail closed."""
    from engine.store import Store
    with Store.open() as store:
        with store.write('mark') as tx:
            tx.execute("DELETE FROM mark_meta WHERE key='migrated_at'")


def mark_snapshot():
    """The exact mark rows a read-only plan must leave untouched (content, versions, history)."""
    import sqlite3
    from engine.store import default_path
    with sqlite3.connect(default_path()) as db:
        db.row_factory = sqlite3.Row
        return {table: [dict(row) for row in db.execute(f'SELECT * FROM {table} ORDER BY rowid')]
                for table in ('mark_marks', 'mark_tag_defs', 'mark_notes', 'mark_note_parts',
                              'mark_views', 'mark_history')}


@pytest.fixture
def archive_env(tmp_path):
    seed_mark_store()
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
    assert dict(con.execute('SELECT * FROM meta')) == {'schema_version': '3', 'archive_version': '4',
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
    assert list(tool) == ['name', 'status', 'preview', 'child', 'id'] and tool['id'] == 'call1'  # V2: the native call id
    assert tool['status'] == 'error' and tool['child'] == CC + '/agent-child'
    assert tool['preview'] == h.compact({'b': '雪' * 140, 'a': 1})[:120]
    assert len(tool['preview']) == 120 and '雪' in tool['preview']
    assert [t.get('origin') for t in r.turns[2:]] == ['task-notification', 'task-notification', 'interrupt']
    assert r.notes == {'unparsable_lines': 0, 'unknown_record_types': {'unfamiliar': 1}}
    assert r.cost == 2.5 and r.tokens == {'fixture': {'inputTokens': 20}}
    assert r.created_at == r.last_at == MS and r.facts['firstAt'] == MS / 1000
    assert 'SECRET' not in h.compact(r.turns)
    # V2: the coalesced provider message id after the text; a user turn's id is its record uuid.
    assert list(a) == ['seq', 'role', 'ts', 'text', 'id', 'tools', 'model', 'effort'] and a['id'] == 'one'
    assert r.turns[0]['id'] == 'record-user' and h.valid_turns(r.turns)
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
    messages += [{'type': kind, 'text': 'SECRET DROPPED'} for kind in (  # V3 keeps idle and synthetic: tested below
        'system', 'skill', 'compaction', 'model-switched', 'agent-switched', 'location-switched')]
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


def v1(turns):
    """The same body as archive version 1 wrote it: no turn or tool ids."""
    return [{**{k: v for k, v in t.items() if k != 'id'},
             **({'tools': [{k: v for k, v in s.items() if k != 'id'} for s in t['tools']]} if 'tools' in t else {})}
            for t in turns]


def test_v2_bodies_carry_the_native_ids_history_stars_are_keyed_by(archive_env):
    """Design piece B end to end: the reducers keep the ids the live readers key ☆ by, and History stars exactly those."""
    import item_keys
    from history_archive import HistoryArchive
    from urllib.parse import urlencode
    e = archive_env
    jsonl(e.path, [record('user', 'prompt'), assistant('msg_one', [{'type': 'text', 'text': 'first'}]),
                   assistant('msg_one', [{'type': 'tool_use', 'id': 'toolu_1', 'name': 'Read', 'input': {}}])])
    tool = lambda pid, name: {'id': pid, 'type': 'tool', 'name': name, 'state': {'status': 'completed', 'input': {}}}
    e.sources.messages[SID] = [
        {'id': 'msg_u1', 'type': 'user', 'text': 'OC prompt', 'time': {'created': MS}},
        {'id': 'msg_a1', 'type': 'assistant', 'time': {'created': MS + 1000}, 'content': [
            {'type': 'text', 'text': 'OC answer'}, tool('prt_t1', 'read'), tool('prt_dup', 'a'), tool('prt_dup', 'b')]}]
    h.archive(e.con, h.Selection(all=True), sources=e.sources, telemetry=e.telemetry)
    claude, oc = body(e.con, CC), body(e.con, 'opencode:' + SID)
    assert [t['id'] for t in claude] == ['record-user', 'msg_one'] and [s['id'] for s in claude[1]['tools']] == ['toolu_1']
    assert [t['id'] for t in oc] == ['msg_u1', 'msg_a1']
    assert [s.get('id') for s in oc[1]['tools']] == ['prt_t1', None, None]  # a part id used twice is never kept
    assert h.valid_turns(claude) and h.valid_turns(oc)
    assert {r['archive_version'] for r in e.con.execute('SELECT archive_version FROM sessions')} == {h.ARCHIVE_VERSION}
    reader = HistoryArchive(settings=lambda: SimpleNamespace(archive_path=h.oc_history_settings.load().archive_path))
    rows = reader.route('/api/history/events', urlencode({'key': CC, 'fromSeq': 0}))['events']
    session = item_keys.claude_session(UUID)  # the live readers' own session key
    assert [r['star']['key'] for r in rows] == [item_keys.message_key(session, 'record-user'),
                                                item_keys.message_key(session, 'msg_one')]
    assert rows[1]['calls'][0]['star']['key'] == item_keys.call_key(session, 'msg_one', 'toolu_1')
    rows = reader.route('/api/history/events', urlencode({'key': 'opencode:' + SID, 'fromSeq': 0}))['events']
    session = item_keys.opencode_session(SID)
    assert [c.get('star', {}).get('key') for c in rows[1]['calls']] == [item_keys.call_key(session, 'msg_a1', 'prt_t1'), None, None]


def queued(uuid, prompt, source, **attachment):
    """A Claude queued_command attachment record: a message delivered into the running turn."""
    return record('attachment', uuid=uuid, attachment={'type': 'queued_command', 'prompt': prompt, 'source_uuid': source,
                                                       'delivery_id': 'd-' + uuid, 'timestamp': TS, **attachment})


def notice(ident, text, **extra):
    """An OpenCode synthetic notice message (a background shell finished)."""
    return {'id': ident, 'type': 'synthetic', 'text': text, 'description': 'the command', 'time': {'created': MS + 3},
            'metadata': {'source': 'shell', 'shellID': 'sh_1', 'state': 'completed', 'exit': 0}, **extra}


def golden_queued_records(current=False):
    rows = [record('user', 'start', uuid='user-1'),
            queued('a1', 'Dan\nsecond line', 'q1'), queued('a2', 'Dan rules: yes', 'q2'),
            queued('a3', 'task', 'q3', commandMode='task-notification'),
            queued('a4', 'relay', 'q4', origin={'kind': 'coordinator'}),
            queued('a5', 'reused', 'user-1'), queued('a6', '', 'empty'),
            queued('a7', [{'type': 'text', 'text': 'list one'}, {'type': 'image'},
                          {'type': 'text', 'text': 'list two'}], None)]
    if current:
        rows += [queued('c1', 'Manager-Session-261 writes: hello', 'c1'),
                 queued('c2', 'Conductor -046 of [ap:ABC123] rules, under [ap:DEF456]: yes', 'c2'),
                 queued('c3', 'helper on [ap:SOCK01] asks: hello', 'c3'),
                 queued('c4', 'Dan writes: yes', 'c4'),
                 queued('c5', 'Dan asks: hello', 'c5'),
                 queued('c6', 'Dan rules: relay wins', 'c6', origin={'kind': 'coordinator'}),
                 queued('c7', 'Dan rules: task wins', 'c7', commandMode='task-notification',
                        origin={'kind': 'coordinator'})]
    return rows


# Frozen from 23ca850 (legacy) and the identical da00c677 / 2b511c0 pre-U5 reducer (current).
LEGACY_QUEUED_BODY = (b'[{"seq":0,"role":"user","ts":1790858096789,"text":"start","id":"user-1"},'
    b'{"seq":1,"role":"user","ts":1790858096789,"text":"Dan\\nsecond line","id":"q1","origin":"queued"},'
    b'{"seq":2,"role":"user","ts":1790858096789,"text":"Dan rules: yes","id":"q2","origin":"steer"},'
    b'{"seq":3,"role":"user","ts":1790858096789,"text":"task","id":"q3","origin":"task-notification"},'
    b'{"seq":4,"role":"user","ts":1790858096789,"text":"relay","id":"q4","origin":"relay"},'
    b'{"seq":5,"role":"user","ts":1790858096789,"text":"reused","id":"a5","origin":"queued"},'
    b'{"seq":6,"role":"user","ts":1790858096789,"text":"list one\\nlist two","id":"a7","origin":"queued"}]')
CURRENT_QUEUED_BODY = LEGACY_QUEUED_BODY[:-1] + (
    b',{"seq":7,"role":"user","ts":1790858096789,"text":"Manager-Session-261 writes: hello","id":"c1","origin":"steer"},'
    b'{"seq":8,"role":"user","ts":1790858096789,"text":"Conductor -046 of [ap:ABC123] rules, under [ap:DEF456]: yes","id":"c2","origin":"steer"},'
    b'{"seq":9,"role":"user","ts":1790858096789,"text":"helper on [ap:SOCK01] asks: hello","id":"c3","origin":"steer"},'
    b'{"seq":10,"role":"user","ts":1790858096789,"text":"Dan writes: yes","id":"c4","origin":"steer"},'
    b'{"seq":11,"role":"user","ts":1790858096789,"text":"Dan asks: hello","id":"c5","origin":"steer"},'
    b'{"seq":12,"role":"user","ts":1790858096789,"text":"Dan rules: relay wins","id":"c6","origin":"relay"},'
    b'{"seq":13,"role":"user","ts":1790858096789,"text":"Dan rules: task wins","id":"c7","origin":"task-notification"}]')


@pytest.mark.parametrize('current,expected', [(False, LEGACY_QUEUED_BODY), (True, CURRENT_QUEUED_BODY)])
def test_t5_reducer_body_bytes_match_their_distinct_frozen_baselines(tmp_path, current, expected):
    path = jsonl(tmp_path / 'golden.jsonl', golden_queued_records(current))
    assert h.compact(h.reduce_claude(path).turns).encode() == expected
    assert (h.SCHEMA_VERSION, h.ARCHIVE_VERSION) == (3, 4)


def test_v3_claude_keeps_messages_delivered_mid_turn_with_their_origin_and_input_id(tmp_path):
    """Dan's message sent while the agent was busy, a steer, a relay and a queued task notification are all History
    turns now, each keyed by its input's own uuid; every turn the V2 reducer kept keeps its id."""
    task = '<task-notification>\n<task-id>b1</task-id>\n<summary>Background command "Doorbell" completed</summary>\n</task-notification>'
    rows = [record('user', 'prompt', uuid='u-prompt'),
            assistant('msg_1', [{'type': 'tool_use', 'id': 'toolu_1', 'name': 'Bash', 'input': {}}]),
            record('user', [{'type': 'tool_result', 'tool_use_id': 'toolu_1', 'content': 'SECRET OUTPUT'}], uuid='u-result'),
            queued('a-dan', '# Holding Visibility Plans\n\nslow down, please', 'in-dan', commandMode='prompt'),
            queued('a-steer', 'Dan rules: carry on (relayed by Manager-Session-238)', 'in-steer', commandMode='prompt'),
            queued('a-task', task, 'in-task', commandMode='task-notification',
                   origin={'kind': 'task-notification', 'producer': 'session-task'}, runId='r1'),
            queued('a-relay', 'URGENT from the Manager: stop now.', 'in-relay', origin={'kind': 'coordinator'}, isMeta=True),
            queued('a-reused', 'sent again', 'u-prompt', commandMode='prompt'),   # an input uuid a turn already carries
            queued('a-empty', '', 'in-empty', commandMode='prompt'),
            record('attachment', uuid='a-reminder', attachment={'type': 'total_tokens_reminder', 'text': 'SECRET REMINDER'}),
            assistant('msg_2', [{'type': 'text', 'text': 'done'}])]
    path = jsonl(tmp_path / (UUID + '.jsonl'), rows)
    r = h.reduce_claude(path, native_uuid=UUID)
    assert [(t['role'], t.get('origin'), t.get('id')) for t in r.turns] == [
        ('user', None, 'u-prompt'), ('assistant', None, 'msg_1'),
        ('user', 'queued', 'in-dan'), ('user', 'steer', 'in-steer'), ('user', 'task-notification', 'in-task'),
        ('user', 'relay', 'in-relay'), ('user', 'queued', 'a-reused'), ('assistant', None, 'msg_2')]
    assert r.turns[2]['text'] == '# Holding Visibility Plans\n\nslow down, please' and r.turns[4]['text'] == task
    assert r.turns[2]['ts'] == MS and h.valid_turns(r.turns) and 'SECRET' not in h.compact(r.turns)
    assert r.notes == {'unparsable_lines': 0, 'unknown_record_types': {}}
    # The V2 reducer's turns are exactly the non-queued ones, with the same ids: no existing ☆ key moves.
    v2 = h.reduce_claude(jsonl(tmp_path / 'v2.jsonl', [row for row in rows if row['type'] != 'attachment']), native_uuid=UUID)
    assert [(t['role'], t['id'], t['text']) for t in v2.turns] == [
        (t['role'], t['id'], t['text']) for t in r.turns if t.get('origin') not in ('queued', 'steer', 'relay', 'task-notification')]


def test_v3_opencode_keeps_the_end_of_turn_marker_and_notice_labels():
    multiline = '<shell id="sh_1" state="completed" command="cd /x && bash -c \'\nline two\n\'">\nSECRET OUTPUT\n</shell>'
    messages = [{'id': 'msg_u1', 'type': 'user', 'text': 'go', 'time': {'created': MS}},
                {'id': 'msg_a1', 'type': 'assistant', 'content': [{'type': 'tool', 'id': 'prt_1', 'name': 'shell',
                 'state': {'status': 'completed', 'input': {'command': 'sleep 1'}}}], 'time': {'created': MS + 1}},
                {'id': 'msg_a2', 'type': 'assistant', 'content': [{'type': 'text', 'text': 'waiting'}], 'time': {'created': MS + 2}},
                {'id': 'msg_i1', 'type': 'idle', 'outcome': 'succeeded', 'time': {'created': MS + 2}},
                notice('msg_n1', multiline),
                notice('msg_n2', 'The previous response was interrupted. Continue from where you left off.\nSECRET MORE'),
                notice('msg_n3', '<shell id="sh_2" state="completed" command="' + 'x' * 2000 + '">\nSECRET OUTPUT\n</shell>'),
                notice('msg_n4', ''),
                {'id': 'msg_a3', 'type': 'assistant', 'content': [{'type': 'text', 'text': 'done'}], 'time': {'created': MS + 4}},
                {'id': 'msg_i2', 'type': 'idle', 'time': {'created': MS + 5}},
                {'id': 'msg_s1', 'type': 'system', 'text': 'SECRET instructions changed'}]
    r = h.reduce_opencode(oc_info(), messages)
    assert [(t['id'], t.get('origin'), t.get('end')) for t in r.turns] == [
        ('msg_u1', None, None), ('msg_a1', None, None), ('msg_a2', None, 'succeeded'), ('msg_n1', 'synthetic', None),
        ('msg_n2', 'synthetic', None), ('msg_n3', 'synthetic', None), ('msg_a3', None, 'unknown')]
    assert r.turns[3]['text'] == '<shell id="sh_1" state="completed" command="cd /x && bash -c \'\nline two\n\'">'
    assert r.turns[4]['text'] == 'The previous response was interrupted. Continue from where you left off.'
    assert len(r.turns[5]['text']) == h.NOTICE_LABEL and r.turns[5]['text'].endswith('…')
    assert all(t['role'] == 'user' for t in r.turns[3:6]) and list(r.turns[2])[-1] == 'end'
    assert h.valid_turns(r.turns) and 'SECRET' not in h.compact(r.turns)
    assert r.notes == {'unparsable_lines': 0, 'unknown_record_types': {}}


def test_valid_turns_accepts_v1_v2_and_v3_bodies_and_nothing_else():
    user = {'seq': 0, 'role': 'user', 'ts': MS, 'text': 'prompt'}
    answer = {'seq': 1, 'role': 'assistant', 'ts': None, 'text': 'answer',
              'tools': [{'name': 'Read', 'status': 'ok', 'preview': '{}', 'child': None}], 'model': 'm'}
    assert h.valid_turns([user, answer])  # V1, as every body before the first bump
    v2 = [{**{k: user[k] for k in ('seq', 'role', 'ts', 'text')}, 'id': 'uuid-1', 'origin': 'interrupt'},
          {'seq': 1, 'role': 'assistant', 'ts': None, 'text': 'answer', 'id': 'msg_1',
           'tools': [{'name': 'Read', 'status': 'ok', 'preview': '{}', 'child': None, 'id': 'toolu_1'},
                     {'name': 'Bash', 'status': 'ok', 'preview': '{}', 'child': None}], 'model': 'm'}]
    assert h.valid_turns(v2) and h.valid_turns(v1(v2))
    v3 = [*v2, *({'seq': 2 + i, 'role': 'user', 'ts': MS, 'text': origin, 'id': 'in-' + origin, 'origin': origin}
                 for i, origin in enumerate(('queued', 'steer', 'relay', 'synthetic')))]
    v3[1] = {**v3[1], 'end': 'succeeded'}
    v3[-1] = {**v3[-1], 'end': 'unknown'}
    assert h.valid_turns(v3)
    misplaced = {'seq': 1, 'role': 'assistant', 'ts': None, 'text': 'answer', 'model': 'm', 'id': 'msg_1'}
    tool_first = [user, {**answer, 'tools': [{'id': 'toolu_1', 'name': 'Read', 'status': 'ok', 'preview': '{}', 'child': None}]}]
    end_first = [{'seq': 0, 'role': 'user', 'ts': MS, 'text': 'x', 'end': 'succeeded', 'origin': 'queued'}]
    for bad in ([user, misplaced], tool_first, [{**user, 'id': ''}], [{**user, 'id': 7}], [{**user, 'id': 'x' * 257}],
                [user, {**answer, 'tools': [{**answer['tools'][0], 'id': None}]}], end_first,
                [{**user, 'end': ''}], [{**user, 'end': 1}], [{**user, 'origin': 'idle'}], [{**user, 'origin': 'notice'}]):
        assert not h.valid_turns(bad)


# A user turn shaped exactly as the App writes a Reply: a header, Its Turn id, Summary, then Dan's words.
REPLY_TURN_ID = 'item:claude:cc-11111111-1111-4111-8111-111111111111@msg_previous'


def app_reply_turn(words='I want the earlier point kept with its own offset.'):
    return ('**↩ REPLY TO AN EARLIER MESSAGE.** This answers your reply in another conversation, not your latest '
            'message.\nIt began: “An earlier opening, not Dan\'s reply.”\n'
            'Turn id: `' + REPLY_TURN_ID + '`\n\n**Summary of what I am replying to:**\n\n> A summary.\n\n'
            '**User says:**\n\n' + words)


def write_one(tmp_path, turns, key='claude:cc-' + UUID):
    """Publish one synthetic capture through write_session and return (con, key)."""
    con = h.open_archive(tmp_path / 'archive.sqlite3')
    reduced = h.Reduced(turns=turns, witness=h.compact({'kind': 'fixture-turns'}),
                        raw_bytes=sum(len(str(t['text'])) for t in turns), cost=1.0, tokens=None)
    row = {'key': key, 'unit_key': 'program:ABC123', 'backend': 'claude', 'id': key.split(':', 1)[1],
           'kind': 'main', 'role': 'worker', 'created_at': MS, 'last_at': MS + 1000, 'source_json': '{}'}
    assert h.write_session(con, row, reduced, ledger={}, unit_telemetry=None) is True
    return con, key


def turn_segments(con, key):
    return [dict(row) for row in con.execute(
        'SELECT seq,author_kind,segments_json FROM session_turns WHERE key=? ORDER BY seq', (key,))]


def test_app_reply_turns_keep_offsets_and_item_keys_in_write_session_and_backfill_turns(tmp_path):
    from memory import l1_history as l1
    text = ('A plain opening paragraph.\n\n---\n\n' + app_reply_turn() + '\n\n---\n\nA plain closing paragraph.')
    con, key = write_one(tmp_path, [{'seq': 0, 'role': 'assistant', 'ts': MS, 'text': 'An answer.', 'id': 'a1'},
                                    {'seq': 1, 'role': 'user', 'ts': MS + 1, 'text': text, 'id': 'u1'}])
    try:
        rows = turn_segments(con, key)
        assert rows[1]['author_kind'] == 'dan'
        segments = json.loads(rows[1]['segments_json'])
        assert [segment['kind'] for segment in segments] == ['said', 'reply_prefix', 'reply_user', 'said']
        assert segments[1]['item_key'] == segments[2]['item_key'] == REPLY_TURN_ID
        assert text[segments[1]['start']:segments[1]['end']].startswith('**↩ REPLY TO AN EARLIER MESSAGE.**')
        assert text[segments[2]['start']:segments[2]['end']] == 'I want the earlier point kept with its own offset.'
        verdict, _ = l1._persisted_authorship({'text': text}, {'author_kind': 'dan',
                                                              'segments_json': rows[1]['segments_json']})
        assert verdict.reply_sections[0].item_key == REPLY_TURN_ID
        assert 'I want the earlier point kept' in verdict.text
        # The same body through the V3 backfill: identical author_kind, offsets and item_key.
        con.execute('UPDATE sessions SET archive_version=3 WHERE key=?', (key,))
        con.execute('DELETE FROM session_turns WHERE key=?', (key,))
        con.commit()
        assert h.backfill_turns(con, batch=10)['sessions'] == 1
        assert turn_segments(con, key) == rows
    finally:
        con.close()


def test_relayed_dan_segments_slice_his_exact_words_without_the_sender_label(tmp_path):
    from memory import l1_history as l1
    words = '"Keep the existing paths and take identity from the manifest."'
    text = ('\n\n   Dan writes: ' + words + ' \n\n'
            "Manager-Session-351 adds (its reading, not Dan's): I will keep both.\n"
            '(relayed by Manager-Session-351)')
    con, key = write_one(tmp_path, [{'seq': 0, 'role': 'user', 'ts': MS, 'text': text, 'id': 'u1'}])
    try:
        rows = turn_segments(con, key)
        assert rows[0]['author_kind'] == 'relayed_dan'
        segments = json.loads(rows[0]['segments_json'])
        assert len(segments) == 1 and segments[0]['kind'] == 'relayed'
        sliced = text[segments[0]['start']:segments[0]['end']]
        assert sliced == words
        assert 'Dan writes' not in sliced and 'relayed by' not in sliced and 'adds' not in sliced
        verdict, _ = l1._persisted_authorship({'text': text}, {'author_kind': 'relayed_dan',
                                                              'segments_json': rows[0]['segments_json']})
        assert verdict.kind == 'relayed' and verdict.text == words
    finally:
        con.close()


def test_backfilled_turns_mark_their_period_stale_so_the_next_export_reimages_it(archive_env):
    e, key = archive_env, 'opencode:' + SID
    h.archive(e.con, h.Selection(all=True), sources=e.sources, telemetry=e.telemetry)
    # An older archiver's V3 row: no turn table entries; the first image therefore carries none for it.
    e.con.execute('UPDATE sessions SET archive_version=3 WHERE key=?', (key,))
    e.con.execute('DELETE FROM session_turns WHERE key=?', (key,))
    e.con.commit()
    first = h.export_archive(e.con)
    assert not first['failures'] and [row['period'] for row in first['exported']] == ['2026-10']
    assert h.backfill_turns(e.con, batch=10)['sessions'] == 1
    assert '2026-10' in json.loads(h.meta_get(e.con, 'export_stale_periods') or '[]')
    second = h.export_archive(e.con)
    assert not second['failures'] and [row['period'] for row in second['exported']] == ['2026-10']
    rebuilt = e.tmp / 'rebuilt-after-backfill.sqlite3'
    h.rebuild(h.oc_history_settings.load().export_dir, rebuilt)
    restored = h.open_archive(rebuilt, readonly=True)
    try:
        assert restored.execute('SELECT archive_version FROM sessions WHERE key=?', (key,)).fetchone()[0] == 4
        assert restored.execute('SELECT count(*) FROM session_turns WHERE key=?', (key,)).fetchone()[0] == 2
    finally:
        restored.close()


@pytest.mark.parametrize('old_version', [1, 2])
def test_the_version_bump_copies_every_readable_conversation_again_once(archive_env, old_version):
    e = archive_env
    first = h.archive(e.con, h.Selection(all=True), sources=e.sources, telemetry=e.telemetry)
    assert first['archived'] == 2
    for key in (CC, 'opencode:' + SID):  # as an older archiver left them (V1: no ids)
        old = v1(body(e.con, key)) if old_version == 1 else body(e.con, key)
        raw = h.compact(old).encode('utf-8')
        e.con.execute('UPDATE bodies SET body=? WHERE key=?', (zlib.compress(raw, 6), key))
        e.con.execute('UPDATE sessions SET archive_version=?,body_sha256=? WHERE key=?',
                      (old_version, hashlib.sha256(raw).hexdigest(), key))
        assert h.valid_turns(old)
    again = h.archive(e.con, h.Selection(all=True), sources=e.sources, telemetry=e.telemetry)
    assert again['archived'] == 2 and again['unchanged'] == 0  # the same witnesses, copied again by the current reducers
    assert body(e.con, CC)[0]['id'] == 'record-user' and body(e.con, 'opencode:' + SID)[0]['id'] == 'u1'
    assert {r[0] for r in e.con.execute('SELECT archive_version FROM sessions')} == {4}
    third = h.archive(e.con, h.Selection(all=True), sources=e.sources, telemetry=e.telemetry)
    assert third['archived'] == 0 and third['unchanged'] == 2  # once only


def test_export_then_rebuild_round_trips_v3_bodies_beside_v1_and_v2_ones(archive_env):
    """A V3 row (mid-turn messages, an OpenCode notice and end marker) survives the backup file and a rebuild from the
    backups alone byte for byte, beside conversations last copied by the V1 and V2 archivers."""
    e = archive_env
    jsonl(e.path, [record('user', 'prompt'), assistant('msg_1', [{'type': 'tool_use', 'id': 'toolu_1', 'name': 'Bash', 'input': {}}]),
                   queued('a-dan', 'while you were busy', 'in-dan', commandMode='prompt'),
                   assistant('msg_2', [{'type': 'text', 'text': 'answered'}])])
    e.sources.messages[SID] += [{'id': 'i1', 'type': 'idle', 'outcome': 'succeeded', 'time': {'created': MS + 1001}},
                                notice('n1', '<shell id="sh_1" state="completed" command="make">\nSECRET\n</shell>')]
    second = 'opencode:ses_second12345678'
    e.sources.infos.append(oc_info('ses_second12345678'))
    e.sources.messages['ses_second12345678'] = copy.deepcopy(e.sources.messages[SID][:2])
    archive_and_export(e)
    stored = {key: body(e.con, key) for key in (CC, OC, second)}
    assert stored[CC][2]['origin'] == 'queued' and stored[OC][1]['end'] == 'succeeded' and stored[OC][2]['origin'] == 'synthetic'
    path = h.export_path(h.oc_history_settings.load(), MS)
    lines = export_lines(path)
    assert lines[0]['archive_version'] == 4
    for line in lines:
        if line['type'] != 'session':
            continue
        if line.get('key') == second:  # last copied by the version-1 archiver
            line['turns'], line['archive_version'] = v1(line['turns']), 1
            line['body_sha256'] = hashlib.sha256(h.compact(line['turns']).encode('utf-8')).hexdigest()
        elif line.get('key') == CC:    # V2 had no mid-turn turns: as the version-2 archiver copied it
            line['turns'] = [t for t in line['turns'] if 'origin' not in t]
            for seq, t in enumerate(line['turns']):
                t['seq'] = seq
            line['archive_version'] = 2
            line['body_sha256'] = hashlib.sha256(h.compact(line['turns']).encode('utf-8')).hexdigest()
    write_export(path, lines)
    result = h.rebuild(h.oc_history_settings.load().export_dir, e.tmp / 'rebuilt.sqlite3')
    rebuilt = h.open_archive(result['path'], readonly=True)
    try:
        assert dict(rebuilt.execute('SELECT key,archive_version FROM sessions')) == {CC: 2, OC: 4, second: 1}
        assert body(rebuilt, OC) == stored[OC] and h.valid_turns(body(rebuilt, OC))
        assert [t['id'] for t in body(rebuilt, CC)] == ['record-user', 'msg_1', 'msg_2'] and 'id' not in body(rebuilt, second)[0]
    finally:
        rebuilt.close()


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


@pytest.mark.parametrize('tombstone', [True, False], ids=['forgotten', 'removed-by-hand'])
@pytest.mark.parametrize('pruned_at', [None, MS + 5000], ids=['not-pruned', 'pruned'])
def test_program_rearchive_preserves_gone_transcript(archive_env, monkeypatch, capsys, tombstone, pruned_at):
    e, settings = archive_env, h.oc_history_settings.load()
    first = h.archive(e.con, h.Selection(program='ABC123'), sources=e.sources, telemetry=e.telemetry)
    if pruned_at is not None:
        e.con.execute('UPDATE sessions SET pruned_at=? WHERE key=?', (pruned_at, CC))
    h.finish_archive_run(e.con, settings, first, sources=e.sources)
    row = dict(e.con.execute('SELECT * FROM sessions WHERE key=?', (CC,)).fetchone())
    turns = body(e.con, CC)
    assert row['turns'] == 2 and json.loads(row['witness'])['kind'] == 'claude-transcript'
    assert row['pruned_at'] == pruned_at and [t['text'] for t in turns] == ['prompt', 'answer']
    path = h.export_path(settings, row['created_at'])
    exported = next(line for line in export_lines(path) if line.get('key') == CC)
    assert exported['turns'] == turns and exported['body_sha256'] == row['body_sha256']
    assert exported['witness'] == row['witness']
    assert h.verified(CC, con=e.con, sources=e.sources) == (True, 'ok')
    before, backup, modified = data_rows(e.con), path.read_bytes(), path.stat().st_mtime_ns
    telemetry_reads = (list(e.telemetry.sessions), list(e.telemetry.programs))

    e.path.unlink()  # our synthetic transcript, never a live source
    e.sources._transcripts = None
    if tombstone:
        e.sources.records[0].update(owner='gone', archived={'at': MS + 5000, 'key': CC, 'by': 'forget'})
    monkeypatch.setattr(h, 'Sources', lambda: e.sources)
    monkeypatch.setattr(h, 'Telemetry', lambda metrics: e.telemetry)
    for run in ('direct', 'cli', 'dry-run', 'cli-again'):
        if run == 'direct':
            result = h.archive(e.con, h.Selection(program='ABC123'), sources=e.sources, telemetry=e.telemetry)
            h.finish_archive_run(e.con, settings, result, sources=e.sources)
        else:
            argv = ['archive', '--program', 'ABC123'] + (['--dry-run'] if run == 'dry-run' else [])
            assert h.main(argv) == 0
            result = json.loads(capsys.readouterr().out)
        current = dict(e.con.execute('SELECT * FROM sessions WHERE key=?', (CC,)).fetchone())
        current_export = next(line for line in export_lines(path) if line.get('key') == CC)
        verification = h.verified(CC, con=e.con, sources=e.sources)
        assert data_rows(e.con) == before, h.compact({
            'run': run, 'turns': current['turns'], 'witness_kind': json.loads(current['witness'])['kind'],
            'body': [t['text'] for t in body(e.con, CC)], 'export_turns': current_export['turns'],
            'verified': verification, 'archived': result['archived'], 'failed': result['failed']})
        assert body(e.con, CC) == turns and current_export == exported
        assert path.read_bytes() == backup and path.stat().st_mtime_ns == modified
        assert result['archived'] == result['failed'] == 0 and result['unchanged'] == 2
        assert result['written'] == result['failures'] == [] and result['source_gone'] == [CC]
        if run == 'dry-run':
            assert result['verification']['reasons']['source-gone'] == 1
        else:
            assert result['exports'] == {'exported': [], 'failures': []}
        assert verification == (False, 'source-gone')
        assert (e.telemetry.sessions, e.telemetry.programs) == telemetry_reads


@pytest.mark.parametrize('stored_witness', [None, 'not-json', 'null', '{}', '{"kind":"opencode-session"}',
                                          '[' * 2000 + ']' * 2000],
                         ids=['record', 'bad-json', 'non-object', 'no-kind', 'other-kind', 'deep-json'])
def test_program_record_only_refresh_requires_record_witness(archive_env, stored_witness):
    e = archive_env
    transcript = e.path.read_bytes()
    e.path.unlink()  # a launch that has never written a transcript in this census
    result = h.archive(e.con, h.Selection(program='ABC123'), sources=e.sources, telemetry=e.telemetry)
    assert result['failed'] == 0 and CC in result['written']
    row = e.con.execute('SELECT * FROM sessions WHERE key=?', (CC,)).fetchone()
    assert row['turns'] == 0 and json.loads(row['witness'])['kind'] == 'claude-record'
    if stored_witness is not None:
        e.con.execute('UPDATE sessions SET witness=? WHERE key=?', (stored_witness, CC))
    before, changes = data_rows(e.con), e.con.total_changes
    e.sources.records[0]['generation'] += 1
    result = h.archive(e.con, h.Selection(program='ABC123'), sources=e.sources, telemetry=e.telemetry)
    assert result['failed'] == 0 and result['failures'] == []
    if stored_witness is not None:
        assert data_rows(e.con) == before and e.con.total_changes == changes
        assert result['written'] == [] and result['unchanged'] == 2 and result['source_gone'] == [CC]
    else:
        assert result['written'] == [CC] and body(e.con, CC) == []
        row = e.con.execute('SELECT * FROM sessions WHERE key=?', (CC,)).fetchone()
        assert row['witness'] == h.claude_record_witness(e.sources.records[0])
        e.path.write_bytes(transcript)
        e.sources._transcripts = None
        result = h.archive(e.con, h.Selection(program='ABC123'), sources=e.sources, telemetry=e.telemetry)
        h.finish_archive_run(e.con, h.oc_history_settings.load(), result, sources=e.sources)
        row = e.con.execute('SELECT * FROM sessions WHERE key=?', (CC,)).fetchone()
        assert result['written'] == [CC] and result['failed'] == 0
        assert row['turns'] == 2 and json.loads(row['witness'])['kind'] == 'claude-transcript'
        assert [t['text'] for t in body(e.con, CC)] == ['prompt', 'answer']
        assert h.verified(CC, con=e.con, sources=e.sources) == (True, 'ok')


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


def test_an_opencode_sessions_program_is_metas_ladder_through_its_parent_seat(archive_env):
    """M8 (spec [ap:VXED27] §5): History attributes an OpenCode session by Meta's one ownership ladder over its whole
    read (engine.meta.rules, not a stub): an unstamped quick helper whose parent seat is the program's worker is that
    program's. The old rule (opencode_row's program, else a warm fork's stamp or seat title) followed only a plain
    child's parentID, so it archived this helper as of no program."""
    e = archive_env
    helper = oc_info('ses_helperU4ABC123', metadata={'kind': 'helper', 'quick': True, 'parent_seat': SID})
    e.sources.infos.append(helper)
    e.sources.messages[helper['id']] = []
    result = h.archive(e.con, h.Selection(all=True), sources=e.sources, telemetry=e.telemetry)
    assert result['failed'] == 0 and 'ABC123' in result['programs']
    row = e.con.execute('SELECT program_core, unit_key FROM sessions WHERE id=?', (helper['id'],)).fetchone()
    assert tuple(row) == ('ABC123', 'program:ABC123')
    attributed = h.programs_for_opencode({i['id']: i for i in e.sources.infos})
    assert attributed[helper['id']][0] == 'ABC123' and attributed[helper['id']][2] is None
    assert attributed[SID][0] == 'ABC123' and attributed[SID][1]['kind'] == 'worker'   # display fields: opencode_row's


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


def export_lines(path):
    with gzip.open(path, 'rt', encoding='utf-8') as f:
        return [json.loads(line) for line in f]


def write_export(path, lines):
    with gzip.open(path, 'wt', encoding='utf-8') as f:
        for line in lines:
            f.write(h.compact(line) + '\n')


def archive_and_export(e, settings=None):
    h.archive(e.con, h.Selection(all=True), sources=e.sources, telemetry=e.telemetry)
    return h.export_archive(e.con, settings)


def data_rows(con):
    return {table: [tuple(r) for r in con.execute('SELECT * FROM ' + table + ' ORDER BY 1')]
            for table in ('sessions', 'units', 'bodies')}


def test_export_complete_atomic_and_idempotent(archive_env, monkeypatch):
    e = archive_env
    h.archive(e.con, h.Selection(all=True), sources=e.sources, telemetry=e.telemetry)
    events, replace_file, fsync = [], os.replace, os.fsync

    def sync(fd):
        events.append('fsync')
        fsync(fd)

    def publish(source, target):
        assert Path(source).parent == Path(target).parent
        assert events[-1] == 'fsync'
        events.append('replace')
        replace_file(source, target)

    monkeypatch.setattr(os, 'fsync', sync)
    monkeypatch.setattr(os, 'replace', publish)
    result = h.export_archive(e.con)
    assert not result['failures'] and len(result['exported']) == 1
    path = Path(result['exported'][0]['path'])
    lines = export_lines(path)
    head = lines[0]
    assert head['archive']['format'] == 'session-history-archive' and head['archive']['format_version'] == 1
    assert head['archive']['name'] == 'Session history 2026-10' and head['archive']['exported_at'].endswith('Z')
    assert head['month'] == '2026-10' and head['sessions'] == 2 and head['units'] == 1
    unit = lines[1]
    assert set(unit) == {'type', *h.UNIT_COLUMNS}
    assert {line['type'] for line in lines[2:]} == {'session', 'facts', 'session_turns'}
    for line in (line for line in lines[2:] if line['type'] == 'session'):
        assert set(line) == {'type', *h.SESSION_COLUMNS}
        assert isinstance(line['turns'], list)
        assert hashlib.sha256(h.compact(line['turns']).encode()).hexdigest() == line['body_sha256']
    assert events == ['fsync', 'replace']
    changes, before = e.con.total_changes, path.stat().st_mtime_ns
    assert h.export_archive(e.con) == {'exported': [], 'failures': []}
    assert e.con.total_changes == changes and path.stat().st_mtime_ns == before


def test_export_rebuild_equal_and_uses_exports_alone(archive_env, monkeypatch):
    e = archive_env
    archive_and_export(e)
    expected = data_rows(e.con)
    settings = h.oc_history_settings.load()
    monkeypatch.setattr(h, 'Sources', lambda *a, **kw: (_ for _ in ()).throw(AssertionError('source read')))
    monkeypatch.setattr(h, 'Telemetry', lambda *a, **kw: (_ for _ in ()).throw(AssertionError('telemetry read')))
    target = e.tmp / 'rebuilt.sqlite3'
    result = h.rebuild(settings.export_dir, target)
    assert result['sessions'] == result['bodies'] == 2 and result['units'] == 1
    rebuilt = h.open_archive(target, readonly=True)
    try:
        assert data_rows(rebuilt) == expected
        assert all(h.meta_get(rebuilt, key) is not None for key in ('schema_version', 'archive_version', 'created_at'))
    finally:
        rebuilt.close()


def test_session_notes_are_untouched_by_archive_export_and_rebuild(archive_env):
    """Life cycle: archive without trim, and rebuilding the compact database. Neither reads or writes the note file."""
    e = archive_env
    settings = h.oc_history_settings.load()
    path = Path(settings.mark_path('session_notes'))
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b'{"saved":"unchanged"}\n')
    before = path.read_bytes(), path.stat().st_mtime_ns
    archive_and_export(e)
    assert h.rebuild(settings.export_dir, e.tmp / 'rebuilt.sqlite3')['sessions'] == 2
    assert (path.read_bytes(), path.stat().st_mtime_ns) == before


def test_missing_archive_is_seeded_from_backups_before_any_writer_runs(archive_env):
    """Piece E (1): a writer verb never starts an empty archive over existing monthly backups."""
    e = archive_env
    archive_and_export(e)
    expected = data_rows(e.con)
    e.con.close()
    settings = h.oc_history_settings.load()
    for suffix in ('', '-wal', '-shm'):
        Path(settings.archive_path + suffix).unlink(missing_ok=True)
    image = next(Path(settings.export_dir).glob('session-history-*.jsonl.gz'))
    before = export_lines(image)
    assert h.main(['export']) == 0
    seeded = h.open_archive(settings.archive_path, readonly=True)
    try:
        assert data_rows(seeded) == expected
    finally:
        seeded.close()
    assert [line for line in export_lines(image) if line['type'] == 'session'] == [line for line in before if line['type'] == 'session']
    assert h.seed_missing(settings) is None  # present now: nothing more to seed


def test_backup_writer_keeps_a_conversation_the_archive_never_saw(archive_env):
    """Piece E (2): republishing a month never drops a conversation that is in the old image but has no archive row."""
    e = archive_env
    archive_and_export(e)
    gone = next(r['key'] for r in e.con.execute("SELECT key FROM sessions WHERE backend='opencode'"))
    e.con.execute('BEGIN')
    e.con.execute('DELETE FROM bodies WHERE key=?', (gone,))
    e.con.execute('DELETE FROM sessions WHERE key=?', (gone,))
    e.con.execute('UPDATE sessions SET archived_at=archived_at+5')  # the month is stale: it is written again
    e.con.execute('COMMIT')
    result = h.export_archive(e.con)
    assert len(result['exported']) == 1 and not result['failures']
    lines = export_lines(Path(result['exported'][0]['path']))
    assert gone in [line['key'] for line in lines if line['type'] == 'session']
    assert lines[0]['carried'] == 1 and lines[0]['sessions'] == 1
    target = e.tmp / 'rebuilt.sqlite3'
    assert h.rebuild(h.oc_history_settings.load().export_dir, target)['sessions'] == 2


def test_h3_sweep_has_no_marks_result_or_retired_folder(archive_env, monkeypatch):
    """Marks are written in place; a sweep never copies even a planted legacy star file."""
    e = archive_env
    monkeypatch.setenv('HOME', str(e.tmp / 'old-home'))
    settings = h.oc_history_settings.load()
    legacy = Path.home() / '.local/state/opencode-companion/transcription-pane/session-pins.json'
    legacy.parent.mkdir(parents=True)
    legacy.write_text('{"schemaVersion":1,"pins":{"program:OLD001":{"pinned_at":1}}}')
    pins = SessionPins()
    pins.set('program:APP001')
    before = mark_snapshot()
    h.meta_set(e.con, 'seals_backfilled_at', MS)
    result = h.sweep(e.con, settings, sources=e.sources, telemetry=e.telemetry)
    assert 'marks' not in result
    assert not (Path(settings.library_dir) / 'marks').exists()
    assert mark_snapshot() == before


def test_rebuild_unit_newest_archived_image_across_months(archive_env):
    e = archive_env
    e.sources.infos[0]['time']['created'] = 1788220800000  # September, same unit as October Claude
    archive_and_export(e)
    old = dict(e.con.execute('SELECT * FROM units').fetchone())
    e.con.execute('UPDATE units SET archived_at=?,telemetry_json=?', (old['archived_at'] + 100, '{"newest":true}'))
    h.export_archive(e.con, month='2026-09')  # newest image in the FIRST file, old image in the later one
    result = h.rebuild(h.oc_history_settings.load().export_dir, e.tmp / 'rebuilt.sqlite3')
    rebuilt = h.open_archive(result['path'], readonly=True)
    try:
        assert dict(rebuilt.execute('SELECT * FROM units').fetchone()) == dict(e.con.execute('SELECT * FROM units').fetchone())
        assert json.loads(rebuilt.execute('SELECT telemetry_json FROM units').fetchone()[0]) == {'newest': True}
    finally:
        rebuilt.close()


@pytest.mark.parametrize('reason', ['ok', 'not-archived', 'body-missing', 'body-corrupt', 'body-incomplete',
                                  'version-unknown', 'witness-changed', 'source-gone', 'export-missing', 'export-stale'])
def test_verified_every_fixed_reason(archive_env, reason):
    e = archive_env
    archive_and_export(e)
    settings, key = h.oc_history_settings.load(), CC
    if reason == 'not-archived':
        key = 'claude:cc-not-present'
    elif reason == 'body-missing':
        e.con.execute('DELETE FROM bodies WHERE key=?', (key,))
    elif reason == 'body-corrupt':
        e.con.execute('UPDATE bodies SET body=? WHERE key=?', (b'not zlib', key))
    elif reason == 'body-incomplete':
        e.con.execute('UPDATE sessions SET notes_json=? WHERE key=?', ('{"unparsable_lines":1}', key))
    elif reason == 'version-unknown':
        e.con.execute('UPDATE sessions SET archive_version=? WHERE key=?', (h.ARCHIVE_VERSION + 1, key))  # newer than this archiver
    elif reason == 'witness-changed':
        with e.path.open('ab') as f:
            f.write((json.dumps(record('user', 'changed')) + '\n').encode())
    elif reason == 'source-gone':
        e.path.unlink()  # synthetic fixture, never a live source
    elif reason == 'export-missing':
        h.export_path(settings, MS).unlink()  # our synthetic backup only
    elif reason == 'export-stale':
        path = h.export_path(settings, MS)
        lines = export_lines(path)
        for line in lines:
            if line.get('key') == key:
                line['witness'] = '{}'
        write_export(path, lines)
    assert h.verified(key, con=e.con, sources=e.sources) == (reason == 'ok', reason)


@pytest.mark.parametrize('fault', ['codec', 'hash', 'count', 'shape', 'bad-json', 'bad-notes', 'deep-json'])
def test_verified_v1_integrity_faults(archive_env, fault):
    e = archive_env
    archive_and_export(e)
    if fault == 'codec':
        e.con.execute('PRAGMA ignore_check_constraints=ON')
        e.con.execute("UPDATE bodies SET codec='other' WHERE key=?", (CC,))
    elif fault == 'hash':
        e.con.execute("UPDATE sessions SET body_sha256='wrong' WHERE key=?", (CC,))
    elif fault == 'count':
        e.con.execute('UPDATE sessions SET turns=999 WHERE key=?', (CC,))
    elif fault == 'bad-notes':
        e.con.execute("UPDATE sessions SET notes_json='no json' WHERE key=?", (CC,))
    else:
        raw = (b'[' * 2000 + b']' * 2000 if fault == 'deep-json' else b'not-json' if fault == 'bad-json'
               else b'[{"seq":0,"role":"system","ts":null,"text":"bad"}]')
        e.con.execute('UPDATE bodies SET body=? WHERE key=?', (zlib.compress(raw), CC))
        e.con.execute('UPDATE sessions SET body_sha256=? WHERE key=?', (hashlib.sha256(raw).hexdigest(), CC))
    assert h.verified(CC, con=e.con, sources=e.sources) == (False, 'body-corrupt')


def test_verified_scans_whole_witness_even_when_cheap_stat_matches(archive_env):
    e = archive_env
    archive_and_export(e)
    before = e.path.stat()
    data = e.path.read_bytes().replace(b'record-assistant', b'changed-record-x')
    assert len(data) == before.st_size
    e.path.write_bytes(data)
    os.utime(e.path, ns=(before.st_atime_ns, before.st_mtime_ns))
    row = e.con.execute('SELECT * FROM sessions WHERE key=?', (CC,)).fetchone()
    assert h.cheap_match(row, path=e.path)
    assert h.verified(CC, con=e.con, sources=e.sources) == (False, 'witness-changed')


def test_verified_source_read_error_is_not_source_gone_or_ok(archive_env, monkeypatch):
    e = archive_env
    archive_and_export(e)
    monkeypatch.setattr(e.sources, 'live_witness', lambda row: (_ for _ in ()).throw(OSError('unavailable')))
    assert h.verified(CC, con=e.con, sources=e.sources) == (False, 'witness-changed')


def test_midturn_opencode_rearchives_after_idle_marker(archive_env):
    e = archive_env
    e.sources.infos[0]['time']['idle'] = None
    e.sources.messages[SID][-1]['content'].append({'type': 'tool', 'name': 'run',
                                                'state': {'status': 'running', 'input': {}}})
    archive_and_export(e)
    assert body(e.con, OC)[-1]['tools'][0]['status'] == 'unknown'
    e.sources.messages[SID][-1]['content'][-1]['state']['status'] = 'completed'
    e.sources.messages[SID].append({'type': 'idle', 'time': {'created': MS + 5000}})
    e.sources.infos[0]['time']['idle'] = MS + 5000  # time.updated deliberately stays unchanged
    assert h.verified(OC, con=e.con, sources=e.sources) == (False, 'witness-changed')
    result = h.archive(e.con, h.Selection(idle=24), sources=e.sources, telemetry=e.telemetry)
    assert result['written'] == [OC]
    h.export_archive(e.con)
    assert body(e.con, OC)[-1]['tools'][0]['status'] == 'ok'
    assert h.verified(OC, con=e.con, sources=e.sources) == (True, 'ok')


def test_killed_after_commit_before_export_healed_on_unchanged_run(archive_env):
    e = archive_env
    h.archive(e.con, h.Selection(all=True), sources=e.sources, telemetry=e.telemetry)
    # The process could be killed here. It left durable rows, not an export.
    assert not Path(h.oc_history_settings.load().export_dir).exists()
    result = h.archive(e.con, h.Selection(all=True), sources=e.sources, telemetry=e.telemetry)
    assert result['archived'] == 0
    assert len(h.export_archive(e.con)['exported']) == 1
    assert h.verified(CC, con=e.con, sources=e.sources) == (True, 'ok')


def test_year_grain_keeps_old_months_and_v3_uses_current_grain(archive_env):
    e = archive_env
    archive_and_export(e)
    month_settings = h.oc_history_settings.load()
    settings = replace(month_settings, export_grain='year')
    assert h.verified(CC, con=e.con, sources=e.sources, settings=settings) == (False, 'export-missing')
    result = h.export_archive(e.con, settings)
    path = Path(settings.export_dir) / 'session-history-2026.jsonl.gz'
    assert result['exported'][0]['period'] == '2026' and path.exists()
    header = export_lines(path)[0]
    assert header['month'] == '2026' and header['archive']['name'] == 'Session history 2026'
    assert h.export_path(month_settings, MS).exists()
    assert h.verified(CC, con=e.con, sources=e.sources, settings=settings) == (True, 'ok')
    rebuilt = h.rebuild(settings.export_dir, e.tmp / 'year-rebuilt.sqlite3')
    con = h.open_archive(rebuilt['path'], readonly=True)
    try:
        assert data_rows(con) == data_rows(e.con)
    finally:
        con.close()


def test_export_index_invalidates_on_atomic_replacement(archive_env):
    e = archive_env
    archive_and_export(e)
    settings, exports = h.oc_history_settings.load(), h.ExportIndex(h.oc_history_settings.load())
    assert h.verified(CC, con=e.con, sources=e.sources, exports=exports) == (True, 'ok')
    path, temp = h.export_path(settings, MS), e.tmp / 'replacement.gz'
    write_export(temp, [export_lines(path)[0]])  # same folder publication mechanism, now missing its sessions
    os.replace(temp, path)
    assert h.verified(CC, con=e.con, sources=e.sources, exports=exports) == (False, 'export-stale')


def test_status_missing_is_empty_and_setting_problems_reported_once(tmp_path, monkeypatch, capsys):
    config = tmp_path / 'settings.json'
    settings = h.oc_history_settings.load()
    config.write_text(json.dumps({**{k: getattr(settings, k) for k in (
        'archive_path', 'export_dir', 'library_dir', 'lock_dir')}, 'sweep_idle_hours': 'wrong'}))
    monkeypatch.setenv('OC_SESSION_HISTORY_CONFIG', str(config))
    assert h.main(['status']) == 0
    output = capsys.readouterr().out
    result = json.loads(output)
    assert result['status'] == 'empty' and result['sessions'] == result['units'] == 0
    assert output.count('wrong type') == 1 and not Path(settings.archive_path).exists()


class FakeWorkflowy:
    def __init__(self, notes, created=None):
        self.notes, self.created = notes, created or {}
        self.calls, self.active, self.high_water = [], 0, 0

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        pass

    async def visit(self, call):
        self.calls.append(call)
        self.active += 1
        self.high_water = max(self.high_water, self.active)
        await h.asyncio.sleep(0)
        self.active -= 1

    async def read_note(self, handle):
        await self.visit(('read_note', handle))
        value = self.notes[handle[4:-1] if handle.startswith('[ap:') else handle]
        if isinstance(value, Exception):
            raise value
        return value if isinstance(value, tuple) else ('synthetic program', value)

    async def call(self, family, verb, params):
        if (family, verb) == ('node', 'scry'):   # a root's direct children, by name (a ConductorState found by title)
            await self.visit(('scry', params['root_handle']))
            children = self.notes.get('children:' + params['root_handle'][4:-1], [])
            return json.dumps({'root': {'id': params['root_handle']}, 'children': children})
        assert (family, verb) == ('anchor', 'dock.peek')  # no write verb
        core = params['dock_handle'][4:-1]
        await self.visit((verb, core))
        return json.dumps({'rows': [{'ap_id': '[ap:SEALED]', 'created_at': self.created[core]}]
                           if core in self.created else []})


def root_note(seal=None, state=None):
    return '```yaml\nprogram_interface:\n  seal: ' + ('"' + seal + '"' if seal else 'null') + (
        '\n  state: ' + state if state else '') + '\n```'


def test_backfill_reuses_seal_lookup_two_reads_reopened_and_fallback(archive_env, monkeypatch):
    e = archive_env
    archive_and_export(e)
    import oc_sessions
    monkeypatch.setattr(oc_sessions, 'READ_CONCURRENCY', 2)
    h.oc_seal_ledger.append('KNO001', 111, '[ap:SEALED]', 'oc_seal')
    wf = FakeWorkflowy({'ABC123': root_note('[ap:SEALED]', 'sealed'),
                       'DEF456': root_note('[ap:SEALED]'),
                       'REOP01': root_note('[ap:SEALED]', 'reopened'), 'UNSEAL': root_note()},
                      {'ABC123': 321})
    programs = {'ABC123': MS, 'DEF456': MS + 50, 'REOP01': MS, 'UNSEAL': MS, 'KNO001': MS}
    result = h.backfill_seals(e.con, programs=programs, workflowy_factory=lambda: wf)
    assert result['cores'] == 4 and result['sealed'] == 2 and result['workflowy_reads'] == 6
    assert result['fallbacks'] == ['DEF456'] and not result['failures'] and wf.high_water <= 2
    ledger = h.oc_seal_ledger.read()
    assert ledger['ABC123']['sealed_at'] == 321000 and ledger['ABC123']['by'] == 'backfill'
    assert ledger['ABC123']['seal'] == '[ap:SEALED]' and ledger['DEF456']['sealed_at'] == MS + 50
    assert 'REOP01' not in ledger and 'UNSEAL' not in ledger and ledger['KNO001']['by'] == 'oc_seal'
    assert h.meta_get(e.con, 'seals_backfilled_at') is not None
    log = (Path(h.oc_history_settings.load().archive_path).parent / 'history-operations.log').read_text()
    assert 'using last activity' in log and '"workflowy_reads":6' in log


def test_r2_reads_root_and_seal_notes_stored_with_escaped_quotes():
    """A 3DDO5P-shaped program: the root's YAML and its seal note both stored with &quot;."""
    root = ('```yaml\nprogram_interface:\n  schema_version: 1\n  seal: &quot;[ap:FGYGHG]&quot;\n'
            '  sessions: []\n```')
    seal = '```yaml\nprogram_seal:\n  program: &quot;[ap:3DDO5P]&quot;\n  state: sealed\n```'
    wf = FakeWorkflowy({'3DDO5P': root, 'FGYGHG': seal})
    facts = t._trim_program_notes(['3DDO5P'], {'3DDO5P': {'seal': None}}, lambda: wf)
    assert facts['3DDO5P']['seal'] == '[ap:FGYGHG]' and facts['3DDO5P']['sealed'] is True


def test_backfill_never_reseals_a_reopened_core(archive_env):
    e = archive_env
    h.oc_seal_ledger.append('REOP02', 5, '[ap:SEALED]', 'oc_seal', state='reopened')
    wf = FakeWorkflowy({'REOP02': root_note('[ap:SEALED]', 'sealed')})
    result = h.backfill_seals(e.con, programs={'REOP02': MS}, workflowy_factory=lambda: wf)
    assert result['cores'] == 0 and wf.calls == [] and 'REOP02' not in h.oc_seal_ledger.read()


def test_backfill_failure_counted_for_next_sweep_not_immediate_retry(archive_env):
    e = archive_env
    wf = FakeWorkflowy({'ABC123': OSError('Workflowy down')})
    result = h.backfill_seals(e.con, programs={'ABC123': MS}, workflowy_factory=lambda: wf)
    assert result['workflowy_reads'] == 1 and len(result['failures']) == 1 and len(wf.calls) == 1
    assert h.meta_get(e.con, 'seals_backfilled_at') is None and h.oc_seal_ledger.read() == {}


def test_sweep_first_backfill_once_and_records_ms_meta(archive_env):
    e = archive_env
    wf = FakeWorkflowy({'ABC123': root_note('[ap:SEALED]', 'sealed')}, {'ABC123': 321})
    result = h.sweep(e.con, sources=e.sources, telemetry=e.telemetry, workflowy_factory=lambda: wf)
    assert result['archived'] == 2 and result['seals']['workflowy_reads'] == 2
    assert e.con.execute('SELECT sealed_at FROM units').fetchone()[0] == 321000
    before = len(wf.calls)
    again = h.sweep(e.con, sources=e.sources, telemetry=e.telemetry, workflowy_factory=lambda: wf)
    assert again['unchanged'] == 2 and again['archived'] == 0 and 'seals' not in again
    assert len(wf.calls) == before and not again['exports']['exported']
    assert int(h.meta_get(e.con, 'last_sweep_at')) > 1000000000000
    summary = json.loads(h.meta_get(e.con, 'last_sweep'))
    assert summary['archived'] == summary['failed'] == 0 and summary['unchanged'] == 2


def test_seal_metadata_change_republishes_all_unit_months_without_rewriting_sessions(archive_env):
    e = archive_env
    e.sources.infos[0]['time']['created'] = 1788220800000  # September
    h.meta_set(e.con, 'seals_backfilled_at', MS)
    first = h.sweep(e.con, sources=e.sources, telemetry=e.telemetry)
    assert len(first['exports']['exported']) == 2
    sessions = [dict(r) for r in e.con.execute('SELECT * FROM sessions ORDER BY key')]
    h.oc_seal_ledger.append('ABC123', MS + 5000, '[ap:SEALED]', 'oc_seal')
    second = h.sweep(e.con, sources=e.sources, telemetry=e.telemetry)
    assert second['archived'] == 0 and second['seal_units_updated'] == ['program:ABC123']
    assert {e['period'] for e in second['exports']['exported']} == {'2026-09', '2026-10'}
    assert [dict(r) for r in e.con.execute('SELECT * FROM sessions ORDER BY key')] == sessions
    for image in second['exports']['exported']:
        assert export_lines(image['path'])[1]['sealed_at'] == MS + 5000


def test_source_program_census_is_metadata_only(archive_env, monkeypatch):
    e = archive_env
    monkeypatch.setattr(h, 'reduce_claude', lambda *a, **kw: (_ for _ in ()).throw(AssertionError('body read')))
    programs, failures = h.source_programs(e.sources)
    assert programs == {'ABC123': MS + 2000} and failures == []
    assert e.sources.metrics.host_calls == [{'execution_ids': ['cc-' + UUID]}]
    assert e.sources.message_reads == []


def test_native_fork_copy_is_retained_but_live_facts_exclude_it(tmp_path):
    prompt = f'You are a FORK (session cc-{UUID}) of cc-aaaaaaaa-bbbb-4ccc-8ddd-eeeeeeeeeeee'
    rows = [{'type': 'queue-operation', 'timestamp': '2026-10-02T00:00:00Z', 'content': prompt},
            record('user', 'copied base'), assistant('base', [{'type': 'text', 'text': 'copied answer'}], effort='low'),
            record('user', prompt, timestamp='2026-10-02T00:00:00Z'),
            assistant('own', [{'type': 'text', 'text': 'own answer'}], effort='high', timestamp='2026-10-02T00:01:00Z')]
    rows[2]['message']['model'] = 'base-model'
    path = jsonl(tmp_path / (UUID + '.jsonl'), rows)
    result = h.reduce_claude(path, native_uuid=UUID, fork_at=h.stamp_ms('2026-10-02T00:00:00Z') / 1000)
    assert result.fork and [t['text'] for t in result.turns] == ['copied base', 'copied answer', prompt, 'own answer']
    assert result.facts['models'] == ['claude-fixture'] and result.facts['levels'] == ['high']
    assert result.facts['firstAt'] == h.stamp_ms('2026-10-02T00:00:00Z') / 1000


def test_cli_archive_dry_run_uses_shared_verified_and_writes_nothing(archive_env, monkeypatch, capsys):
    e = archive_env
    monkeypatch.setattr(h, 'Sources', lambda: e.sources)
    monkeypatch.setattr(h, 'Telemetry', lambda metrics: e.telemetry)
    assert h.main(['archive', '--all', '--dry-run']) == 0
    result = json.loads(capsys.readouterr().out)
    assert result['archived'] == 2 and result['verification']['reasons'] == {'not-archived': 2}
    assert e.con.execute('SELECT count(*) FROM sessions').fetchone()[0] == 0
    assert not Path(h.oc_history_settings.load().export_dir).exists()


def test_cropped_unicode_tool_outputs_do_not_fail_raw_byte_accounting(archive_env):
    e = archive_env
    e.sources.messages[SID][-1]['content'].append({'type': 'tool', 'name': 'read', 'state': {
        'status': 'completed', 'input': {'file': 'snow-雪'},
        'content': [{'type': 'text', 'text': 'discarded output ' + chr(0xD83D)}],
        'metadata': {'output': 'discarded metadata ' + chr(0xDCE6)}}})
    result = archive_and_export(e)
    assert not result['failures']
    row = e.con.execute('SELECT * FROM sessions WHERE key=?', (OC,)).fetchone()
    assert row['raw_bytes'] == sum(len(h.compact(m).encode('utf-8', 'backslashreplace')) for m in e.sources.messages[SID])
    kept = h.compact(body(e.con, OC)).encode('utf-8')  # required strict canonical form still succeeds
    assert '雪'.encode() in kept and b'discarded' not in kept
    assert h.verified(OC, con=e.con, sources=e.sources) == (True, 'ok')


def test_meta_child_link_exists_even_before_a_child_transcript(archive_env):
    e = archive_env
    jsonl(e.path, [assistant('spawn', [{'type': 'tool_use', 'id': 'orphan-spawn', 'name': 'Agent', 'input': {}}])])
    meta = e.path.with_suffix('') / 'subagents/agent-pending.meta.json'
    meta.parent.mkdir(parents=True)
    meta.write_text(json.dumps({'toolUseId': 'orphan-spawn', 'agentType': 'Explore'}))
    h.archive(e.con, h.Selection(all=True), sources=e.sources, telemetry=e.telemetry)
    assert body(e.con, CC)[0]['tools'][0]['child'] == CC + '/agent-pending'
    assert e.con.execute('SELECT count(*) FROM sessions WHERE kind=\'subagent\'').fetchone()[0] == 0


def test_verified_sees_first_transcript_after_an_earlier_census(archive_env):
    e = archive_env
    native = 'aaaaaaaa-bbbb-4ccc-8ddd-eeeeeeeeeeee'
    key = 'claude:cc-' + native
    e.sources.records.append({'execution_id': 'cc-' + native, 'native_uuid': native, 'program': '[ap:ABC123]',
                              'state': 'launch_failed', 'generation': 0, 'first_launched_at': MS / 1000})
    h.archive(e.con, h.Selection(program='ABC123'), sources=e.sources, telemetry=e.telemetry)
    h.export_archive(e.con)
    assert key not in e.sources.transcripts()
    assert h.verified(key, con=e.con, sources=e.sources) == (True, 'ok')
    jsonl(e.path.with_name(native + '.jsonl'), [record('user', 'first actual prompt')])
    assert h.verified(key, con=e.con, sources=e.sources) == (False, 'witness-changed')


def test_verified_non_numeric_version_is_unknown(archive_env):
    e = archive_env
    archive_and_export(e)
    e.con.execute("UPDATE sessions SET archive_version='unrecognized' WHERE key=?", (CC,))
    assert h.verified(CC, con=e.con, sources=e.sources) == (False, 'version-unknown')


def test_metadata_only_transcript_uses_file_mtime_and_exports_that_month(archive_env):
    e = archive_env
    jsonl(e.path, [{'type': 'mode', 'mode': 'fixture'}, {'type': 'cost-state', 'totalCostUSD': 0}])
    e.sources.records = []
    modified_ns = h.stamp_ms('2026-09-05T10:11:12.345Z') * 1_000_000 + 789123
    os.utime(e.path, ns=(modified_ns, modified_ns))
    expected = int(e.path.stat().st_mtime_ns // 1_000_000)
    result = h.archive(e.con, h.Selection(sessions={CC}), sources=e.sources, telemetry=e.telemetry)
    assert result['archived'] == 1 and result['failed'] == 0
    row = e.con.execute('SELECT * FROM sessions WHERE key=?', (CC,)).fetchone()
    published = h.export_archive(e.con)
    assert [p['period'] for p in published['exported']] == ['2026-09']
    assert row['created_at'] == row['last_at'] == expected != 0
    assert row['first_at'] is None and row['turns'] == 0 and body(e.con, CC) == []
    assert json.loads(row['source_json']) == {'native': True, 'cwd': None}
    folder = Path(h.oc_history_settings.load().export_dir)
    assert (folder / 'session-history-2026-09.jsonl.gz').exists()
    assert not (folder / 'session-history-1970-01.jsonl.gz').exists()
    assert h.verified(CC, con=e.con, sources=e.sources) == (True, 'ok')
    changes = e.con.total_changes
    assert h.archive(e.con, h.Selection(sessions={CC}), sources=e.sources, telemetry=e.telemetry)['unchanged'] == 1
    assert h.export_archive(e.con)['exported'] == [] and e.con.total_changes == changes


@pytest.mark.parametrize('clock', ['record', 'host'])
def test_record_or_host_clock_is_not_replaced_by_file_mtime(archive_env, clock):
    e = archive_env
    if clock == 'host':
        jsonl(e.path, [{'type': 'mode', 'mode': 'fixture'}])
    else:
        e.sources.records = []
    modified_ns = h.stamp_ms('2026-09-05T10:11:12.345Z') * 1_000_000
    os.utime(e.path, ns=(modified_ns, modified_ns))
    result = h.archive(e.con, h.Selection(sessions={CC}), sources=e.sources, telemetry=e.telemetry)
    assert result['archived'] == 1 and result['failed'] == 0
    row = e.con.execute('SELECT * FROM sessions WHERE key=?', (CC,)).fetchone()
    assert row['created_at'] == row['last_at'] == MS
    assert [p['period'] for p in h.export_archive(e.con)['exported']] == ['2026-10']


def test_file_mtime_month_move_republishes_departed_empty_period_after_commit_only(archive_env):
    e = archive_env
    jsonl(e.path, [{'type': 'mode', 'mode': 'fixture'}])
    e.sources.records = []
    first = h.stamp_ms('2026-09-05T10:11:12.345Z') * 1_000_000
    os.utime(e.path, ns=(first, first))
    h.archive(e.con, h.Selection(sessions={CC}), sources=e.sources, telemetry=e.telemetry)
    h.export_archive(e.con)
    folder = Path(h.oc_history_settings.load().export_dir)
    old_image = folder / 'session-history-2026-09.jsonl.gz'
    assert export_lines(old_image)[0]['sessions'] == 1
    second = h.stamp_ms('2026-10-02T00:00:00Z') * 1_000_000
    os.utime(e.path, ns=(second, second))
    changed = h.archive(e.con, h.Selection(sessions={CC}), sources=e.sources, telemetry=e.telemetry)
    assert changed['written'] == [CC]
    # A process can die here, after the month relocation commits but before export.
    assert export_lines(old_image)[0]['sessions'] == 1
    unchanged = h.archive(e.con, h.Selection(sessions={CC}), sources=e.sources, telemetry=e.telemetry)
    assert unchanged['archived'] == 0 and unchanged['unchanged'] == 1
    exported = h.export_archive(e.con)
    assert {p['period'] for p in exported['exported']} == {'2026-09', '2026-10'}
    assert export_lines(old_image)[0]['sessions'] == export_lines(old_image)[0]['units'] == 0
    assert len(export_lines(old_image)) == 1
    assert export_lines(folder / 'session-history-2026-10.jsonl.gz')[0]['sessions'] == 1
    assert h.verified(CC, con=e.con, sources=e.sources) == (True, 'ok')
    restored = h.rebuild(folder, e.tmp / 'moved-rebuilt.sqlite3')
    con = h.open_archive(restored['path'])
    try:
        assert data_rows(con) == data_rows(e.con)
        assert {'2026-09', '2026-10'} <= set(json.loads(h.meta_get(con, 'export_periods')))
        assert h.export_archive(con)['exported'] == []
    finally:
        con.close()


class FakeHost:
    """The trim seam only; listings/witnesses still use the existing FakeSources."""
    def __init__(self, sources, implemented=()):
        self.sources, self.implemented, self.calls = sources, list(implemented), []
        self.waits = []
        self.pending, self.refusals = False, {}

    def call(self, method, *, wait=None, **params):
        assert 'wait' not in params
        self.calls.append((method, params))
        self.waits.append((method, wait))
        if method == 'health':
            return {'implemented': self.implemented}
        if method == 'state':
            return copy.deepcopy(next(r for r in self.sources.records if r['execution_id'] == params['execution_id']))
        if method == 'forget':
            assert 'forget' in self.implemented
            accepted, skipped = [], []
            for eid in params['execution_ids']:
                if eid in self.refusals:
                    skipped.append({'id': eid, 'reason': self.refusals[eid]})
                    continue
                record = next(r for r in self.sources.records if r['execution_id'] == eid)
                record['archived'] = {'at': MS, 'key': 'claude:' + eid, 'by': 'forget'}
                record['forget_pending'] = self.pending
                accepted.append(eid)
            return {'job': 'fixture-job', 'accepted': accepted, 'skipped': skipped}
        raise AssertionError('unexpected host verb: ' + method)


@pytest.fixture
def trim_env(archive_env, monkeypatch):
    e = archive_env
    e.keeps = {'conversations': {}, 'targets': [], 'error': None}
    monkeypatch.setattr(t, '_freestanding_keeps', lambda: e.keeps)
    e.sources.records[0].update(owner='gone', native_transcript_path_expected=str(e.path))
    archive_and_export(e)
    h.oc_seal_ledger.append('ABC123', MS - 8 * 86400000, '[ap:SEALED]', 'oc_seal')
    e.wf = FakeWorkflowy({'ABC123': ('[ap:ABC123] PROGRAM: Fixture program', root_note('[ap:SEALED]')),
                         'SEALED': '```yaml\nprogram_seal:\n  state: sealed\n```'})
    e.host = FakeHost(e.sources)
    e.pins = SessionPins()   # the one engine mark store archive_env seeded and migrated
    e.plan = lambda **kw: t.plan(MS, con=e.con, sources=e.sources, host=e.host,
                                    workflowy_factory=lambda: e.wf, pins=e.pins, **kw)
    e.run = lambda **kw: t.run(e.con, sources=e.sources, host=e.host,
                                workflowy_factory=lambda: e.wf, pins=e.pins, print_report=False, **kw)
    return e


def trim_rows(plan):
    return {r['key']: r for g in plan['programs'] for r in g['sessions']} | {
        r['key']: r for r in plan['freestanding']}


def test_h1_star_standing_holds_the_program_and_plans_report_the_engine_store(trim_env):
    """A migrated empty star store plans everything; a star or Keep excludes its program; the plan
    names the engine store it read, and planning never changes one mark row."""
    from engine.store import default_path
    e = trim_env
    before = mark_snapshot()
    plan = e.plan()
    assert set(plan['eligible']) == {CC, OC}
    assert plan['stars'] == {'state': 'ok', 'path': str(default_path())}
    e.pins.set('program:ABC123')
    e.pins.mark('program:ABC123', 'keep')
    before = mark_snapshot()
    held, kept = e.plan(), e.plan()
    assert held['programs'][0]['exclusion']['blocked_by'] == 'program:ABC123'
    assert kept['programs'][0]['exclusion']['reason'] == 'program is kept'
    assert mark_snapshot() == before


def test_h1_star_standing_fails_closed_while_the_mark_store_is_unmigrated(trim_env, capsys):
    """W5-A: no migrated mark store means no trim plan at all -- the same fail-closed refusal the
    CLI maps to exit 75, never an empty star list that would trim everything."""
    from engine.mark import MarkMigrationPendingError
    e = trim_env
    unmigrate_mark_store()
    with pytest.raises(MarkMigrationPendingError):
        e.plan()
    with pytest.raises(MarkMigrationPendingError):
        e.run()
    assert not [line for line in capsys.readouterr().out.splitlines() if line.startswith('★ store ')]


def test_h2_prune_rechecks_star_store_that_broke_after_planning(trim_env, monkeypatch):
    """The per-key replan re-reads the star store: one that stops being readable after planning
    deletes nothing and says why."""
    e = trim_env
    calls = fake_oc_delete(e, monkeypatch)
    write_plan = t._write_plan

    def break_after_plan(plan, settings):
        assert set(plan['eligible']) == {CC, OC}
        result = write_plan(plan, settings)
        unmigrate_mark_store()
        return result

    monkeypatch.setattr(t, '_write_plan', break_after_plan)
    result = e.run()
    assert calls == [] and result['deleted'] == []
    assert any('mark migration pending' in item['reason'] for item in result['skipped'])
    assert all(row['pruned_at'] is None for row in e.con.execute('SELECT pruned_at FROM sessions'))


def rebuilt_library_first_sweep(e, monkeypatch, *, stars_present):
    """Images + carried mark files, no working archive: exercise the actual first sweep."""
    monkeypatch.setattr(h, 'now_ms', lambda: MS)
    other = 'ses_otherU4ABC123'
    e.sources.infos.append(oc_info(other, metadata={'program': '[ap:DEF456]', 'kind': 'worker'}))
    e.sources.messages[other] = []
    e.sources.records[0].update(owner='gone', native_transcript_path_expected=str(e.path))
    archive_and_export(e)
    settings = replace(h.oc_history_settings.load(), trim_enabled=True)
    if stars_present:
        pins = SessionPins()
        pins.set('program:ABC123')
    else:
        unmigrate_mark_store()
    h.oc_seal_ledger.append('ABC123', MS - 8 * 86400000, '[ap:SEALED]', 'oc_seal')
    ledger_path = Path(settings.mark_path('seals'))
    carried = ledger_path.read_bytes()
    e.con.close()
    for suffix in ('', '-wal', '-shm'):
        Path(settings.archive_path + suffix).unlink(missing_ok=True)
    assert h.seed_missing(settings) is not None
    rebuilt = h.open_archive(settings.archive_path)
    e.con = rebuilt
    try:
        assert h.meta_get(rebuilt, 'seals_backfilled_at') is None
        assert rebuilt.execute('SELECT count(*) FROM sessions').fetchone()[0] == 3
        e.wf = FakeWorkflowy({'ABC123': ('[ap:ABC123] PROGRAM: Starred', root_note('[ap:SEALED]')),
                             'DEF456': ('[ap:DEF456] PROGRAM: Unstarred', root_note('[ap:SEALED]')),
                             'SEALED': '```yaml\nprogram_seal:\n  state: sealed\n```'},
                            {'DEF456': (MS - 8 * 86400000) / 1000})
        e.host = FakeHost(e.sources)
        calls = fake_oc_delete(e, monkeypatch)
        result = h.sweep(rebuilt, settings, sources=e.sources, telemetry=e.telemetry,
                         workflowy_factory=lambda: e.wf, host=e.host)
        assert result['seals']['cores'] == result['seals']['sealed'] == 1
        assert not result['seals']['failures']
        assert ledger_path.read_bytes().startswith(carried)
        lines = [json.loads(line) for line in ledger_path.read_text().splitlines()]
        assert [line['core'] for line in lines] == ['ABC123', 'DEF456']
        assert h.meta_get(rebuilt, 'seals_backfilled_at') is not None
        return result, calls, 'opencode:' + other, settings
    finally:
        rebuilt.close()


def test_h4_rebuilt_archive_first_sweep_reads_carried_stars_and_ledger(archive_env, monkeypatch):
    from engine.store import default_path
    result, calls, other, settings = rebuilt_library_first_sweep(archive_env, monkeypatch, stars_present=True)
    plan = result['trim']['plan']
    assert plan['eligible'] == [] and calls == []
    assert plan['stars'] == {'state': 'ok', 'path': str(default_path().resolve())}
    assert all(item['rule'] == 'R2' for item in trim_rows(plan).values())
    assert plan['keep_rule_since'] == MS and all(group['eligible_at'] == MS + 7 * 86400000 for group in plan['programs'])


def test_h5_rebuilt_archive_without_a_migrated_star_store_refuses_the_trim(archive_env, monkeypatch):
    """A rebuilt archive whose mark store is not migrated: the first sweep still archives and
    exports, then refuses the trim outright, so no program is trimmed on an unreadable star store."""
    from engine.mark import MarkMigrationPendingError
    with pytest.raises(MarkMigrationPendingError):
        rebuilt_library_first_sweep(archive_env, monkeypatch, stars_present=False)
    con = h.open_archive(h.oc_history_settings.load().archive_path, readonly=True)
    try:
        assert con.execute('SELECT count(*) FROM sessions WHERE pruned_at IS NOT NULL').fetchone()[0] == 0
    finally:
        con.close()


@pytest.mark.parametrize('rule', ['R1', 'R2', 'R3', 'R4', 'R5', 'R6', 'R7'])
def test_trim_each_rule_is_the_first_exclusion(trim_env, rule):
    e = trim_env
    key = OC
    if rule == 'R1':
        e.sources.infos[0]['metadata'] = {}
    elif rule == 'R2':
        h.oc_seal_ledger.append('ABC123', MS, '[ap:SEALED]', 'oc_seal')
    elif rule == 'R3':
        e.sources.status[SID] = 'busy'
    elif rule == 'R4':
        e.pins.set('program:ABC123')
        e.pins.mark('program:ABC123', 'keep')
    elif rule == 'R5':
        e.sources.records[0]['role'] = 'Manager'
        e.keeps['conversations']['cc-' + UUID] = ('R5', 'Manager-Session-333 (primary, current) is current')
        key = CC
    elif rule == 'R6':
        e.wf.notes['ABC123'] = ('[ap:ABC123] PROGRAM: Fixture #oc-persist', root_note('[ap:SEALED]'))
    else:
        e.con.execute('DELETE FROM bodies WHERE key=?', (OC,))
    plan = e.plan()
    row = trim_rows(plan)[key]
    assert not row['eligible'] and row['rule'] == rule
    if rule in ('R1', 'R2'):
        assert not e.sources.info_reads and not e.sources.message_reads[1:]
    if rule == 'R2':
        assert not e.wf.calls and not e.host.calls


def test_trim_holds_an_opencode_conversation_whose_owner_is_unclear(trim_env):
    """M8 under safe archiving's condition (Q&A [ap:YX57DK]: unresolved ownership stays unclear, never landed or
    silently gone): an OpenCode conversation whose two parent links name different programs is one Meta's ladder
    cannot settle. The trim holds it as unclear; it is never judged as a conversation of no program."""
    e = trim_env
    other = oc_info('ses_otherU4ABC123', metadata={'program': '[ap:DEF456]', 'kind': 'worker'})
    torn = oc_info('ses_tornU4ABC1234', metadata={'kind': 'helper', 'parent_seat': SID, 'conductor_sid': other['id']})
    e.sources.infos += [other, torn]
    e.sources.messages.update({other['id']: [], torn['id']: []})
    row = trim_rows(e.plan())['opencode:' + torn['id']]
    assert not row['eligible'] and row['program_core'] is None
    assert (row['rule'], row['reason']) == ('R1', 'its program is unclear (parent ownership conflict)')
    assert h.programs_for_opencode({i['id']: i for i in e.sources.infos})[torn['id']][::2] == (
        None, 'parent ownership conflict')


def test_trim_plan_eligible_rows_bytes_checks_and_two_workflowy_reads(trim_env):
    e = trim_env
    run = e.tmp / 'state' / UUID / 'g000001'
    run.mkdir(parents=True)
    (run / 'stdout.bin').write_bytes(b'raw stream')
    e.sources.records[0]['run_dir'] = str(run)
    plan = e.plan()
    assert set(plan['eligible']) == {CC, OC}
    assert plan['summary']['checks'] == dict.fromkeys(('managers', 'unsealed_programs', 'held_units', 'unverified_sessions'), 0)
    assert plan['summary']['bytes'] == {'opencode': e.con.execute('SELECT raw_bytes FROM sessions WHERE key=?', (OC,)).fetchone()[0],
        'claude_transcripts': e.path.stat().st_size, 'claude_subagents': 0, 'claude_runs': 10,
        'antigravity_runs': 0, 'antigravity_native': 0}
    assert e.wf.calls == [('read_note', '[ap:ABC123]'), ('read_note', '[ap:SEALED]')]
    assert e.sources.metrics.host_calls[-1] == {'programs': ['ABC123']}
    assert plan['programs'][0]['name'] == 'Fixture program'
    assert plan['host']['forget'] is False


def test_trim_program_keep_keeps_whole_program(trim_env):
    e = trim_env
    e.pins.set('program:ABC123')
    e.pins.mark('program:ABC123', 'keep')
    plan = e.plan()
    assert plan['eligible'] == []
    expected = {'rule': 'R4', 'reason': 'program is kept', 'blocked_by': 'program:ABC123'}
    assert plan['programs'][0]['exclusion'] == expected
    assert all({key: row[key] for key in expected} == expected for row in trim_rows(plan).values())


@pytest.mark.parametrize('member', ['claude-main', 'claude-subagent', 'opencode-session', 'opencode-child'])
def test_trim_session_star_does_not_hold_program_or_change_marks(trim_env, monkeypatch, member):
    e = trim_env
    child, grandchild = add_oc_family(e)
    agent = e.path.with_suffix('') / 'subagents/agent-child.jsonl'
    jsonl(agent, [record('user', 'starred child remains in History')])
    e.sources._transcripts = None
    archive_and_export(e)
    keys = {CC, CC + '/agent-child', OC, 'opencode:' + child, 'opencode:' + grandchild}
    key = {'claude-main': CC, 'claude-subagent': CC + '/agent-child',
           'opencode-session': OC, 'opencode-child': 'opencode:' + child}[member]
    pin = 'session:' + key
    e.pins.restore({pin: {'pinned_at': 123.5, 'note': 'find this again'}})
    before = mark_snapshot()
    bodies = {key: body(e.con, key) for key in keys}
    plan = e.plan()
    assert set(plan['eligible']) == keys and plan['programs'][0]['exclusion'] is None
    assert mark_snapshot() == before
    e.host.implemented = ['forget']
    calls = fake_oc_delete(e, monkeypatch)
    result = e.run()
    assert calls == [grandchild, child, SID] and set(result['deleted']) == keys
    assert not result['skipped'] and not result['failures'] and not result['pending']
    assert {item['key'] for item in result['originals']} == keys - {CC + '/agent-child'}
    for item in result['originals']:
        with h.tarfile.open(item['path'], 'r:gz') as original:
            manifest = json.load(original.extractfile('manifest.json'))
            assert manifest['key'] == item['key']
            for file in manifest['files']:
                assert hashlib.sha256(original.extractfile(file['name']).read()).hexdigest() == file['sha256']
            if item['key'] == CC:
                assert CC + '/agent-child' in manifest['witnesses']
    assert all(row['pruned_at'] is not None for row in e.con.execute('SELECT pruned_at FROM sessions'))
    assert {key: body(e.con, key) for key in keys} == bodies
    assert mark_snapshot() == before
    # The mark store keeps the pin's timestamp; unknown extra entry fields from the JSON store are
    # not part of the W5-A row shape (the truncated trim leaves the star itself untouched).
    assert e.pins.get(pin) == {'pinned_at': 123.5}


def test_trim_star_store_standing_holds_every_program_without_session_stars(trim_env):
    """The plan's own R4 report still holds every program when a caller supplies a standing
    document that says the star store cannot be read. The engine store cannot reach that state --
    unmigrated, it fails closed instead (test_h1) -- so the report path is proven with the
    read-only standing document history_trim's caller may still inject."""
    e = trim_env
    other = 'ses_other123456'
    e.sources.infos.append(oc_info(other, metadata={'program': '[ap:DEF456]', 'kind': 'worker'}))
    e.sources.messages[other] = []
    archive_and_export(e)
    h.oc_seal_ledger.append('DEF456', MS - 8 * 86400000, '[ap:SEALED]', 'oc_seal')
    e.wf.notes['DEF456'] = ('[ap:DEF456] PROGRAM: Other program', root_note('[ap:SEALED]'))
    assert e.pins.all() == {}
    assert set(e.plan()['eligible']) == {CC, OC, 'opencode:' + other}
    broken = SimpleNamespace(standing=lambda: {'state': 'unreadable', 'path': '/fixture/session-pins.json',
                                               'pins': {}, 'detail': 'read denied'})
    plan = t.plan(MS, con=e.con, sources=e.sources, host=e.host,
                  workflowy_factory=lambda: e.wf, pins=broken)
    assert plan['eligible'] == [] and len(plan['programs']) == 2
    assert plan['stars'] == {'state': 'unreadable', 'path': '/fixture/session-pins.json'}
    expected = {'rule': 'R4', 'reason': '★ store unreadable: /fixture/session-pins.json (read denied)',
                'blocked_by': 'star-store'}
    assert all(group['exclusion'] == expected for group in plan['programs'])
    assert all({key: row[key] for key in expected} == expected for row in trim_rows(plan).values())


def test_trim_report_names_keep_or_a_program_star_as_a_hold(trim_env, capsys):
    e = trim_env
    e.pins.set('session:' + CC)
    h.print_trim_plan(e.plan())
    output = capsys.readouterr().out
    assert 'no Keep, program ★ or #oc-persist' in output
    assert 'session stars do not hold a sealed program' in output
    assert 'waited on or session-starred (a program ★ does not hold it)' in output   # a program not sealed
    assert 'nothing live, waiting or starred' not in output


@pytest.mark.parametrize('clear', [False, True])
def test_trim_retained_program_star_does_not_hold_program(trim_env, clear):
    e = trim_env
    e.pins.set('program:ABC123')
    e.pins.mark('program:ABC123', 'keep')
    if clear:
        e.pins.remove_many(['program:ABC123'])
    else:
        e.pins.set('program:ABC123', False)
    assert e.pins.retained()['program:ABC123']['mark'] == 'keep'
    plan = e.plan()
    assert set(plan['eligible']) == {CC, OC}
    assert plan['summary']['checks']['held_units'] == 0


@pytest.mark.parametrize('state', ['live', 'pending', 'not-ended', 'unknown-owner'])
def test_trim_one_live_or_not_ended_member_keeps_program_whole(trim_env, state):
    e = trim_env
    if state == 'live':
        e.sources.status[SID] = 'busy'
    elif state == 'pending':
        e.sources.records[0]['pending_recovery'] = {'pending': True}
    elif state == 'unknown-owner':
        e.sources.records[0].update(owner='unknown', state='ownership_unknown')
    else:
        e.sources.records[0].update(owner='host', state='ready')
    plan = e.plan()
    assert not plan['eligible'] and {r['rule'] for r in trim_rows(plan).values()} == {'R3'}
    if state == 'not-ended':
        assert 'not ended on the host' in trim_rows(plan)[CC]['reason']


@pytest.mark.parametrize('role', ['Manager', 'manager'])
@pytest.mark.parametrize('current', [True, False])
def test_trim_manager_spellings_in_program_stay_only_while_current(trim_env, role, current):
    e = trim_env
    key = CC if role == 'Manager' else OC
    e.con.execute("UPDATE sessions SET role='manager' WHERE key=?", (key,))
    if role == 'Manager':
        e.sources.records[0]['role'] = role
    if current:
        e.keeps['conversations'][key.split(':', 1)[1]] = ('R5', 'Manager-Session-333 (primary, current) is current')
    plan = e.plan()
    if current:
        assert key not in plan['eligible'] and trim_rows(plan)[key]['rule'] == 'R5'
        assert plan['summary']['checks']['managers'] == 0
    else:
        assert key in plan['eligible'] and plan['summary']['checks']['managers'] == 1
    e.keeps['error'] = 'fixture: directory unreadable'
    row = trim_rows(e.plan())[key]
    assert not row['eligible'] and row['rule'] == 'R5' and 'unreadable' in row['reason']


def test_trim_reopened_old_seal_and_missing_ledger_do_no_host_or_verify_work(trim_env):
    e = trim_env
    e.wf.notes['SEALED'] = '```yaml\nprogram_seal:\n  state: reopened\n```'
    plan = e.plan()
    assert not plan['eligible'] and trim_rows(plan)[CC]['rule'] == 'R2'
    assert not e.host.calls and not e.sources.info_reads
    e.wf.calls.clear()
    assert not e.plan(ledger={})['eligible']
    assert not e.wf.calls and not e.host.calls


def test_trim_ledger_null_seal_uses_root_registry_not_seal_creation_clock(trim_env):
    e = trim_env
    h.oc_seal_ledger.append('ABC123', MS - 8 * 86400000, None, 'backfill')
    assert set(e.plan()['eligible']) == {CC, OC}
    assert e.wf.calls == [('read_note', '[ap:ABC123]'), ('read_note', '[ap:SEALED]')]


@pytest.mark.parametrize('fault', ['unarchived', 'unverified', 'program-star', 'manager'])
def test_trim_opencode_descendant_keeps_parent_and_grandparent(trim_env, fault):
    e = trim_env
    child = 'ses_child123456'
    grandchild = 'ses_grand123456'
    e.sources.infos += [oc_info(child, parentID=SID, metadata={}), oc_info(grandchild, parentID=child, metadata={})]
    e.sources.messages.update({child: [], grandchild: []})
    archive_and_export(e)
    key = 'opencode:' + grandchild
    if fault == 'unarchived':
        e.con.execute('DELETE FROM bodies WHERE key=?', (key,))
        e.con.execute('DELETE FROM sessions WHERE key=?', (key,))
    elif fault == 'unverified':
        e.sources.messages[grandchild].append({'type': 'user', 'text': 'not archived'})
    elif fault == 'program-star':
        e.pins.set('program:ABC123')
        e.pins.mark('program:ABC123', 'keep')
    else:
        e.con.execute("UPDATE sessions SET role='manager' WHERE key=?", (key,))
        e.keeps['conversations'][grandchild] = ('R5', 'Manager-Session-333 (primary, current) is current')
    plan = e.plan()
    rows = trim_rows(plan)
    assert not set((OC, 'opencode:' + child, key)) & set(plan['eligible'])
    if fault != 'program-star':
        assert rows[OC]['rule'] == rows['opencode:' + child]['rule'] == 'R7'
        assert rows[OC]['blocked_by'] == rows['opencode:' + child]['blocked_by'] == key
    else:
        assert rows[OC]['rule'] == 'R4' and plan['eligible'] == []
        assert rows[OC]['blocked_by'] == 'program:ABC123' and rows[OC]['reason'] == 'program is kept'


def test_trim_unarchived_incomplete_subagent_keeps_claude_main(trim_env):
    e = trim_env
    child = e.path.with_suffix('') / 'subagents/agent-new.jsonl'
    jsonl(child, [record('user', 'child')], suffix=b'{"type":"assistant"')
    plan = e.plan()
    rows, key = trim_rows(plan), CC + '/agent-new'
    assert rows[key]['reason'] == 'not-archived'
    assert rows[CC]['rule'] == 'R7' and rows[CC]['blocked_by'] == key and CC not in plan['eligible']


@pytest.mark.parametrize('source', ['host', 'opencode', 'workflowy'])
def test_trim_source_failure_reports_exclusions_and_still_returns_plan(trim_env, monkeypatch, source):
    e = trim_env
    if source == 'host':
        e.sources.host_error = 'offline'
    elif source == 'opencode':
        monkeypatch.setattr(e.sources, 'opencode_sessions', lambda: (_ for _ in ()).throw(OSError('offline')))
    else:
        e.wf.notes['SEALED'] = OSError('offline')
    plan = e.plan()
    assert plan['eligible'] == []
    assert {r['rule'] for r in trim_rows(plan).values()} == ({'R2'} if source == 'workflowy' else {'R3'})


def test_trim_older_than_override_and_first_rule_order(trim_env):
    e = trim_env
    e.sources.records[0]['pending_recovery'] = {'pending': True}
    e.pins.set('program:ABC123')
    e.wf.notes['ABC123'] = ('Fixture #oc-persist', root_note('[ap:SEALED]'))
    plan = e.plan(older_than_days=9)
    assert {r['rule'] for r in trim_rows(plan).values()} == {'R2'} and not e.wf.calls
    assert {r['rule'] for r in trim_rows(e.plan(older_than_days=1)).values()} == {'R3'}


def test_prune_dry_run_prints_for_dan_and_only_writes_plan_json(trim_env, monkeypatch, capsys):
    e = trim_env
    monkeypatch.setattr(h, 'now_ms', lambda: MS)
    settings = h.oc_history_settings.load()
    before, changes = data_rows(e.con), e.con.total_changes
    from engine.store import default_path
    store_folder = default_path().resolve().parent   # the engine mark store is not a History file
    files = {str(p): (p.stat().st_mtime_ns, p.read_bytes()) for p in e.tmp.rglob('*')
             if p.is_file() and p.resolve().parent != store_folder}
    marks = mark_snapshot()
    result = t.run(e.con, sources=e.sources, host=e.host, workflowy_factory=lambda: e.wf, pins=e.pins, dry_run=True)
    output = capsys.readouterr().out
    assert 'nothing deleted' in output and 'Fixture program' in output and 'Automatic trimming is OFF' in output
    assert '0 Managers · 0 unsealed programs · 0 held units (Keep, program ★ or session ★, informational) · 0 unverified sessions' in output
    assert "not measured by the archiver (OpenCode's database is not read; §5 D9)" in output
    assert 'archive raw_bytes' in output and 'run-folder bytes' in output
    assert json.loads(Path(result['plan_path']).read_text()) == result['plan']
    assert Path(result['plan_path']).parent == Path(settings.archive_path).parent
    assert data_rows(e.con) == before and e.con.total_changes == changes
    assert all((Path(p).stat().st_mtime_ns, Path(p).read_bytes()) == old for p, old in files.items())
    assert {str(p) for p in e.tmp.rglob('*')
            if p.is_file() and p.resolve().parent != store_folder} - set(files) == {result['plan_path']}
    assert mark_snapshot() == marks
    assert all(verb in ('health', 'state') for verb, _ in e.host.calls)


def test_prune_cli_dry_run_uses_the_one_plan(trim_env, monkeypatch, capsys):
    e = trim_env
    actual = t.run
    monkeypatch.setattr(t, 'run', lambda **kw: actual(sources=e.sources, host=e.host, workflowy_factory=lambda: e.wf, **kw))
    monkeypatch.setattr(h, 'now_ms', lambda: MS)
    assert h.main(['prune', '--dry-run']) == 0
    assert 'nothing deleted' in capsys.readouterr().out


def add_oc_family(e):
    child, grandchild = 'ses_child123456', 'ses_grand123456'
    e.sources.infos += [oc_info(child, parentID=SID, metadata={}), oc_info(grandchild, parentID=child, metadata={})]
    e.sources.messages.update({child: [], grandchild: []})
    archive_and_export(e)
    return child, grandchild


def fake_oc_delete(e, monkeypatch, after=None):
    import oc_sessions
    calls = []

    def delete(sids):
        assert len(sids) == 1
        sid = sids[0]
        calls.append(sid)
        assert e.con.execute('SELECT pruned_at FROM sessions WHERE id=?', (sid,)).fetchone()[0] is None
        live = {'opencode:' + s['id']: {'key': 'opencode:' + s['id'],
                'parent_key': 'opencode:' + s['parentID'] if s.get('parentID') else None} for s in e.sources.infos}
        removed = set(t._trim_descendants(live, 'opencode:' + sid))
        e.sources.infos = [s for s in e.sources.infos if 'opencode:' + s['id'] not in removed]
        if after:
            after(sid)
        return 1, 0

    monkeypatch.setattr(oc_sessions, '_delete', delete)
    return calls


def test_prune_children_first_marks_only_after_delete_and_republishes_month(trim_env, monkeypatch):
    e = trim_env
    child, grandchild = add_oc_family(e)
    before_body = body(e.con, OC)
    path = h.export_path(h.oc_history_settings.load(), MS)
    before = export_lines(path)[0]['through']
    calls = fake_oc_delete(e, monkeypatch)
    result = e.run()
    assert calls == [grandchild, child, SID]
    assert set(result['deleted']) == {'opencode:' + sid for sid in calls}
    assert not result['failures'] and len(result['exports']['exported']) == 1
    assert e.con.execute('SELECT pruned_at FROM sessions WHERE key=?', (CC,)).fetchone()[0] is None
    assert export_lines(path)[0]['through'] > before
    assert all(r['pruned_at'] is not None for r in export_lines(path)
               if r['type'] == 'session' and r.get('key', '').startswith('opencode:'))
    assert body(e.con, OC) == before_body


@pytest.mark.parametrize('change', ['witness', 'new-child', 'program-star', 'manager', 'export'])
def test_prune_last_moment_rechecks_current_removal_closure(trim_env, monkeypatch, change):
    e = trim_env
    actual = t.plan
    changed = False

    def plan(*args, **kw):
        nonlocal changed
        if kw.get('recheck_key') == OC and not changed:
            changed = True
            if change == 'witness':
                e.sources.messages[SID].append({'type': 'user', 'text': 'arrived since plan'})
            elif change == 'new-child':
                e.sources.infos.append(oc_info('ses_new12345678', parentID=SID, metadata={}))
                e.sources.messages['ses_new12345678'] = []
            elif change == 'program-star':
                e.pins.set('program:ABC123')
                e.pins.mark('program:ABC123', 'keep')
            elif change == 'export':
                path = h.export_path(h.oc_history_settings.load(), MS)
                lines = export_lines(path)
                next(r for r in lines if r.get('key') == OC)['witness'] = '{}'
                temp = path.with_suffix('.replaced')
                write_export(temp, lines)
                os.replace(temp, path)
            else:
                e.con.execute("UPDATE sessions SET role='manager' WHERE key=?", (OC,))
                e.keeps['conversations'][SID] = ('R5', 'Manager-Session-333 (primary, current) is current')
        return actual(*args, **kw)

    monkeypatch.setattr(t, 'plan', plan)
    calls = fake_oc_delete(e, monkeypatch)
    result = e.run()
    assert changed and calls == [] and result['deleted'] == [] and not result['failures']
    assert result['skipped'][0]['key'] == OC
    if change == 'program-star':
        assert result['skipped'][0]['reason'] == 'program is kept'
        assert result['skipped'][0]['blocked_by'] == 'program:ABC123'
    assert e.con.execute('SELECT pruned_at FROM sessions WHERE key=?', (OC,)).fetchone()[0] is None
    assert len(e.wf.calls) == 2  # no extra Workflowy pass in last-moment checks


def test_prune_last_moment_session_star_does_not_hold_or_change_mark(trim_env, monkeypatch):
    e = trim_env
    actual = t.plan
    marked = []

    def plan(*args, **kw):
        if kw.get('recheck_key') == OC and not marked:
            e.pins.set('session:' + OC)
            marked.append(mark_snapshot())
        return actual(*args, **kw)

    monkeypatch.setattr(t, 'plan', plan)
    calls = fake_oc_delete(e, monkeypatch)
    result = e.run()
    assert calls == [SID] and result['deleted'] == [OC] and not result['skipped'] and not result['failures']
    assert marked == [mark_snapshot()] and e.pins.get('session:' + OC) is not None
    assert e.con.execute('SELECT pruned_at FROM sessions WHERE key=?', (OC,)).fetchone()[0] is not None
    assert len(e.wf.calls) == 2


def test_prune_failed_descendant_keeps_both_ancestors_with_its_key(trim_env, monkeypatch):
    e = trim_env
    child, grandchild = add_oc_family(e)
    actual = t.plan

    def plan(*args, **kw):
        if kw.get('recheck_key') == 'opencode:' + grandchild:
            e.sources.messages[grandchild].append({'type': 'user', 'text': 'changed'})
        return actual(*args, **kw)

    monkeypatch.setattr(t, 'plan', plan)
    calls = fake_oc_delete(e, monkeypatch)
    result = e.run()
    assert calls == [] and result['deleted'] == [] and not result['failures']
    assert {r['key'] for r in result['skipped']} == {OC, 'opencode:' + child, 'opencode:' + grandchild}
    assert {r['blocked_by'] for r in result['skipped']} == {'opencode:' + grandchild}


@pytest.mark.parametrize('change', ['star', 'busy'])
def test_prune_honours_mid_run_star_or_live_work(trim_env, monkeypatch, change):
    e = trim_env
    child, grandchild = add_oc_family(e)

    def after(sid):
        if change == 'star':
            e.pins.set('program:ABC123')
            e.pins.mark('program:ABC123', 'keep')
        else:
            e.sources.records[0]['pending_recovery'] = {'new': True}

    calls = fake_oc_delete(e, monkeypatch, after)
    result = e.run()
    assert calls == [grandchild] and result['deleted'] == ['opencode:' + grandchild]
    assert {r['key'] for r in result['skipped']} == {OC, 'opencode:' + child}
    assert not result['failures']


def test_prune_mid_run_session_star_does_not_hold_remaining_actions(trim_env, monkeypatch):
    e = trim_env
    child, grandchild = add_oc_family(e)
    marked = []

    def after(sid):
        if sid == grandchild:
            e.pins.set('session:' + OC)
            marked.append(mark_snapshot())

    calls = fake_oc_delete(e, monkeypatch, after)
    result = e.run()
    assert calls == [grandchild, child, SID]
    assert set(result['deleted']) == {'opencode:' + sid for sid in calls}
    assert not result['skipped'] and not result['failures']
    assert marked == [mark_snapshot()] and e.pins.get('session:' + OC) is not None


def test_prune_forget_absent_reports_waiting_without_other_host_verbs(trim_env, monkeypatch):
    e = trim_env
    calls = fake_oc_delete(e, monkeypatch)
    result = e.run()
    assert calls == [SID] and result['deleted'] == [OC]
    assert result['waiting'] == [{'key': CC, 'reason': "waiting for the host's `forget` verb"}]
    assert not result['failures'] and all(method in ('health', 'list', 'state') for method, _ in e.host.calls)


def test_prune_forget_calls_exact_eligible_ids_and_observes_completed_tombstone(trim_env, monkeypatch):
    e = trim_env
    e.host.implemented = ['forget']
    agent = e.path.with_suffix('') / 'subagents/agent-child.jsonl'
    jsonl(agent, [record('user', 'archived child')])
    e.sources._transcripts = None
    archive_and_export(e)
    calls = fake_oc_delete(e, monkeypatch)
    result = e.run()
    assert calls == [SID]
    assert [params for method, params in e.host.calls if method == 'forget'] == [{'execution_ids': ['cc-' + UUID]}]
    assert any(method == 'state' and params == {'execution_id': 'cc-' + UUID} for method, params in e.host.calls)
    assert set(result['deleted']) == {CC, CC + '/agent-child', OC} and not result['pending'] and not result['failures']
    assert ('forget', True) in e.host.waits
    assert all(wait is False for method, wait in e.host.waits if method in ('state', 'health'))
    assert all(r[0] is not None for r in e.con.execute('SELECT pruned_at FROM sessions'))


def test_history_source_observer_never_inherits_a_required_wait(tmp_path):
    class RequiredHost:
        wait = True

        def call(self, method, *, wait=None, **params):
            if method == 'inventory':   # the question first; an older host refuses it ([ap:BQKQDF] 55-56)
                from claude_headless.client import HostError
                from claude_headless.errors import UNKNOWN_METHOD
                assert wait is False and params == {'by': 'program', 'value': 'ABC123', 'fields': 'summary'}
                raise HostError('ValueError: unknown method', code=UNKNOWN_METHOD)
            assert method == 'list' and wait is False
            assert params == {'summary': True, 'programs': ['ABC123'], 'paged': True, 'cursor': None}
            return []

    sources = h.Sources(projects=tmp_path)
    sources._host = RequiredHost()
    assert sources.host_list(programs=['ABC123']) == []


@pytest.mark.parametrize('reason', ['not-ended', 'unknown', 'already-archived'])
def test_prune_forget_skipped_is_a_skip_not_a_failure(trim_env, monkeypatch, reason):
    e = trim_env
    e.host.implemented = ['forget']
    e.host.refusals['cc-' + UUID] = reason
    fake_oc_delete(e, monkeypatch)
    result = e.run()
    assert result['deleted'] == [OC] and not result['failures']
    assert result['skipped'] == [{'key': CC, 'reason': reason, 'blocked_by': CC}]
    assert e.con.execute('SELECT pruned_at FROM sessions WHERE key=?', (CC,)).fetchone()[0] is None


def test_prune_pruned_at_waits_for_completion_and_next_run_reconciles(trim_env, monkeypatch):
    e = trim_env
    e.host.implemented, e.host.pending = ['forget'], True
    fake_oc_delete(e, monkeypatch)
    first = e.run()
    assert first['pending'] == [{'key': CC, 'job': 'fixture-job', 'reason': 'forget accepted; completion not yet observed'}]
    assert e.con.execute('SELECT pruned_at FROM sessions WHERE key=?', (CC,)).fetchone()[0] is None
    e.sources.records[0]['forget_pending'] = False
    e.host.calls.clear()
    second = e.run()
    assert second['deleted'] == [CC] and not second['pending'] and not second['failures']
    assert not any(method == 'forget' for method, _ in e.host.calls)
    assert any(method == 'state' for method, _ in e.host.calls)
    exported = next(r for r in export_lines(h.export_path(h.oc_history_settings.load(), MS)) if r.get('key') == CC)
    assert exported['pruned_at'] == e.con.execute('SELECT pruned_at FROM sessions WHERE key=?', (CC,)).fetchone()[0]


def test_prune_opencode_404_uses_existing_deleter_and_marks_done(trim_env, monkeypatch):
    import oc_sessions
    e, requests = trim_env, []

    def request(method, path):
        requests.append((method, path))
        return 404, None

    monkeypatch.setattr(oc_sessions, 'oc_request', request)
    result = e.run()
    assert requests == [('DELETE', '/api/session/' + SID)]
    assert result['deleted'] == [OC] and not result['failures']


def test_sweep_trim_disabled_adds_no_plan_or_host_work(trim_env, monkeypatch):
    e = trim_env
    h.meta_set(e.con, 'seals_backfilled_at', MS)
    e.sources.metrics.host_calls.clear()
    monkeypatch.setattr(t, 'run', lambda *a, **kw: (_ for _ in ()).throw(AssertionError('trim called while disabled')))
    result = h.sweep(e.con, sources=e.sources, telemetry=e.telemetry, workflowy_factory=lambda: e.wf, host=e.host)
    assert 'trim' not in result and not e.host.calls and not e.wf.calls
    assert e.sources.metrics.host_calls == [{'execution_ids': ['cc-' + UUID]}]


def test_sweep_trim_enabled_archives_and_exports_before_same_executor(trim_env, monkeypatch):
    e = trim_env
    h.meta_set(e.con, 'seals_backfilled_at', MS)
    h.meta_set(e.con, 'keep_rule_since', MS - 8 * 86400000)
    h.meta_set(e.con, 'keep_rule_card_at', MS - 8 * 86400000)
    fake_oc_delete(e, monkeypatch)
    settings = replace(h.oc_history_settings.load(), trim_enabled=True)
    result = h.sweep(e.con, settings, sources=e.sources, telemetry=e.telemetry,
                     workflowy_factory=lambda: e.wf, host=e.host, pins=e.pins)
    assert result['trim']['deleted'] == [OC] and not result['trim']['failures']
    assert result['trim']['plan']['trim_enabled'] is True
    assert e.con.execute('SELECT pruned_at FROM sessions WHERE key=?', (CC,)).fetchone()[0] is None


def test_prune_cli_explicit_run_has_no_confirmation_or_force_argument(monkeypatch):
    calls = []
    monkeypatch.setattr(t, 'run', lambda **kw: calls.append(kw) or {'failures': []})
    assert h.main(['prune']) == 0
    assert calls[0]['dry_run'] is False and h.oc_history_settings.load().trim_enabled is False


@pytest.mark.parametrize('dry_run', [True, False])
def test_sessions_prune_uses_same_fixtures_plan_and_executor(trim_env, monkeypatch, dry_run):
    import oc_sessions
    e = trim_env
    calls = fake_oc_delete(e, monkeypatch)
    expected = e.plan()
    actual, seen = t.run, []

    def execute(**kwargs):
        result = actual(**kwargs)
        seen.append(result)
        return result

    monkeypatch.setattr(t, 'run', execute)
    count, failed = oc_sessions.run_prune(None, dry_run, con=e.con, sources=e.sources, host=e.host,
        workflowy_factory=lambda: e.wf, pins=e.pins, print_report=False)
    assert set(seen[0]['plan']['eligible']) == set(expected['eligible']) == {CC, OC}
    assert failed == 0 and count == (0 if dry_run else 1) and calls == ([] if dry_run else [SID])


def test_sessions_prune_trims_an_idle_unattributed_session_and_keeps_a_recent_one(trim_env, monkeypatch):
    import oc_sessions
    e = trim_env
    monkeypatch.setattr(h, 'now_ms', lambda: MS)
    plain, recent = 'ses_plain123456', 'ses_recent12345'
    e.sources.infos.append(oc_info(plain, metadata={}, time={'created': 1, 'updated': 1}))
    e.sources.infos.append(oc_info(recent, metadata={}, time={'created': 1, 'updated': MS - 86400000}))
    e.sources.messages[plain] = e.sources.messages[recent] = []
    archive_and_export(e)
    calls = fake_oc_delete(e, monkeypatch)
    assert oc_sessions.run_prune(1, False, con=e.con, sources=e.sources, host=e.host,
        workflowy_factory=lambda: e.wf, pins=e.pins, print_report=False) == (2, 0)
    assert sorted(calls) == sorted([SID, plain]) and any(info['id'] == recent for info in e.sources.infos)
    assert e.con.execute('SELECT pruned_at FROM sessions WHERE id=?', (plain,)).fetchone()[0] is not None
    assert e.con.execute('SELECT pruned_at FROM sessions WHERE id=?', (recent,)).fetchone()[0] is None


def loose_claude(e, sid, days_idle=10, **extra):
    """A Claude conversation of no program, ended days_idle days before MS, with its transcript."""
    path = e.tmp / 'projects' / 'project' / (sid + '.jsonl')
    jsonl(path, [record('user', 'prompt ' + sid[:4]), assistant('answer-' + sid[:4], [{'type': 'text', 'text': 'answer'}])])
    at = MS / 1000 - days_idle * 86400
    e.sources.records.append({'execution_id': 'cc-' + sid, 'native_uuid': sid, 'labels': {'title': 'loose ' + sid[:4]},
                              'role': 'worker', 'first_launched_at': at, 'last_activity_at': at, 'generation': 1,
                              'state': 'exited', 'owner': 'gone', 'native_transcript_path_expected': str(path), **extra})
    return 'claude:cc-' + sid


def test_freestanding_rule_trims_ended_idle_conversations_and_keeps_every_named_case(trim_env, monkeypatch):
    """Dan, 11-27: forks, Manager-direct workers, old standing agents and old Managers go after 7 idle days."""
    e = trim_env
    monkeypatch.setattr(h, 'now_ms', lambda: MS)
    old, ids = MS - 10 * 86400000, {}
    for name in ('idle', 'recent', 'busy', 'warm', 'standing', 'manager', 'starred', 'waited', 'parent', 'child'):
        sid = 'ses_loose' + name
        info = oc_info(sid, metadata={}, time={'created': 1, 'updated': MS - 86400000 if name == 'recent' else old})
        if name == 'warm':
            info['metadata'] = {'kind': 'warm'}
        if name == 'waited':
            info['metadata'] = {'socket': '[ap:waited]'}
        if name == 'child':
            info['parentID'] = 'ses_looseparent'
        e.sources.infos.append(info)
        e.sources.messages[sid] = []
        ids[name] = 'opencode:' + sid
    e.sources.status['ses_loosebusy'] = 'busy'
    e.sources.status['ses_loosechild'] = 'busy'  # a busy child keeps its whole tree
    e.keeps['conversations'].update({'ses_loosestanding': ('R1', 'the current inbox agent'),
                                     'ses_loosemanager': ('R5', 'Manager-Session-333 (primary, current) is current')})
    e.keeps['targets'].append('[ap:WAITED]')
    idle_claude = loose_claude(e, '22222222-3333-4444-8555-666666666666')
    old_manager = loose_claude(e, '44444444-3333-4444-8555-666666666666', role='Manager')
    live_claude = loose_claude(e, '55555555-3333-4444-8555-666666666666', owner='host', state='ready')
    recent_claude = loose_claude(e, '66666666-3333-4444-8555-666666666666', days_idle=2)
    e.sources._transcripts = None  # the new transcripts, past the fixture's cached census
    archive_and_export(e)
    e.pins.set('session:' + ids['starred'])
    rows = trim_rows(e.plan())
    expected = {ids['idle']: None, ids['recent']: 'R1', ids['busy']: 'R3', ids['warm']: 'R1', ids['standing']: 'R1',
                ids['manager']: 'R5', ids['starred']: 'R4', ids['waited']: 'R3', ids['parent']: 'R7', ids['child']: 'R3',
                idle_claude: None, old_manager: None, live_claude: 'R3', recent_claude: 'R1'}
    for key, rule in expected.items():
        row = rows[key]
        assert (row['eligible'], row['rule']) == ((True, None) if rule is None else (False, rule)), (key, row['reason'])
    assert rows[ids['warm']]['reason'] == 'a parked seat base'
    e.host.implemented = ['forget']
    calls = fake_oc_delete(e, monkeypatch)
    result = e.run()
    assert sorted(calls) == sorted([SID, 'ses_looseidle'])
    forgotten = sorted(eid for method, params in e.host.calls if method == 'forget' for eid in params['execution_ids'])
    assert forgotten == sorted(['cc-' + UUID, idle_claude.removeprefix('claude:'), old_manager.removeprefix('claude:')])
    assert {o['key'] for o in result['originals']} >= {ids['idle'], idle_claude, old_manager}
    pruned = {k for (k,) in e.con.execute('SELECT key FROM sessions WHERE pruned_at IS NOT NULL')}
    assert pruned >= {ids['idle'], idle_claude, old_manager} and not pruned & {ids['recent'], live_claude, ids['starred']}
    e.keeps['error'] = 'fixture: Workflowy unreachable'
    held = [r for r in e.plan()['freestanding'] if r['evidence'] == 'live' and not r.get('already_archived')]
    assert held and all(not r['eligible'] and r['rule'] in ('R1', 'R3', 'R5') for r in held)
    assert all('unreadable' in r['reason'] for r in held if r['rule'] != 'R3')


def test_freestanding_keeps_reads_managers_standing_agents_seat_bases_and_waits(monkeypatch):
    import oc_doorbells, oc_managers, oc_seat
    async def state(session=None):
        return {'current': 333, 'sessions': [{'id': 333, 'kind': 'primary', 'state': 'current',
                                              'conversation': {'id': 'cc-primary'}, 'others': [{'id': 'cc-twin'}]},
                                             {'id': '333-a', 'kind': 'sub-session', 'state': 'open',
                                              'conversation': {'id': 'ses_sub'}, 'others': []}],
                'watch': {'conversation': {'id': 'ses_inbox'}}, 'programs_ask': {'conversation': {'id': 'ses_inbox'}},
                'inbox_agent': {'status': 'covering', 'session': 'ses_inbox'},
                'allocator': {'status': 'stopped', 'session': 'cc-allocator'}}
    monkeypatch.setattr(oc_managers, 'manager_state', state)
    monkeypatch.setattr(oc_seat, 'read_map', lambda: {'sb-fixture': 'ses_base'})
    monkeypatch.setattr(oc_doorbells, 'registered_waiters',
                        lambda: [{'target': '[ap:sock]', 'conversation': 'cc-waiter'}])
    found = REAL_FREESTANDING_KEEPS()
    assert found['error'] is None and found['targets'] == ['[ap:SOCK]']
    assert {k: v[0] for k, v in found['conversations'].items()} == {
        'cc-primary': 'R5', 'cc-twin': 'R5', 'ses_sub': 'R5', 'ses_inbox': 'R1', 'cc-allocator': 'R1',
        'ses_base': 'R1', 'cc-waiter': 'R3'}
    monkeypatch.setattr(oc_seat, 'read_map', lambda: (_ for _ in ()).throw(SystemExit('bad seat map')))
    broken = REAL_FREESTANDING_KEEPS()
    assert broken['conversations'] == {} and 'bad seat map' in broken['error']
    async def no_current(session=None):
        return {'current': None, 'sessions': []}
    monkeypatch.setattr(oc_managers, 'manager_state', no_current)
    assert 'no current primary Manager' in REAL_FREESTANDING_KEEPS()['error']


def test_sessions_prune_default_uses_setting_and_explicit_override_wins(trim_env, monkeypatch):
    import oc_sessions
    e = trim_env
    settings = replace(h.oc_history_settings.load(), trim_sealed_days=9)
    monkeypatch.setattr(h.oc_history_settings, 'load', lambda: settings)
    monkeypatch.setattr(h, 'now_ms', lambda: MS)
    calls = fake_oc_delete(e, monkeypatch)
    args = dict(con=e.con, sources=e.sources, host=e.host, workflowy_factory=lambda: e.wf, pins=e.pins, print_report=False)
    assert oc_sessions.run_prune(None, False, **args) == (0, 0) and calls == []
    assert oc_sessions.run_prune(86400, False, **args) == (1, 0) and calls == [SID]


def test_trim_explicit_program_scope_is_a_selection_not_another_rule(trim_env, monkeypatch):
    e = trim_env
    e.sources.infos.append(oc_info('ses_other123456', metadata={'program': '[ap:DEF456]', 'kind': 'worker'}))
    e.sources.messages['ses_other123456'] = []
    archive_and_export(e)
    h.oc_seal_ledger.append('DEF456', MS - 8 * 86400000, '[ap:SEALED]', 'oc_seal')
    e.wf.notes['DEF456'] = root_note('[ap:SEALED]')
    calls = fake_oc_delete(e, monkeypatch)
    result = e.run(programs=['[ap:ABC123]'])
    assert calls == [SID] and result['deleted'] == [OC]
    assert [g['core'] for g in result['plan']['programs']] == ['ABC123']
    assert not any(handle == '[ap:DEF456]' for _, handle in e.wf.calls)


def test_unit_move_removes_empty_aggregate_atomically_and_republishes(archive_env):
    e = archive_env
    archive_and_export(e)
    future = e.con.execute('SELECT archived_at FROM units').fetchone()[0] + 10000
    e.con.execute('UPDATE units SET archived_at=?', (future,))
    h.export_archive(e.con)
    e.sources.records[0]['program'] = '[ap:DEF456]'
    e.sources.infos[0]['metadata']['program'] = '[ap:DEF456]'
    e.sources.infos[0]['time']['updated'] += 1
    with e.path.open('ab') as output:
        output.write((json.dumps(record('user', 'new attributed turn')) + '\n').encode())
    trace = []
    e.con.set_trace_callback(trace.append)
    result = h.archive(e.con, h.Selection(all=True), sources=e.sources, telemetry=e.telemetry)
    e.con.set_trace_callback(None)
    assert result['archived'] == 2 and not result['failed']
    assert [r[0] for r in e.con.execute('SELECT unit_key FROM units')] == ['program:DEF456']
    assert e.con.execute('SELECT sessions FROM units').fetchone()[0] == 2
    deleted = next(i for i, sql in enumerate(trace) if sql.startswith('DELETE FROM units'))
    assert max(i for i, sql in enumerate(trace[:deleted]) if sql == 'BEGIN IMMEDIATE') < deleted
    assert any(sql == 'COMMIT' for sql in trace[deleted + 1:])
    published = h.export_archive(e.con)
    assert len(published['exported']) == 1 and published['exported'][0]['through'] > future
    restored = h.rebuild(h.oc_history_settings.load().export_dir, e.tmp / 'moved-units.sqlite3')
    rebuilt = h.open_archive(restored['path'], readonly=True)
    try:
        assert data_rows(rebuilt) == data_rows(e.con)
    finally:
        rebuilt.close()


@pytest.mark.parametrize('source', ['claude', 'opencode'])
def test_first_backfill_waits_for_complete_source_census_and_next_sweep_catches_up(archive_env, monkeypatch, source):
    e = archive_env
    e.sources.records[0]['program'] = '[ap:DEF456]'
    wf = FakeWorkflowy({'ABC123': root_note('[ap:SEALED]', 'sealed'),
                       'DEF456': root_note('[ap:SEALED]', 'sealed')}, {'ABC123': 321, 'DEF456': 654})
    original = e.sources.opencode_sessions
    if source == 'claude':
        e.sources.host_error = 'temporarily offline'
    else:
        monkeypatch.setattr(e.sources, 'opencode_sessions', lambda: (_ for _ in ()).throw(OSError('temporarily offline')))
    first = h.sweep(e.con, sources=e.sources, telemetry=e.telemetry, workflowy_factory=lambda: wf)
    assert first['failed'] and h.meta_get(e.con, 'seals_backfilled_at') is None
    assert first['source_failures'][0]['source'] == source
    assert first['seals']['failures'][0]['source'] == source
    assert len(h.oc_seal_ledger.read()) == 1
    e.sources.host_error = None
    monkeypatch.setattr(e.sources, 'opencode_sessions', original)
    second = h.sweep(e.con, sources=e.sources, telemetry=e.telemetry, workflowy_factory=lambda: wf)
    assert not second['failed'] and not second['seals']['failures']
    assert h.meta_get(e.con, 'seals_backfilled_at') is not None
    assert set(h.oc_seal_ledger.read()) == {'ABC123', 'DEF456'}


def test_clockless_subagent_uses_own_mtime_not_parent_host_clock(archive_env):
    e = archive_env
    path = e.path.with_suffix('') / 'subagents/agent-clockless.jsonl'
    jsonl(path, [{'type': 'mode', 'mode': 'fixture'}, {'type': 'cost-state', 'totalCostUSD': 0}])
    modified = h.stamp_ms('2026-09-06T12:13:14.567Z') * 1000000 + 765432
    os.utime(path, ns=(modified, modified))
    expected = path.stat().st_mtime_ns // 1000000
    result = h.archive(e.con, h.Selection(all=True), sources=e.sources, telemetry=e.telemetry)
    key = CC + '/agent-clockless'
    row = e.con.execute('SELECT * FROM sessions WHERE key=?', (key,)).fetchone()
    assert result['archived'] == 3 and not result['failed']
    assert row['created_at'] == row['last_at'] == expected != MS
    assert row['kind'] == 'subagent' and body(e.con, key) == []
    assert {p['period'] for p in h.export_archive(e.con)['exported']} == {'2026-09', '2026-10'}
    assert h.verified(key, con=e.con, sources=e.sources) == (True, 'ok')


def test_record_only_write_rechecks_fresh_witness_under_transaction_two_connections(archive_env):
    e = archive_env
    content = e.path.read_bytes()
    e.path.unlink()
    e.sources.infos = []
    captured = []
    original = e.telemetry.session

    def overlapping_capture(sid):
        if sid == 'cc-' + UUID and not captured:
            # A has already taken its empty run-start snapshot/census and
            # prepared a record-only row; B lands the first transcript capture.
            e.path.write_bytes(content)
            other = h.open_archive(h.oc_history_settings.load().archive_path)
            try:
                sources = FakeSources(e.sources.projects, records=copy.deepcopy(e.sources.records))
                result = h.archive(other, h.Selection(sessions={CC}), sources=sources, telemetry=FakeTelemetry())
                assert result['written'] == [CC]
                captured.append(data_rows(other))
            finally:
                other.close()
            e.path.unlink()  # now the stored conversation must remain permanent
        return original(sid)

    e.telemetry.session = overlapping_capture
    changes = e.con.total_changes
    result = h.archive(e.con, h.Selection(program='ABC123'), sources=e.sources, telemetry=e.telemetry)
    assert len(captured) == 1 and result['archived'] == 0 and result['unchanged'] == 1 and not result['failed']
    assert data_rows(e.con) == captured[0] and e.con.total_changes == changes
    assert [t['text'] for t in body(e.con, CC)] == ['prompt', 'answer']
    assert h.verified(CC, con=e.con, sources=e.sources) == (False, 'source-gone')


def append_turn(e, backend, text):
    if backend == 'claude':
        with e.path.open('ab') as output:
            output.write((json.dumps(record('user', text)) + '\n').encode())
    else:
        e.sources.messages[SID].append({'id': text, 'type': 'user', 'text': text, 'time': {'created': MS + 3000}})
        e.sources.infos[0]['time']['updated'] += 1000


def test_trimmed_row_is_never_replaced_two_connections(archive_env):
    e = archive_env
    h.archive(e.con, h.Selection(all=True), sources=e.sources, telemetry=e.telemetry)
    append_turn(e, 'claude', 'late turn')  # A's capture is NEWER than the stored row: only pruned_at refuses it
    landed = []
    original = e.telemetry.session

    def prune_lands(sid):
        if sid == 'cc-' + UUID and not landed:
            # A holds its capture; meanwhile a prune trims the stored conversation and records it.
            other = h.open_archive(h.oc_history_settings.load().archive_path)
            try:
                assert t._mark_pruned(other, [CC]) == [CC]
                landed.append(data_rows(other))
            finally:
                other.close()
        return original(sid)

    e.telemetry.session = prune_lands
    changes = e.con.total_changes
    result = h.archive(e.con, h.Selection(all=True), sources=e.sources, telemetry=e.telemetry)
    assert len(landed) == 1 and result['written'] == [] and not result['failed']
    assert data_rows(e.con) == landed[0] and e.con.total_changes == changes
    assert [t['text'] for t in body(e.con, CC)] == ['prompt', 'answer']


@pytest.mark.parametrize('backend', ['claude', 'opencode'])
def test_older_capture_never_replaces_newer_two_connections(archive_env, backend):
    e = archive_env
    h.archive(e.con, h.Selection(all=True), sources=e.sources, telemetry=e.telemetry)
    key, sid = (CC, 'cc-' + UUID) if backend == 'claude' else (OC, SID)
    append_turn(e, backend, 'first late turn')  # S1: what run A captures
    landed = []
    original = e.telemetry.session

    def newer_capture_lands(current):
        if current == sid and not landed:
            # A holds S1; the conversation writes S2, and run B archives it (a prune could verify it now).
            append_turn(e, backend, 'second late turn')
            other = h.open_archive(h.oc_history_settings.load().archive_path)
            try:
                sources = FakeSources(e.sources.projects, copy.deepcopy(e.sources.infos),
                                      copy.deepcopy(e.sources.messages), copy.deepcopy(e.sources.records))
                result = h.archive(other, h.Selection(sessions={key}), sources=sources, telemetry=FakeTelemetry())
                assert result['written'] == [key]
                landed.append(data_rows(other))
            finally:
                other.close()
        return original(current)

    e.telemetry.session = newer_capture_lands
    changes = e.con.total_changes
    result = h.archive(e.con, h.Selection(all=True), sources=e.sources, telemetry=e.telemetry)
    assert len(landed) == 1 and result['written'] == [] and not result['failed']
    assert data_rows(e.con) == landed[0] and e.con.total_changes == changes
    assert body(e.con, key)[-1]['text'] == 'second late turn'
    row = e.con.execute('SELECT * FROM sessions WHERE key=?', (key,)).fetchone()
    assert e.sources.live_witness(row) == row['witness']  # the stored capture is the live state


def test_forgotten_transcript_recreated_at_its_path_is_never_captured(archive_env):
    e = archive_env
    h.archive(e.con, h.Selection(all=True), sources=e.sources, telemetry=e.telemetry)
    before, changes = data_rows(e.con), e.con.total_changes
    # forget accepted but not yet recorded; a native process left open writes a fragment at the old path
    e.sources.records[0].update(owner='gone', archived={'at': MS + 5000, 'key': CC, 'by': 'forget'}, forget_pending=True)
    e.path.unlink()
    jsonl(e.path, [record('user', 'fragment')])
    e.sources._transcripts = None
    result = h.archive(e.con, h.Selection(all=True), sources=e.sources, telemetry=e.telemetry)
    assert result['written'] == [] and result['source_gone'] == [CC] and not result['failed']
    assert data_rows(e.con) == before and e.con.total_changes == changes


def test_trim_report_shows_trimmed_rows_as_already_gone_not_kept(trim_env, monkeypatch, capsys):
    e = trim_env
    e.host.implemented, e.host.pending = ['forget'], True
    fake_oc_delete(e, monkeypatch)
    run = dict(sources=e.sources, host=e.host, workflowy_factory=lambda: e.wf, pins=e.pins)
    first = t.run(e.con, **run)
    output = capsys.readouterr().out
    assert first['deleted'] == [OC] and [p['key'] for p in first['pending']] == [CC]
    assert '1 forgotten on the host, recorded on the next run' in output and 'pending host completion' not in output
    t.run(e.con, dry_run=True, **run)
    output = capsys.readouterr().out
    assert 'Already gone from the live stores (in 📦 History): 2 conversations (1 program).' in output
    assert 'Kept' not in output


def test_prune_dry_run_names_originals_folder_and_writes_none(trim_env, capsys):
    e = trim_env
    e.host.implemented = ['forget']
    settings = h.oc_history_settings.load()
    result = t.run(e.con, sources=e.sources, host=e.host, workflowy_factory=lambda: e.wf, pins=e.pins, dry_run=True)
    assert result['plan']['originals'] == {'dir': settings.originals_dir, 'files': 2}
    assert f"Full originals: 2 compressed files would be written to {settings.originals_dir}/YYYY-MM/" in capsys.readouterr().out
    assert Path(settings.originals_dir).parent == Path(settings.export_dir) and not Path(settings.originals_dir).exists()


def tar_files(path):
    import tarfile
    with tarfile.open(path, 'r:gz') as tar:
        return {m.name: tar.extractfile(m).read() for m in tar}


def test_prune_writes_each_verified_full_original_before_its_deletion(trim_env, monkeypatch):
    e = trim_env
    e.host.implemented = ['forget']
    agent = e.path.with_suffix('') / 'subagents/agent-child.jsonl'
    jsonl(agent, [record('user', 'archived child')])
    agent.with_name('agent-child.meta.json').write_text('{"agentType":"fixture"}')
    run = e.tmp / 'state' / UUID / 'g000001'
    run.mkdir(parents=True)
    (run / 'stdout.bin').write_bytes(b'raw stream')
    (run / 'prompt.md').write_text('the seat prompt')
    e.sources.records[0]['run_dir'] = str(run)
    e.sources._transcripts = None
    archive_and_export(e)
    settings = h.oc_history_settings.load()
    folder = Path(settings.originals_dir) / '2026-10'
    oc_file, cc_file = folder / f'opencode-{SID}.tar.gz', folder / f'claude-cc-{UUID}.tar.gz'
    live = {'info': copy.deepcopy(e.sources.infos[0]), 'messages': copy.deepcopy(e.sources.messages[SID]),
            'transcript': e.path.read_bytes(), 'agent': agent.read_bytes()}
    present = []
    fake_oc_delete(e, monkeypatch, after=lambda sid: present.append(oc_file.exists()))
    call = e.host.call

    def host_call(method, **params):
        if method == 'forget':
            present.append(cc_file.exists())
        return call(method, **params)

    e.host.call = host_call
    result = e.run()
    assert present == [True, True] and set(result['deleted']) == {OC, CC, CC + '/agent-child'} and not result['failures']
    assert sorted(o['path'] for o in result['originals']) == sorted([str(oc_file), str(cc_file)])
    oc = tar_files(oc_file)
    assert list(oc) == ['manifest.json', 'session.json', 'messages.json']
    assert json.loads(oc['session.json']) == live['info'] and json.loads(oc['messages.json']) == live['messages']
    cc, project = tar_files(cc_file), e.path.parent.name
    assert cc[f'projects/{project}/{UUID}.jsonl'] == live['transcript']
    assert cc[f'projects/{project}/{UUID}/subagents/agent-child.jsonl'] == live['agent']
    assert cc[f'projects/{project}/{UUID}/subagents/agent-child.meta.json'] == b'{"agentType":"fixture"}'
    assert cc[f'run/{UUID}/g000001/stdout.bin'] == b'raw stream' and cc[f'run/{UUID}/g000001/prompt.md'] == b'the seat prompt'
    assert json.loads(cc['host-record.json'])['execution_id'] == 'cc-' + UUID
    manifests = {}
    for key, files in ((OC, oc), (CC, cc)):
        manifest = manifests[key] = json.loads(files.pop('manifest.json'))
        assert manifest['key'] == key and manifest['format'] == 'session-history-original'
        assert {f['name']: f['sha256'] for f in manifest['files']} == {n: hashlib.sha256(d).hexdigest() for n, d in files.items()}
    assert set(manifests[CC]['witnesses']) == {CC, CC + '/agent-child'} and set(manifests[OC]['witnesses']) == {OC}
    assert not [p for p in folder.iterdir() if p.name.startswith('.')]
    # The backup readers see only their own files beside the originals subfolder.
    assert h.status(settings)['exports'] == 1 and h.status(settings)['originals'] == 2
    assert h.export_archive(e.con)['exported'] == []
    restored = h.rebuild(settings.export_dir, e.tmp / 'rebuilt.sqlite3')
    rebuilt = h.open_archive(restored['path'], readonly=True)
    try:
        assert restored['files'] == 1 and data_rows(rebuilt) == data_rows(e.con)
    finally:
        rebuilt.close()


@pytest.mark.parametrize('fault', ['replace', 'read-back'])
def test_prune_failed_original_keeps_conversation_live(trim_env, monkeypatch, fault):
    e = trim_env
    settings, real_replace = h.oc_history_settings.load(), os.replace

    def replace(source, target):
        if 'full-originals' not in str(target):
            return real_replace(source, target)
        if fault == 'replace':
            raise OSError('E: is not reachable')
        real_replace(source, target)
        Path(target).write_bytes(b'not a tar')

    monkeypatch.setattr(h.os, 'replace', replace)
    calls = fake_oc_delete(e, monkeypatch)
    result = e.run()
    assert calls == [] and result['deleted'] == [] and result['originals'] == []
    assert [s['key'] for s in result['skipped']] == [OC] and 'full original not written' in result['skipped'][0]['reason']
    assert [f['key'] for f in result['failures']] == [OC]
    assert e.con.execute('SELECT pruned_at FROM sessions WHERE key=?', (OC,)).fetchone()[0] is None
    assert not [p for p in Path(settings.originals_dir).rglob('*') if p.is_file()]


@pytest.mark.parametrize('backend', ['claude', 'opencode'])
def test_prune_source_changed_after_recheck_is_a_skip_without_original(trim_env, monkeypatch, backend):
    e = trim_env
    e.host.implemented = ['forget']
    key = CC if backend == 'claude' else OC
    actual = t.plan

    def plan(*args, **kw):
        fresh = actual(*args, **kw)
        if kw.get('recheck_key') == key:
            append_turn(e, backend, 'arrived after the last-moment check')
        return fresh

    monkeypatch.setattr(t, 'plan', plan)
    fake_oc_delete(e, monkeypatch)
    result = e.run()
    assert key not in result['deleted'] and not result['failures']
    assert [s['key'] for s in result['skipped']] == [key] and 'changed since it was verified' in result['skipped'][0]['reason']
    assert [o['key'] for o in result['originals']] == [k for k in (OC, CC) if k != key]
    assert not any(method == 'forget' for method, _ in e.host.calls) or backend == 'opencode'


# ---------------------------------------------------------------------------- the compact copy's telemetry rows

def facts_of(con, key):
    row = con.execute('SELECT version,codec,body,sha256 FROM facts WHERE key=?', (key,)).fetchone()
    if row is None:
        return None
    raw = zlib.decompress(row['body'])
    assert hashlib.sha256(raw).hexdigest() == row['sha256'] and row['codec'] == 'zlib-json'
    return json.loads(raw)


def telemetry_transcript(path):
    command = 'cd /r && python3 -m pytest scripts/test_x.py -q ' + 'x' * 300   # longer than the 120-character preview
    return jsonl(path, [
        {**record('user', 'You are a QUICK WORKER (session x)'), 'uuid': 'u-1'},
        {**assistant('msg_1', [{'type': 'tool_use', 'id': 'toolu_1', 'name': 'Bash', 'input': {'command': command}},
                               {'type': 'tool_use', 'id': 'toolu_2', 'name': 'Edit',
                                'input': {'file_path': '/r/a.py', 'old_string': 'a', 'new_string': 'b'}}]),
         'uuid': 'a-1', 'timestamp': '2026-10-01T12:35:00.000Z'},
        {**record('user', [{'type': 'tool_result', 'tool_use_id': 'toolu_1', 'content': 'ok'},
                           {'type': 'tool_result', 'tool_use_id': 'toolu_2', 'content': 'ok'}]),
         'uuid': 'r-1', 'timestamp': '2026-10-01T12:35:09.500Z'},
        {**assistant('msg_2', [{'type': 'text', 'text': 'done'}]), 'uuid': 'a-2', 'timestamp': '2026-10-01T12:35:10.000Z'},
        {**record('user', 'FOLLOW-UP from your conductor (session x): next'), 'uuid': 'u-2',
         'timestamp': '2026-10-01T12:40:00.000Z'},
    ]), command


def test_the_compact_copy_keeps_turn_and_tool_rows_beside_an_unchanged_body(archive_env):
    e = archive_env
    _path, command = telemetry_transcript(e.path)
    h.archive(e.con, h.Selection(all=True), sources=e.sources, telemetry=e.telemetry)
    assert h.ARCHIVE_VERSION == 4 and h.valid_turns(body(e.con, CC))
    assert [t['tools'][0]['preview'] for t in body(e.con, CC) if t.get('tools')][0] == h.compact({'command': command})[:120]
    facts = facts_of(e.con, CC)
    assert [(t['kind'], t['leg'], t['absorbed']) for t in facts['turns']] == [
        ('launch', 1, 'first'), ('follow-up', 2, 'after-turn')]
    calls = {c['call_id']: c for c in facts['tool_calls']}
    assert json.loads(calls['toolu_1']['input'])['command'] == command      # the whole command, not the preview
    assert (calls['toolu_1']['class'], calls['toolu_1']['class_rules']) == ('tests', 'tt0.5')
    assert (calls['toolu_1']['started_at'], calls['toolu_1']['ended_at']) == (1790858100000, 1790858109500)
    assert calls['toolu_2']['edited_paths'] == json.dumps(['/r/a.py'])
    assert (calls['toolu_1']['waits_on_kind'], calls['toolu_1']['waits_on']) == (None, None)   # a test run waits on nothing named
    assert facts['waits_rules'] == 'w1'
    assert facts_of(e.con, OC)['turns'][0]['kind'] == 'launch'


def test_the_compact_copy_alone_rebuilds_the_ledger_rows(archive_env):
    """The proof: export, rebuild from the backups alone, and regenerate turns and tool_calls with no transcript."""
    import usage_db_turns
    e = archive_env
    telemetry_transcript(e.path)
    archive_and_export(e)
    with e.path.open('rb') as stream:
        from_transcript = usage_db_turns.claude_facts(stream, 'cc-' + UUID, e.sources.records[0])
    e.path.unlink()   # trimmed: no transcript is left
    result = h.rebuild(h.oc_history_settings.load().export_dir, e.tmp / 'rebuilt.sqlite3')
    rebuilt = h.open_archive(result['path'], readonly=True)
    try:
        copied = facts_of(rebuilt, CC)
        assert copied == facts_of(e.con, CC)
        expected = usage_db_turns.rows_from_facts('cc-' + UUID, from_transcript, 'history')
        assert usage_db_turns.rows_from_facts('cc-' + UUID, copied, 'history') == expected
        row = rebuilt.execute('SELECT * FROM sessions WHERE key=?', (CC,)).fetchone()
        facts, how = usage_db_turns.history_facts(rebuilt, CC, row)
        assert how == 'history' and usage_db_turns.rows_from_facts('cc-' + UUID, facts, 'history') == expected
        turns, calls = expected
        assert [t['kind'] for t in turns] == ['launch', 'follow-up'] and {c['call_id'] for c in calls} == {'toolu_1', 'toolu_2'}
    finally:
        rebuilt.close()


def test_an_old_backup_without_facts_rebuilds_and_the_trim_gate_ignores_them(archive_env):
    e = archive_env
    telemetry_transcript(e.path)
    archive_and_export(e)
    settings = h.oc_history_settings.load()
    before = h.verified(CC, con=e.con, settings=settings, sources=e.sources)
    path = h.export_path(settings, MS)
    lines = export_lines(path)
    assert [line['key'] for line in lines if line['type'] == 'facts'] == sorted([CC, OC])
    write_export(path, [line for line in lines if line['type'] != 'facts'])   # as an older archiver wrote it
    result = h.rebuild(settings.export_dir, e.tmp / 'old.sqlite3')
    rebuilt = h.open_archive(result['path'], readonly=True)
    try:
        assert rebuilt.execute('SELECT count(*) FROM facts').fetchone()[0] == 0
        assert data_rows(rebuilt)['bodies'] == data_rows(e.con)['bodies']
    finally:
        rebuilt.close()
    e.con.execute('DELETE FROM facts')
    assert h.verified(CC, con=e.con, settings=settings, sources=e.sources) == before


def test_a_failed_compact_copy_never_fails_the_archive(archive_env, monkeypatch):
    e = archive_env
    import usage_db_turns
    monkeypatch.setattr(usage_db_turns, 'claude_facts', lambda *a, **k: 1 / 0)
    report = h.archive(e.con, h.Selection(all=True), sources=e.sources, telemetry=e.telemetry)
    assert report['failed'] == 0 and facts_of(e.con, CC) is None and h.valid_turns(body(e.con, CC))


def test_facts_backfill_gives_old_rows_their_copy_and_the_next_export_carries_it(archive_env):
    e = archive_env
    telemetry_transcript(e.path)
    archive_and_export(e)
    settings = h.oc_history_settings.load()
    expected = {key: facts_of(e.con, key) for key in (CC, OC)}
    gate = h.verified(CC, con=e.con, settings=settings, sources=e.sources)
    e.con.execute('DELETE FROM facts')   # as archived before the facts table
    assert h.export_archive(e.con, settings) == {'exported': [], 'failures': []}
    report = h.backfill_facts(e.con, settings, sources=e.sources, batch=1)
    assert (report['live'], report['written']) == (2, 2)
    assert {key: facts_of(e.con, key) for key in (CC, OC)} == expected
    assert json.loads(h.meta_get(e.con, 'export_stale_periods')) == ['2026-10']
    exported = h.export_archive(e.con, settings)
    assert len(exported['exported']) == 1 and json.loads(h.meta_get(e.con, 'export_stale_periods')) == []
    lines = export_lines(h.export_path(settings, MS))
    assert sorted(line['key'] for line in lines if line['type'] == 'facts') == sorted([CC, OC])
    assert h.backfill_facts(e.con, settings, sources=e.sources) == {}   # idempotent: nothing left
    assert h.verified(CC, con=e.con, settings=settings, sources=e.sources) == gate   # the trim gate never reads copies


def test_facts_backfill_reads_the_full_original_when_the_live_source_changed(archive_env, monkeypatch):
    import usage_db_turns
    e = archive_env
    telemetry_transcript(e.path)
    h.archive(e.con, h.Selection(all=True), sources=e.sources, telemetry=e.telemetry)
    settings = h.oc_history_settings.load()
    copy = facts_of(e.con, CC)
    e.con.execute('DELETE FROM facts')
    with e.path.open('ab') as stream:   # the live transcript moved on: its witness no longer matches
        stream.write(b'{"type":"user","uuid":"later","message":{"content":"more"}}\n')
    folder = Path(settings.originals_dir) / '2026-10'
    folder.mkdir(parents=True)
    (folder / ('claude-cc-' + UUID + '.tar.gz')).write_bytes(b'')
    reads = []
    monkeypatch.setattr(usage_db_turns, 'original_facts',
                        lambda path: reads.append(path.name) or {'cc-' + UUID: dict(copy)})
    e.sources.infos[0]['time']['updated'] += 1   # OpenCode moved on too, and has no original
    report = h.backfill_facts(e.con, settings, sources=e.sources)
    assert (report['original'], report['no_source'], report.get('live', 0)) == (1, 1, 0)
    assert facts_of(e.con, CC) == copy and facts_of(e.con, OC) is None
    assert reads == ['claude-cc-' + UUID + '.tar.gz']


# ------------------------------------------------------------------------------ trimming inside programs not sealed

DAY = 86400000
T0 = MS - 40 * DAY   # the program's last activity before Dan's holiday


def member_claude(e, sid, at_ms, *, role='helper', socket=None, labels=None, **extra):
    """A Claude conversation of program [ap:ACTIVE] (not sealed), ended, last active at at_ms, with its transcript."""
    path = e.tmp / 'projects' / 'project' / (sid + '.jsonl')
    jsonl(path, [record('user', 'prompt ' + sid[:4]), assistant('answer-' + sid[:4], [{'type': 'text', 'text': 'answer'}])])
    e.sources.records.append({'execution_id': 'cc-' + sid, 'native_uuid': sid, 'program': '[ap:ACTIVE]',
                              'labels': {'title': f'{role} {sid[:4]}', **(labels or {})}, 'role': role, 'socket': socket,
                              'first_launched_at': at_ms / 1000 - 600, 'last_activity_at': at_ms / 1000, 'generation': 1,
                              'state': 'exited', 'owner': 'gone', 'native_transcript_path_expected': str(path), **extra})
    return 'cc-' + sid


def active_root(conductor, *, quick_state='  state: running', state=None):
    """[ap:ACTIVE]'s root note: its registry row for the live Conductor, and quick_state or a ConductorState pointer."""
    note = ('```yaml\nprogram_interface:\n  seal: null\n' + (f'  state: "{state}"\n' if state else '')
            + f'  sessions:\n    - number: 2\n      execution: {{backend: claude, id: "{conductor}"}}\n      state: running\n```')
    return note + (f'\n\n```yaml\nquick_state:\n{quick_state}\n```' if quick_state is not None else '')


def active_program(e, monkeypatch, woke=False, program_star=False):
    """Dan's holiday, as a fixture: a quick program busy until T0, then quiet; woke: its Conductor answered a question on
    day 8; program_star: the program ★ every quick program gets at launch. Every session but four finished ones is
    still needed."""
    s = {name: f'{n:08x}-1111-4222-8333-444444444444' for n, name in enumerate(
        ('conductor', 'old_conductor', 'worker', 'old_worker', 'prepass', 'author', 'partial', 'finished', 'relay',
         'starred'), start=0xA0000001)}
    ids = {'conductor': member_claude(e, s['conductor'], T0, role='conductor', labels={'registry_n': 2}),
           'old_conductor': member_claude(e, s['old_conductor'], T0 - 9 * DAY, role='conductor', labels={'registry_n': 1}),
           'worker': member_claude(e, s['worker'], T0 - 3600000, role='worker', socket='[ap:LEG2]'),
           'old_worker': member_claude(e, s['old_worker'], T0 - 9 * DAY, role='worker', socket='[ap:LEG1]'),
           'prepass': member_claude(e, s['prepass'], T0 - 12 * DAY, role='worker', socket='[ap:PRE001]',
                                    labels={'pre_pass': True}),
           'partial': member_claude(e, s['partial'], T0 - 3 * 3600000, socket='[ap:HELP01]'),
           'finished': member_claude(e, s['finished'], T0 - 3 * DAY, socket='[ap:HELP02]'),
           'relay': member_claude(e, s['relay'], T0 - 4 * 3600000, role='worker', socket='[ap:LEGR01]'),
           'starred': member_claude(e, s['starred'], T0 - 5 * 3600000, socket='[ap:HELP03]')}
    ids['author'] = member_claude(e, s['author'], T0 - 2 * DAY, role='worker', socket='[ap:AUTH01]',
                                  labels={'kind': 'fork', 'seat_base': ids['prepass']})
    e.sources._transcripts = None
    archive_and_export(e)
    if woke:   # day 8: Dan asks the Conductor a question; it answers and ends its turn
        next(r for r in e.sources.records if r['execution_id'] == ids['conductor'])['last_activity_at'] = (T0 + 8 * DAY) / 1000
    e.pins.set('session:claude:' + ids['starred'])
    if program_star:
        e.pins.set('program:ACTIVE')
    monkeypatch.setattr(t, '_relay_named', lambda cache=None: {ids['relay']})
    quick = f'  state: halted\n  active_socket: "[ap:LEG2]"\n  worker_sessions: ["{ids["worker"]}"]\n  support: []'
    e.wf.notes.update({'ACTIVE': ('[ap:ACTIVE] ⚡ QUICK PROGRAM · Holiday fixture', active_root(ids['conductor'], quick_state=quick)),
                       'LEG1': '## Task\nleg 1\n\n## Result\ndone', 'LEG2': '## Task\nleg 2\n\n## Result\ndone',
                       'PRE001': '## Result\nread', 'AUTH01': '## Report\nprompt written',
                       'HELP01': '## Task\nsweep\n\n## PARTIAL\nhalf done', 'HELP02': '## Result\nswept',
                       'HELP03': '## Result\nstarred', 'LEGR01': '## Result\nleg'})
    return ids


def active_rows(plan):
    return {r['id']: r for g in plan['programs'] if g['core'] == 'ACTIVE' for r in g['sessions'] if r['kind'] == 'session'}


@pytest.mark.parametrize('note,expected', [
    ('## Result\nold\n## PARTIAL\nunfinished', 'partial'),
    ('## PARTIAL\nold\n## Result\nfinished', None),
    ('## PARTIAL\nold\n## Continuation\nresumed', None),
    ('~~~markdown\n## PARTIAL\nexample\n~~~\n', None),
    ('````markdown\n```\n## PARTIAL\n````\n', None),
    ('```markdown\n## PARTIAL\nunclosed', None),
    ('**PARTIAL**\nunfinished', None),
    ('### PARTIAL\nunfinished', None),
    ('## Partial\nunfinished', None),
])
def test_trim_partial_keep_is_the_current_shared_landing(trim_env, monkeypatch, note, expected):
    e = trim_env
    ids = active_program(e, monkeypatch)
    e.wf.notes['HELP01'] = note
    facts = t._program_trim_state({'ACTIVE': [(ids['partial'], '[ap:HELP01]')]}, lambda: e.wf)
    assert facts['ACTIVE']['error'] is None
    assert facts['ACTIVE']['sockets'] == {'[ap:HELP01]': expected}


def test_program_newest_measures_a_woken_program_from_before_its_quiet_spell():
    busy = [T0 - n * DAY for n in range(30)]
    assert t._program_newest(busy, 7, T0 + DAY) == (T0, None)                       # Dan's rule: the newest activity
    woke = busy + [T0 + 8 * DAY]                                                    # a question after 8 quiet days
    assert t._program_newest(woke, 7, T0 + 8 * DAY + 3600000) == (T0, {'woke_at': T0 + 8 * DAY, 'measured_from': T0})
    awake = woke + [T0 + 8 * DAY + n * DAY for n in range(1, 8)]                  # 7 days awake again
    assert t._program_newest(awake, 7, T0 + 15 * DAY + 3600000) == (T0 + 15 * DAY, None)
    assert t._program_newest(woke, 7, T0 + 16 * DAY) == (T0 + 8 * DAY, None)       # a week after the wake, quiet again
    assert t._program_newest([], 7, T0) == (None, None) and t._program_newest([None], 7, T0) == (None, None)


@pytest.mark.parametrize('program_star', [False, True], ids=['unstarred', 'program-starred'])
def test_holiday_a_question_after_eight_quiet_days_trims_nothing_the_program_still_needs(trim_env, monkeypatch,
                                                                                         program_star):
    """Dan, 11-27: 'if I go away for vacation for eight days and nothing happens in the program' and then ask its
    Conductor a question, nothing still needed is trimmed: the wake changes nothing for a week, and every guard is
    structural, so it holds at any age, with or without the program ★ (which is not one of them)."""
    e = trim_env
    ids = active_program(e, monkeypatch, program_star=program_star)
    needed = {'conductor': "the program's newest Conductor", 'worker': "named by its program's state (root note or ConductorState)",
              'prepass': 'a pre-pass or fork base the program can fork again', 'partial': 'its socket holds a ## PARTIAL',
              'relay': 'a relay series leg (a BACK resumes it)', 'starred': 'conversation is starred'}
    plan_at = lambda now: t.plan(now, con=e.con, sources=e.sources, host=e.host, workflowy_factory=lambda: e.wf,
                                      pins=e.pins)
    quiet = plan_at(T0 + DAY)                                                       # on holiday: Dan's rule as written
    before = {k for k, r in active_rows(quiet).items() if r['eligible']}
    assert before == {ids['old_worker'], ids['old_conductor']}
    group = next(g for g in quiet['programs'] if g['core'] == 'ACTIVE')
    assert group['unsealed'] and group['newest_activity'] == T0 and group['woke'] is None
    # Day 8: Dan asks the Conductor a question; it answers and ends its turn. Everything else is now 8 days old.
    conductor = next(r for r in e.sources.records if r['execution_id'] == ids['conductor'])
    conductor['last_activity_at'] = (T0 + 8 * DAY) / 1000
    woken = plan_at(T0 + 8 * DAY + 3600000)
    assert {k for k, r in active_rows(woken).items() if r['eligible']} == before   # the wake made nothing trimmable
    group = next(g for g in woken['programs'] if g['core'] == 'ACTIVE')
    assert group['woke'] == {'woke_at': T0 + 8 * DAY, 'measured_from': T0 - 3600000}
    # Still quiet a week after the wake: the plain rule applies, and only the structural guards stand between.
    later = active_rows(plan_at(T0 + 16 * DAY))
    assert {k for k, r in later.items() if r['eligible']} == {ids['old_worker'], ids['old_conductor'], ids['author'],
                                                               ids['finished']}
    for name, reason in needed.items():
        row = later[ids[name]]
        assert not row['eligible'] and row['reason'] == reason, (name, row['reason'])
    # A busy Conductor answering the question is live work, at any age.
    conductor.update(owner='host', state='ready')
    assert active_rows(plan_at(T0 + 16 * DAY))[ids['conductor']]['rule'] == 'R3'


@pytest.mark.parametrize('program_star', [False, True], ids=['unstarred', 'program-starred'])
def test_holiday_prune_trims_only_the_finished_and_records_each_under_its_program(trim_env, monkeypatch, program_star):
    e = trim_env
    ids = active_program(e, monkeypatch, woke=True, program_star=program_star)
    monkeypatch.setattr(h, 'now_ms', lambda: T0 + 16 * DAY)
    e.host.implemented = ['forget']
    fake_oc_delete(e, monkeypatch)
    result = e.run()
    forgotten = {eid for method, params in e.host.calls if method == 'forget' for eid in params['execution_ids']}
    assert {ids['old_worker'], ids['old_conductor'], ids['author'], ids['finished']} <= forgotten
    assert not forgotten & {ids[n] for n in ('conductor', 'worker', 'prepass', 'partial', 'relay', 'starred')}
    reads = [c for c in e.wf.calls if c == ('read_note', '[ap:ACTIVE]')]
    assert len(reads) == 1                                                          # the recheck reuses the plan's read
    pruned = dict(e.con.execute("SELECT key, program_core FROM sessions WHERE pruned_at IS NOT NULL AND program_core='ACTIVE'"))
    assert set(pruned) == {'claude:' + ids[n] for n in ('old_worker', 'old_conductor', 'author', 'finished')}
    assert not result['failures']


@pytest.mark.parametrize('fault', ['root', 'no-interface', 'quick_state', 'state-pointer', 'state-parse', 'two-states',
                                   'seal', 'relay', 'keeps', 'persist'])
def test_in_program_anything_unreadable_holds_the_whole_program(trim_env, monkeypatch, fault):
    e = trim_env
    ids = active_program(e, monkeypatch, woke=True)
    name, note = e.wf.notes['ACTIVE']
    if fault == 'root':
        e.wf.notes['ACTIVE'] = OSError('Workflowy down')
    elif fault == 'no-interface':
        e.wf.notes['ACTIVE'] = (name, 'a root note with no program_interface')
    elif fault == 'quick_state':
        e.wf.notes['ACTIVE'] = (name, note.replace('  state: halted', '  state: [halted'))
    elif fault in ('state-pointer', 'state-parse'):
        e.wf.notes['ACTIVE'] = (name, active_root(ids['conductor'], quick_state=None, state='[ap:STATE1]'))
        e.wf.notes['STATE1'] = OSError('gone') if fault == 'state-pointer' else 'conductor_state: [broken'
    elif fault == 'two-states':
        e.wf.notes['ACTIVE'] = (name, active_root(ids['conductor'], quick_state=None))
        e.wf.notes['children:ACTIVE'] = [{'id': 'aaaa', 'name': '⚙️ ConductorState · v1'},
                                        {'id': 'bbbb', 'name': '⚙️ ConductorState · v2'}]
    elif fault == 'seal':
        e.wf.notes['ACTIVE'] = (name, note.replace('  seal: null', '  seal: "[ap:SEAL02]"'))
        e.wf.notes['SEAL02'] = '```yaml\nprogram_seal:\n  state: sealed\n```'
    elif fault == 'relay':
        monkeypatch.setattr(t, '_relay_named', lambda cache=None: (_ for _ in ()).throw(PermissionError('relay state')))
    elif fault == 'keeps':
        e.keeps['error'] = 'fixture: directory unreadable'
    else:
        e.wf.notes['ACTIVE'] = (name + ' #oc-persist', note)
    rows = active_rows(t.plan(T0 + 16 * DAY, con=e.con, sources=e.sources, host=e.host,
                                   workflowy_factory=lambda: e.wf, pins=e.pins))
    assert rows and not any(r['eligible'] for r in rows.values()), {k: r['reason'] for k, r in rows.items()}
    held = {r['rule'] for r in rows.values() if r['id'] in (ids['old_worker'], ids['finished'])}
    assert held == ({'R6'} if fault == 'persist' else {'R2'})


def test_in_program_a_program_star_holds_nothing_but_a_sealed_program_keep_holds_it_whole(trim_env, monkeypatch):
    """Inside a program not sealed, a program ★ is not a hold: its finished, idle
    sessions go and a session ★ still holds its own. Once sealed, Keep or ★ holds it whole."""
    e = trim_env
    ids = active_program(e, monkeypatch, woke=True, program_star=True)
    plan_at = lambda: t.plan(T0 + 16 * DAY, con=e.con, sources=e.sources, host=e.host,
                                  workflowy_factory=lambda: e.wf, pins=e.pins)
    plan = plan_at()
    rows, group = active_rows(plan), next(g for g in plan['programs'] if g['core'] == 'ACTIVE')
    assert group['unsealed'] and group['exclusion'] is None
    assert {k for k, r in rows.items() if r['eligible']} == {ids[n] for n in ('old_worker', 'old_conductor', 'author', 'finished')}
    assert (rows[ids['starred']]['rule'], rows[ids['starred']]['reason']) == ('R4', 'conversation is starred')
    assert not any(r['reason'] == 'program is starred' for r in rows.values())
    # Sealed (a seal-ledger line and its seal note), either the program star or Keep holds it whole.
    h.oc_seal_ledger.append('ACTIVE', T0 + 8 * DAY + 2 * 3600000, '[ap:SEALA1]', 'oc_seal')
    name, note = e.wf.notes['ACTIVE']
    e.wf.notes.update({'ACTIVE': (name, note.replace('  seal: null', '  seal: "[ap:SEALA1]"')),
                       'SEALA1': '```yaml\nprogram_seal:\n  state: sealed\n```'})
    plan = plan_at()
    group = next(g for g in plan['programs'] if g['core'] == 'ACTIVE')
    assert group['exclusion'] == {'rule': 'R4', 'reason': 'program is starred', 'blocked_by': 'program:ACTIVE'}
    assert not any(r['eligible'] for r in active_rows(plan).values())
    e.pins.mark('program:ACTIVE', 'keep')
    plan = plan_at()
    group = next(g for g in plan['programs'] if g['core'] == 'ACTIVE')
    assert group['exclusion'] == {'rule': 'R4', 'reason': 'program is kept', 'blocked_by': 'program:ACTIVE'}
    assert not any(r['eligible'] for r in active_rows(plan).values())
    e.pins.set('program:ACTIVE', False)
    assert all(r['eligible'] for r in active_rows(plan_at()).values())


def test_in_program_state_names_a_session_by_id_prefix_socket_or_in_a_conductor_state(trim_env, monkeypatch):
    e = trim_env
    ids = active_program(e, monkeypatch, woke=True)
    name, _ = e.wf.notes['ACTIVE']
    state = ('```yaml\nconductor_state:\n  version: 3\n  in_flight:\n'
             f'    - {{socket: "[ap:HELP02]", session_id: "described in prose", status: partial}}\n'
             f'  next_step: "resume {ids["old_worker"][:11]}… on its socket"\n```')
    for where in ('pointer', 'title'):
        e.wf.notes['ACTIVE'] = (name, active_root(ids['conductor'], quick_state=None,
                                                  state='[ap:STATE1]' if where == 'pointer' else None))
        e.wf.notes['STATE1'] = state
        e.wf.notes['children:ACTIVE'] = [] if where == 'pointer' else [{'id': 'STATE1', 'name': '[ap:STATE1] ⚙️ ConductorState · v3'}]
        rows = active_rows(t.plan(T0 + 16 * DAY, con=e.con, sources=e.sources, host=e.host,
                                       workflowy_factory=lambda: e.wf, pins=e.pins))
        assert rows[ids['old_worker']]['reason'] == "named by its program's state (root note or ConductorState)"
        assert rows[ids['finished']]['reason'] == "its socket is named by its program's state (root note or ConductorState)"
        assert rows[ids['old_conductor']]['eligible'] and rows[ids['author']]['eligible']


def test_prune_keeps_an_opencode_session_updated_between_its_final_verification_and_the_delete(trim_env, monkeypatch):
    """CF-01, as CF-04 corrects it (Ledger [ap:BTDR9K]): a message that lands after History's final verification moves
    the session's time.updated; the re-read just before the native DELETE keeps the session. Base: deleted."""
    e = trim_env
    calls = fake_oc_delete(e, monkeypatch)
    verify, originals, armed, moved = h.verified, t._write_originals, [], []

    def written(con, settings, decision, removed, **kw):
        if OC in removed:
            armed.append(OC)
        return originals(con, settings, decision, removed, **kw)

    def verified(key, **kw):
        ok, reason = verify(key, **kw)
        if key == OC and ok and armed and not moved:   # the final gate passed: a message lands now
            next(i for i in e.sources.infos if i['id'] == SID)['time']['updated'] += 1
            moved.append(OC)
        return ok, reason

    monkeypatch.setattr(t, '_write_originals', written)
    monkeypatch.setattr(h, 'verified', verified)
    result = e.run()
    assert moved == [OC] and calls == [] and OC not in result['deleted'] and not result['failures']
    skipped, = [r for r in result['skipped'] if r['key'] == OC]
    assert skipped['blocked_by'] == OC and 'updated since its final verification' in skipped['reason']
    assert e.con.execute('SELECT pruned_at FROM sessions WHERE key=?', (OC,)).fetchone()[0] is None
