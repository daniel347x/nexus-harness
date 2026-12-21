"""Checkpoint 7g tests for the rebuilt concrete history_trim planner, refusal doors and restorers."""
from __future__ import annotations

import copy
import fcntl
import hashlib
import io
import json
import os
from pathlib import Path
import tarfile
import uuid
import zlib

import pytest

import engine.room as room_module
import history_trim as H
import oc_client
import oc_history as history
import oc_history_settings


CREATED = 1700000000000  # 2023-11-14 UTC -> period 2023-11
PERIOD = '2023-11'


def _settings(tmp_path, **overrides):
    config = {
        'view_window_days': 7,
        'view_wide_window_days': 30,
        'retention_days': 1,
        'export_grain': 'month',
        'export_dir': str(tmp_path / 'exports'),
        'originals_dir': str(tmp_path / 'originals'),
        'archive_path': str(tmp_path / 'archive.sqlite3'),
        'library_dir': str(tmp_path / 'library'),
        'lock_dir': str(tmp_path / 'locks'),
        'measure_dir': str(tmp_path / 'measure'),
        'measure_keep': 30,
        'trim_plans_keep': 3,
        'seals_dock': '28738ef5-af91-48e5-a70c-8ac757727068',
    }
    config.update(overrides)
    path = tmp_path / 'session-history.json'
    path.write_text(json.dumps(config), encoding='utf-8')
    return oc_history_settings.load(path=path)


def _insert_session(con, key, backend, sid, *, created_at=CREATED, parent_key=None,
                    pruned_at=None, restored_at=None, program_core=None, role=None,
                    socket=None, kind='session'):
    raw = b'[]'
    compressed = zlib.compress(raw, 6)
    body_sha256 = hashlib.sha256(raw).hexdigest()
    unit_key = 'session:' + key
    con.execute('''INSERT INTO sessions (
        key, unit_key, backend, id, native_uuid, program_core, parent_key, kind, title,
        created_at, last_at, models_json, levels_json, turns, turn_facts_json,
        source_json, raw_bytes, witness, body_sha256, body_bytes, archived_at,
        pruned_at, restored_at, archive_version, is_subagent, agent_id, role, socket, cwd
        ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)''', (
        key, unit_key, backend, sid, sid, program_core, parent_key, kind, key,
        created_at, created_at, '[]', '[]', 0, '{}', '{}', 0,
        json.dumps({'kind': 'fixture'}), body_sha256, len(compressed), created_at,
        pruned_at, restored_at, history.ARCHIVE_VERSION, 1 if kind == 'subagent' else 0,
        None, role, socket, None))
    con.execute('INSERT INTO bodies (key, codec, body) VALUES (?,?,?)', (key, 'zlib-json', compressed))
    history.refresh_unit(con, unit_key)


def _write_original(path, *, backend, key, ident, members, version=1, witnesses=None):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    manifest = {
        'format': 'session-history-original',
        'format_version': version,
        'key': key,
        'backend': backend,
        'id': ident,
        'witnesses': witnesses if witnesses is not None else {key: {'kind': 'fixture'}},
        'files': [{'name': name, 'bytes': len(data), 'sha256': hashlib.sha256(data).hexdigest()}
                  for name, data in members.items()],
    }
    entries = [('manifest.json', json.dumps(manifest).encode('utf-8'), 1)]
    entries += [(name, data, 1) for name, data in members.items()]
    with tarfile.open(path, 'w:gz') as tar:
        for name, data, mtime in entries:
            info = tarfile.TarInfo(name)
            info.size = len(data)
            info.mtime = mtime
            info.mode = 0o600
            tar.addfile(info, io.BytesIO(data))
    return path


def _uuid(n):
    return str(uuid.UUID(int=n))


def _claude_original(settings, n, *, transcript=b'{"type":"user","n":1}\n', with_run=False,
                     child_transcript=None):
    ident = 'cc-' + _uuid(n)
    key = 'claude:' + ident
    path = history.original_path(settings, {'key': key, 'created_at': CREATED})
    record = {'native_uuid': _uuid(n), 'execution_id': ident, 'generation': 1, 'cwd': '/old/cwd'}
    witnesses = {key: {'kind': 'claude-transcript', 'mtime_ns': 1700000000123456789}}
    members = {
        'host-record.json': json.dumps(record).encode('utf-8'),
        'projects/slug/' + _uuid(n) + '.jsonl': transcript,
    }
    if child_transcript is not None:
        child_key = key + '/agent-sub1'
        witnesses[child_key] = {'kind': 'claude-transcript', 'mtime_ns': 1700000000223456789}
        members['projects/slug/' + _uuid(n) + '/subagents/agent-sub1.jsonl'] = child_transcript
    if with_run:
        members['run/' + _uuid(n) + '/g000001/prompt.md'] = b'prompt'
    _write_original(path, backend='claude', key=key, ident=ident, members=members, witnesses=witnesses)
    return key, ident, record, path


def _opencode_original(settings, sid, *, parent_id=None, messages=None, directory='/synthetic'):
    key = 'opencode:' + sid
    path = history.original_path(settings, {'key': key, 'created_at': CREATED})
    info = {'id': sid, 'location': {'directory': directory},
            'time': {'created': 1, 'updated': 2}}
    if parent_id is not None:
        info['parentID'] = parent_id
    if messages is None:
        messages = [{'id': 'msg-1', 'type': 'user', 'text': 'hello'}]
    members = {
        'session.json': json.dumps(info).encode('utf-8'),
        'messages.json': json.dumps(messages).encode('utf-8'),
    }
    _write_original(path, backend='opencode', key=key, ident=sid, members=members,
                    witnesses={key: {'kind': 'opencode-session'}})
    return key, path, info, messages


def _antigravity_original(settings, n, *, with_run=True):
    host_uuid = _uuid(n)
    ident = 'agy-' + host_uuid
    key = 'antigravity:' + ident
    native_id = _uuid(n + 1000)
    path = history.original_path(settings, {'key': key, 'created_at': CREATED})
    record = {'execution_id': ident, 'host_uuid': host_uuid, 'native_session_id': native_id,
              'run_dir': '/old/run/' + host_uuid + '/g000001', 'cwd': '/old/neon',
              'labels': {}}
    members = {
        'agy-meta.json': json.dumps(record).encode('utf-8'),
        'native-index.json': b'{"index": true}',
        'agy-records.json': b'[]',
        'native/brain/' + native_id + '/note.txt': b'brain-bytes',
        'native/conversations/' + native_id + '.db': b'db-bytes',
        'native/annotations/' + native_id + '.pbtxt': b'annotation-bytes',
    }
    if with_run:
        members['run/' + host_uuid + '/g000001/prompt.md'] = b'neon-prompt'
    _write_original(path, backend='antigravity', key=key, ident=ident, members=members,
                    version=2, witnesses={key: {'kind': 'neon-execution'}})
    return key, ident, host_uuid, native_id, record, path


class FakeRoom:
    """Injected Room collaborator returning trim_facts and marks answers exactly as a Room would."""

    def __init__(self, facts_by_id, marks_pages=None):
        self.facts_by_id = dict(facts_by_id)
        self.marks_pages = dict(marks_pages or {})
        self.trim_calls = []
        self.marks_calls = []

    def trim_facts(self, sid):
        self.trim_calls.append(sid)
        answer = self.facts_by_id.get(sid)
        if answer is None:
            return {'ok': False, 'code': 'not_found', 'message': 'session not found: ' + sid,
                    'error': {'code': 'not_found', 'message': 'session not found: ' + sid},
                    'data': None}
        if isinstance(answer, Exception):
            raise answer
        return copy.deepcopy(answer)

    def marks(self, *, kind=None, subject=None, limit=20, cursor=None):
        self.marks_calls.append((kind, subject, cursor))
        pages = self.marks_pages.get((kind, subject))
        if isinstance(pages, Exception):
            raise pages
        if pages is None:
            pages = []
        if isinstance(pages, dict):
            return pages
        index = 0 if cursor is None else int(cursor)
        if index >= len(pages):
            return {'ok': True, 'items': [], 'has_more': False, 'next_cursor': None, 'error': None}
        return copy.deepcopy(pages[index])


def _facts(**changes):
    data = {
        'id': 'ses-default',
        'holds_seat': False,
        'live_state': 'stopped',
        'last_activity_at': 10.0,
        'process': 'gone',
        'has_waiting_ring': False,
        'has_active_messages': False,
        'owes_work': False,
        'stop_kind': None,
        'program_scope': ('program', '[ap:PROG01]'),
        'program_lifecycle': 'sealed',
        'transcript_path': None,
        'marks': [],
    }
    data.update(changes)
    return {'ok': True, 'data': data}


class FakeHost:
    def __init__(self, state_root=None, error=None):
        self.state_root = state_root
        self.error = error
        self.calls = []

    def call(self, method, **params):
        self.calls.append((method, params))
        if self.error is not None:
            raise self.error
        if method == 'health':
            return {'state_root': str(self.state_root)}
        raise AssertionError('unexpected host verb: ' + method)


class FakeRoomSession:
    def __init__(self, answer=None, error=None):
        self.answer = answer
        self.error = error
        self.calls = []

    def session(self, sid, **kwargs):
        self.calls.append((sid, kwargs))
        if self.error is not None:
            raise self.error
        return copy.deepcopy(self.answer)


class FakeOpenCodeSources:
    """Injected OpenCode HTTP collaborator holding a tiny in-memory server."""

    def __init__(self, projects, sessions=None, messages=None):
        self.projects = Path(projects)
        self.sessions = dict(sessions or {})
        self.messages = dict(messages or {})
        self.session_calls = []
        self.message_calls = []

    def opencode_session(self, sid):
        self.session_calls.append(sid)
        value = self.sessions.get(sid)
        if isinstance(value, Exception):
            raise value
        if value is None:
            raise oc_client.OpenCodeError(404, 'NotFound', 'no session ' + sid)
        return copy.deepcopy(value)

    def opencode_messages(self, sid):
        self.message_calls.append(sid)
        value = self.messages.get(sid)
        if isinstance(value, Exception):
            raise value
        if value is None:
            raise oc_client.OpenCodeError(404, 'NotFound', 'no messages ' + sid)
        return copy.deepcopy(value)


# --------------------------------------------------------------------- locked ids (packet line 311)


def test_clause5_three_program_answers_bare_none_holds(tmp_path):
    settings = _settings(tmp_path)
    projects = tmp_path / 'projects'
    con = history.open_archive(settings.archive_path)
    try:
        cases = [
            ('ses_aaa', 'opencode:ses_aaa', _facts(program_scope=('program', '[ap:PROG01]'),
                                                    program_lifecycle='sealed'), '[ap:WRONG1]'),
            ('ses_bbb', 'opencode:ses_bbb', _facts(program_scope=('program', '[ap:PROG02]'),
                                                    program_lifecycle='open', stop_kind='done',
                                                    owes_work=False), None),
            ('ses_ccc', 'opencode:ses_ccc', _facts(program_scope=('program', '[ap:PROG02]'),
                                                    program_lifecycle='open', stop_kind='done',
                                                    owes_work=True), None),
            ('ses_ddd', 'opencode:ses_ddd', _facts(program_scope=('program', '[ap:PROG02]'),
                                                    program_lifecycle='open', stop_kind='done',
                                                    owes_work=None), None),
            ('ses_eee', 'opencode:ses_eee', _facts(program_scope=('program', '[ap:PROG02]'),
                                                    program_lifecycle='open', stop_kind=None,
                                                    owes_work=False), None),
            ('ses_fff', 'opencode:ses_fff', _facts(program_scope=('not_recorded', None),
                                                    program_lifecycle='not_recorded'), None),
            ('ses_ggg', 'opencode:ses_ggg', _facts(program_scope=None, program_lifecycle=None), None),
            ('ses_hhh', 'opencode:ses_hhh', _facts(), None),
            ('ses_iii', 'opencode:ses_iii', _facts(program_scope=('freestanding', None),
                                                    program_lifecycle=None), None),
            ('ses_jjj', 'opencode:ses_jjj', _facts(program_scope=('program', '[ap:PROG03]'),
                                                    program_lifecycle='not_recorded'), None),
            ('ses_kkk', 'opencode:ses_kkk', _facts(marks=[{'id': 1, 'kind': 'keep',
                                                            'subject': 'session:ses_kkk'}]), None),
            ('ses_lll', 'opencode:ses_lll', _facts(program_scope=('program', '[ap:PROG04]'),
                                                    program_lifecycle='sealed'), None),
        ]
        facts_by_id = {}
        for index, (sid, key, answer, attribution) in enumerate(cases):
            _insert_session(con, key, 'opencode', sid, created_at=CREATED,
                            pruned_at=None, program_core=attribution or '[ap:OTHER1]',
                            role='worker', socket='[ap:SOCK01]',
                            restored_at=12345 if sid == 'ses_aaa' else None)
            if sid == 'ses_hhh':
                del answer['data']['program_scope']
            facts_by_id[sid] = answer
        clean_star = [
            {'ok': True, 'items': [], 'has_more': True, 'next_cursor': '1', 'error': None},
            {'ok': True, 'items': [], 'has_more': False, 'next_cursor': None, 'error': None},
        ]
        clean_keep = [{'ok': True, 'items': [], 'has_more': False, 'next_cursor': None, 'error': None}]
        pages = {
            ('star', 'program:[ap:PROG01]'): clean_star,
            ('keep', 'program:[ap:PROG01]'): clean_keep,
            ('star', 'program:[ap:PROG04]'): [
                {'ok': True, 'items': [], 'has_more': True, 'next_cursor': '1', 'error': None},
                {'ok': True, 'items': [{'id': 7, 'kind': 'star', 'subject': 'program:[ap:PROG04]'}],
                 'has_more': False, 'next_cursor': None, 'error': None}],
        }
        room = FakeRoom(facts_by_id, pages)
        sources = history.Sources(projects=projects)
        verified_keys = []

        def verify(key, **kwargs):
            verified_keys.append(key)
            return True, 'ok'

        report = H.plan(con=con, settings=settings, sources=sources, room=room, verified=verify,
                        opencode_sessions=lambda: [])
        assert 'trim_enabled' not in report
        by_key = {row['key']: row for row in report['sessions']}
        assert report['eligible'] == ['opencode:ses_aaa', 'opencode:ses_bbb', 'opencode:ses_iii']
        assert by_key['opencode:ses_aaa']['eligible'] is True
        assert by_key['opencode:ses_aaa']['program_scope'] == ['program', '[ap:PROG01]']
        assert by_key['opencode:ses_bbb']['eligible'] is True
        assert by_key['opencode:ses_iii']['eligible'] is True
        for held, rule in (('opencode:ses_ccc', 'program'), ('opencode:ses_ddd', 'program'),
                           ('opencode:ses_eee', 'program'), ('opencode:ses_fff', 'program'),
                           ('opencode:ses_ggg', 'program'), ('opencode:ses_hhh', 'program'),
                           ('opencode:ses_jjj', 'program'), ('opencode:ses_kkk', 'marked'),
                           ('opencode:ses_lll', 'marked')):
            assert by_key[held]['eligible'] is False, held
            assert by_key[held]['rule'] == rule, held
        assert 'owes work' in by_key['opencode:ses_ccc']['reason']
        assert 'owes_work is not known' in by_key['opencode:ses_ddd']['reason']
        assert 'stop_kind' in by_key['opencode:ses_eee']['reason']
        assert 'not recorded' in by_key['opencode:ses_fff']['reason']
        assert 'session is kept' in by_key['opencode:ses_kkk']['reason']
        assert 'program is starred' in by_key['opencode:ses_lll']['reason']
        # Program groups follow Room facts, never archive attribution columns.
        groups = {group['handle']: group for group in report['programs']}
        assert '[ap:WRONG1]' not in groups
        assert [row['key'] for row in groups['[ap:PROG01]']['sessions']] == [
            'opencode:ses_aaa', 'opencode:ses_kkk']
        assert [row['key'] for row in groups['[ap:PROG02]']['sessions']] == [
            'opencode:ses_bbb', 'opencode:ses_ccc', 'opencode:ses_ddd', 'opencode:ses_eee']
        assert [row['key'] for row in report['freestanding']] == ['opencode:ses_iii']
        assert sorted(row['key'] for row in report['not_recorded']) == [
            'opencode:ses_fff', 'opencode:ses_ggg', 'opencode:ses_hhh']
        # Candidate enumeration read only History key/backend/id/restored_at and asked trim_facts per id.
        assert sorted(room.trim_calls) == sorted(sid for sid, _, _, _ in cases)
        assert {'opencode:ses_aaa', 'opencode:ses_bbb'} <= set(verified_keys)
        # Program marks paged to completion; every call used the exact Room program handle.
        assert ('star', 'program:[ap:PROG01]', None) in room.marks_calls
        assert ('star', 'program:[ap:PROG01]', '1') in room.marks_calls
        assert ('keep', 'program:[ap:PROG01]', None) in room.marks_calls
        assert ('star', 'program:[ap:PROG04]', None) in room.marks_calls
        assert ('star', 'program:[ap:PROG04]', '1') in room.marks_calls
        assert all(subject.startswith('program:[ap:') for _, subject, _ in room.marks_calls)

        automatic = H.plan(con=con, settings=settings, sources=sources, room=room, verified=verify,
                           automatic=True, opencode_sessions=lambda: [])
        auto_rows = {row['key']: row for row in automatic['sessions']}
        assert auto_rows['opencode:ses_aaa']['eligible'] is False
        assert auto_rows['opencode:ses_aaa']['rule'] == 'restored_by_hand'
        # Clause 8 only holds automatic runs; a non-restored sealed candidate still qualifies.
        assert 'opencode:ses_bbb' in automatic['eligible']
    finally:
        con.close()


def test_no_active_session_references_uses_trim_facts(tmp_path, monkeypatch):
    source = Path(H.__file__).read_text(encoding='utf-8')
    assert 'active_session_references' not in source
    assert 'trim_facts' in source
    assert not hasattr(H, '_active_session_references')
    settings = _settings(tmp_path)
    projects = tmp_path / 'projects'
    con = history.open_archive(settings.archive_path)
    try:
        _insert_session(con, 'opencode:ses_one', 'opencode', 'ses_one', created_at=CREATED)
        _insert_session(con, 'opencode:ses_two', 'opencode', 'ses_two', created_at=CREATED)
        room = FakeRoom({
            'ses_one': _facts(program_scope=('program', '[ap:PROG01]'), program_lifecycle='sealed'),
            'ses_two': RuntimeError('engine store unreadable'),
        })
        report = H.plan(con=con, settings=settings, sources=history.Sources(projects=projects),
                        room=room, verified=lambda key, **kwargs: (True, 'ok'),
                        opencode_sessions=lambda: [])
        by_key = {row['key']: row for row in report['sessions']}
        assert room.trim_calls == ['ses_one', 'ses_two']
        assert by_key['opencode:ses_one']['eligible'] is False
        assert by_key['opencode:ses_one']['rule'] == 'room_unavailable'
        assert by_key['opencode:ses_two']['eligible'] is False
        assert by_key['opencode:ses_two']['rule'] == 'room_error'
        assert any(failure.get('source') == 'room' and failure.get('key') == 'opencode:ses_two'
                   for failure in report['failures'])
        # Unknown program mark state holds.
        room_marks = FakeRoom(
            {'ses_one': _facts(program_scope=('program', '[ap:PROG01]'), program_lifecycle='sealed')},
            {('star', 'program:[ap:PROG01]'): {'ok': False, 'code': 'unknown_coverage',
                                               'message': 'mark_marks absent',
                                               'error': {'code': 'unknown_coverage',
                                                         'message': 'mark_marks absent'}}})
        report = H.plan(con=con, settings=settings, sources=history.Sources(projects=projects),
                        room=room_marks, verified=lambda key, **kwargs: (True, 'ok'),
                        opencode_sessions=lambda: [])
        seen = {row['key']: row for row in report['sessions']}
        assert seen['opencode:ses_one']['eligible'] is False
        assert seen['opencode:ses_one']['rule'] == 'marked'
        assert 'not known' in seen['opencode:ses_one']['reason']
        # A complete-plan Room failure holds every row and coerces no empty answer.
        def failing_open(cls, path=None):
            raise RuntimeError('engine store unreadable')

        monkeypatch.setattr(room_module.Room, 'open', classmethod(failing_open))
        broken = H.plan(con=con, settings=settings, sources=history.Sources(projects=projects),
                        verified=lambda key, **kwargs: (True, 'ok'), opencode_sessions=lambda: [])
        assert broken['eligible'] == []
        assert all(row['rule'] == 'room_unavailable' for row in broken['sessions'])
        assert len(broken['sessions']) == 2
        assert any(failure.get('source') == 'room' for failure in broken['failures'])
    finally:
        con.close()


def test_native_claude_children_verify_under_the_recorded_parent_without_inventing_room_rows(tmp_path):
    settings = _settings(tmp_path)
    projects = tmp_path / 'projects'
    transcript = projects / 'project' / (_uuid(400) + '.jsonl')
    transcript.parent.mkdir(parents=True)
    transcript.write_bytes(b'{}\n')
    child_path = transcript.with_suffix('') / 'subagents/agent-native.jsonl'
    child_path.parent.mkdir(parents=True)
    child_path.write_bytes(b'{}\n')
    sid = 'cc-' + _uuid(400)
    key, child_key = 'claude:' + sid, 'claude:' + sid + '/agent-native'
    con = history.open_archive(settings.archive_path)
    try:
        _insert_session(con, key, 'claude', sid)
        _insert_session(con, child_key, 'claude', sid + '/agent-native', parent_key=key,
                        kind='subagent', restored_at=None)
        room = FakeRoom({sid: _facts(transcript_path=str(transcript))})
        verified_keys = []

        def verify(target, **kwargs):
            verified_keys.append(target)
            return True, 'ok'

        report = H.plan(con=con, settings=settings, room=room,
                        sources=history.Sources(projects=projects),
                        verified=verify, opencode_sessions=lambda: [])
        assert report['eligible'] == [key]
        assert room.trim_calls == [sid]
        assert verified_keys == [key, child_key]
        con.execute('UPDATE sessions SET restored_at=1 WHERE key=?', (child_key,))
        automatic = H.plan(con=con, settings=settings, room=room,
                            sources=history.Sources(projects=projects),
                            verified=verify, opencode_sessions=lambda: [], automatic=True)
        assert automatic['eligible'] == []
        assert automatic['sessions'][0]['rule'] == 'restored_by_hand'
    finally:
        con.close()


@pytest.mark.parametrize('changes', [
    {'holds_seat': True}, {'holds_seat': None}, {'live_state': 'running'},
    {'live_state': None}, {'process': 'alive'}, {'process': 'not known'},
    {'has_waiting_ring': True}, {'has_waiting_ring': None}, {'marks': None},
])
def test_unknown_or_holding_facts_cannot_become_eligible(tmp_path, changes):
    settings = _settings(tmp_path)
    projects = tmp_path / 'projects'
    projects.mkdir()
    con = history.open_archive(settings.archive_path)
    try:
        _insert_session(con, 'opencode:ses_held', 'opencode', 'ses_held')
        room = FakeRoom({'ses_held': _facts(**changes)})
        report = H.plan(con=con, settings=settings, room=room,
                        sources=history.Sources(projects=projects),
                        verified=lambda key, **kwargs: (True, 'ok'), opencode_sessions=lambda: [])
        assert report['eligible'] == []
        assert report['sessions'][0]['eligible'] is False
    finally:
        con.close()


def test_antigravity_purge_only_writes_no_original_and_waits_for_unit7_reduced_history_fact(tmp_path):
    source = Path(H.__file__).read_text(encoding='utf-8')
    assert '_write_originals' not in source
    assert 'antigravity-agy-' not in source
    assert 'trim_pending_design_rev' not in source
    settings = _settings(tmp_path)
    projects = tmp_path / 'projects'
    con = history.open_archive(settings.archive_path)
    try:
        ident = 'agy-' + _uuid(7)
        key = 'antigravity:' + ident
        _insert_session(con, key, 'antigravity', ident, created_at=CREATED, pruned_at=None)
        room = FakeRoom({ident: _facts(program_scope=('program', '[ap:PROGRAM1]'),
                                       program_lifecycle='sealed', transcript_path=None)})
        verdict = {'answer': (False, 'body-missing')}
        verified_keys = []

        def verify(k, **kwargs):
            verified_keys.append(k)
            return verdict['answer']

        kwargs = dict(con=con, settings=settings, sources=history.Sources(projects=projects),
                      room=room, verified=verify, opencode_sessions=lambda: [])
        held_plan = H.plan(**kwargs)
        held = {row['key']: row for row in held_plan['sessions']}[key]
        assert verified_keys == [key]
        assert held['eligible'] is False
        assert held['rule'] == 'history_unverified'
        assert 'body-missing' in held['reason']
        # Once Unit 7's reduced-History verification answers, the read-only plan may admit it.
        verdict['answer'] = (True, 'ok')
        admitted_plan = H.plan(**kwargs)
        admitted = {row['key']: row for row in admitted_plan['sessions']}[key]
        assert admitted['eligible'] is True
        assert admitted_plan['eligible'] == [key]
        # Nothing writes a raw Antigravity original: no original exists now or after a live F2 sweep.
        originals = Path(settings.originals_dir)
        assert not originals.exists() or not any(originals.rglob('*'))
        from engine.mark import schema as mark_schema
        from engine.purge import ensure as ensure_purge
        from engine.room import Room as RealRoom
        from engine.state import schema as state_schema
        from engine.store import Store

        store = Store.memory()
        try:
            state_schema.ensure(store)
            mark_schema.ensure(store)
            ensure_purge(store)
            with store.write(('purge', 'state')) as tx:
                tx.execute(
                    "INSERT INTO sessions ("
                    "id, engine, role, generation, holds_seat, covered_seq, started_at, "
                    "live_state, program_kind, engine_session_id, transcript_path, "
                    "boot_id, drained_generation, close_on_done, last_activity_at"
                    ") VALUES (?, 'antigravity', 'worker', 1, 0, 0, 100.0, 'stopped', 'freestanding', NULL, NULL, 'prior-boot', 1, 0, 100.0)",
                    (ident,),
                )
                tx.execute(
                    "INSERT INTO sessions ("
                    "id, engine, role, generation, holds_seat, covered_seq, started_at, close_on_done"
                    ") VALUES ('ses_wo2_trim_caller', 'opencode', 'worker', 1, 0, 0, 100.0, 0)"
                )
                tx.execute(
                    "INSERT INTO purges (target, engine, engine_session_id, state, plan_count) "
                    "VALUES (?, 'antigravity', NULL, 'pending', 0)",
                    (ident,),
                )
            real_room = RealRoom.over(store)
            live = H.run(
                con=con, settings=settings, dry_run=False, print_report=False,
                room=real_room, store=store, env={'OPENCODE_SESSION_ID': 'ses_wo2_trim_caller'},
            )
            assert live['deleted'] == []
            assert live['originals'] == []
            assert ('agy-' + _uuid(7), 'engine_session_id_not_recorded') in live['waiting']
            single = H.trim_one(key, con=con, settings=settings, dry_run=False, print_report=False,
                                room=real_room, store=store)
            assert single['deleted'] == []
            assert single['purge']['reason'] == 'engine_session_id_not_recorded'
            assert not originals.exists() or not any(originals.rglob('antigravity-agy-*.tar.gz'))
        finally:
            store.close()
        row = con.execute('SELECT pruned_at, restored_at FROM sessions WHERE key=?', (key,)).fetchone()
        assert row['pruned_at'] is None and row['restored_at'] is None
    finally:
        con.close()


def test_trim_and_restore_use_os_flock_with_zero_sleep_polls(tmp_path):
    source = Path(H.__file__).read_text(encoding='utf-8')
    assert 'time.sleep' not in source
    assert 'monotonic' not in source
    assert 'wait_seconds' not in source
    assert 'HISTORY_LOCK_WAIT_SECONDS' not in source
    assert '_history_file_lock' not in source
    assert 'blocking=False' in source
    assert 'history_lock' in source and 'history_session_locks' in source
    settings = _settings(tmp_path)
    projects = tmp_path / 'projects'
    con = history.open_archive(settings.archive_path)
    try:
        key, ident, record, path = _claude_original(settings, 21)
        _insert_session(con, key, 'claude', ident, created_at=CREATED, pruned_at=555)
        sources = history.Sources(projects=projects)
        target = projects / 'slug' / (_uuid(21) + '.jsonl')
        # Held unified history OS flock: restore raises HistoryBusy at once with zero effects.
        maintenance = Path(settings.lock_dir) / history.HISTORY_LOCK_NAME
        maintenance.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(maintenance, os.O_RDWR | os.O_CREAT, 0o600)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            with pytest.raises(history.HistoryBusy):
                H.restore(key, con=con, settings=settings, sources=sources, host=None)
            with pytest.raises(history.HistoryBusy):
                H.restore(key, con=con, settings=settings, sources=sources, host=None)
        finally:
            os.close(fd)
        assert not target.exists()
        row = con.execute('SELECT pruned_at, restored_at FROM sessions WHERE key=?', (key,)).fetchone()
        assert row['pruned_at'] == 555 and row['restored_at'] is None
        # Read-only trim planning needs no maintenance lock; live purge raises HistoryBusy at once.
        recorded_transcript = str(projects / 'slug' / (_uuid(21) + '.jsonl'))
        room = FakeRoom({ident: _facts(program_scope=('program', '[ap:PROG01]'), program_lifecycle='sealed',
                                       transcript_path=recorded_transcript)})
        from engine.store import Store
        busy_store = Store.memory()
        fd = os.open(maintenance, os.O_RDWR | os.O_CREAT, 0o600)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            dry = H.run(con=con, settings=settings, dry_run=True, print_report=False,
                        sources=sources, room=room, verified=lambda key, **kwargs: (True, 'ok'),
                        opencode_sessions=lambda: [])
            assert dry['plan']['eligible'] == [key]
            with pytest.raises(history.HistoryBusy):
                H.trim_one(key, settings=settings, dry_run=False, print_report=False, store=busy_store)
        finally:
            os.close(fd)
            busy_store.close()
        # Held per-session OS flock: restore raises HistoryBusy at once with zero effects.
        session_lock = Path(settings.lock_dir) / 'history-sessions' / (
            hashlib.sha256(key.encode('utf-8')).hexdigest() + '.lock')
        session_lock.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(session_lock, os.O_RDWR | os.O_CREAT, 0o600)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            with pytest.raises(history.HistoryBusy):
                H.restore(key, con=con, settings=settings, sources=sources, host=None)
        finally:
            os.close(fd)
        assert not target.exists()
        row = con.execute('SELECT pruned_at, restored_at FROM sessions WHERE key=?', (key,)).fetchone()
        assert row['pruned_at'] == 555 and row['restored_at'] is None
    finally:
        con.close()


def test_restore_precutover_antigravity_original_files_only_and_refuses_postcutover_antigravity_not_archived(tmp_path):
    settings = _settings(tmp_path)
    projects = tmp_path / 'projects'
    antigravity_root = tmp_path / 'antigravity-native'
    host_state = tmp_path / 'host-state'
    con = history.open_archive(settings.archive_path)
    try:
        key, ident, host_uuid, native_id, record, path = _antigravity_original(settings, 31, with_run=True)
        _insert_session(con, key, 'antigravity', ident, created_at=CREATED, pruned_at=555)
        room = FakeRoomSession({'ok': True, 'data': {'id': ident, 'live_state': 'stopped'}})
        host = FakeHost(state_root=host_state)
        sources = history.Sources(projects=projects)
        result = H.restore(key, con=con, settings=settings, sources=sources, host=host, room=room,
                           antigravity_root=antigravity_root)
        item = result['conversations'][0]
        assert item['outcome'] == 'restored', item
        assert item['resumability'] == 'readable, not resumable'
        assert room.calls == [(ident, {})]
        assert host.calls == [('health', {'wait': True})]
        # Only run/ and native/ members are restored; metadata members are skipped.
        assert (host_state / 'antigravity' / host_uuid / 'g000001' / 'prompt.md').read_bytes() == b'neon-prompt'
        assert (antigravity_root / 'brain' / native_id / 'note.txt').read_bytes() == b'brain-bytes'
        assert (antigravity_root / 'conversations' / (native_id + '.db')).read_bytes() == b'db-bytes'
        assert (antigravity_root / 'annotations' / (native_id + '.pbtxt')).read_bytes() == b'annotation-bytes'
        for skipped in ('native-index.json', 'agy-records.json', 'agy-meta.json', 'manifest.json'):
            assert not (antigravity_root / skipped).exists()
            assert not (host_state / skipped).exists()
        # Neon execution restore returns [] so pruned_at stays set and restored_at stays null.
        assert result['history_cleared'] == []
        assert result['exports'] == {'exported': [], 'failures': []}
        row = con.execute('SELECT pruned_at, restored_at FROM sessions WHERE key=?', (key,)).fetchone()
        assert row['pruned_at'] == 555 and row['restored_at'] is None
        # The original archive remains readable offline.
        assert history.read_original(path)['manifest']['key'] == key

        # An original without run members needs no Host.health call at all.
        key2, ident2, host_uuid2, native_id2, _, _ = _antigravity_original(settings, 32, with_run=False)
        _insert_session(con, key2, 'antigravity', ident2, created_at=CREATED, pruned_at=556)
        room2 = FakeRoomSession({'ok': True, 'data': {'id': ident2, 'live_state': 'stopped'}})
        host2 = FakeHost(state_root=host_state)
        result2 = H.restore(key2, con=con, settings=settings, sources=sources, host=host2, room=room2,
                            antigravity_root=antigravity_root)
        assert result2['conversations'][0]['outcome'] == 'restored'
        assert host2.calls == []
        assert (antigravity_root / 'brain' / native_id2 / 'note.txt').read_bytes() == b'brain-bytes'
        # Open or unknown Room answers hold with zero writes.
        key3, ident3, _, native_id3, _, _ = _antigravity_original(settings, 33, with_run=False)
        _insert_session(con, key3, 'antigravity', ident3, created_at=CREATED, pruned_at=557)
        open_room = FakeRoomSession({'ok': True, 'data': {'id': ident3, 'live_state': 'running'}})
        held = H.restore(key3, con=con, settings=settings, sources=sources, host=FakeHost(),
                         room=open_room, antigravity_root=antigravity_root)
        assert held['conversations'][0]['outcome'] == 'held'
        assert held['conversations'][0]['code'] == 'session_open'
        assert not (antigravity_root / 'brain' / native_id3).exists()
        unknown_room = FakeRoomSession({'ok': False, 'code': 'not_found',
                                        'error': {'code': 'not_found', 'message': 'session not found'}})
        held_unknown = H.restore(key3, con=con, settings=settings, sources=sources, host=FakeHost(),
                                 room=unknown_room, antigravity_root=antigravity_root)
        assert held_unknown['conversations'][0]['outcome'] == 'held'
        assert held_unknown['conversations'][0]['code'] == 'room_unknown'
        assert not (antigravity_root / 'brain' / native_id3).exists()
        row3 = con.execute('SELECT pruned_at, restored_at FROM sessions WHERE key=?', (key3,)).fetchone()
        assert row3['pruned_at'] == 557 and row3['restored_at'] is None

        # Post-cutover / absent original refuses antigravity_not_archived with zero host or Room verbs.
        key4 = 'antigravity:agy-' + _uuid(34)
        _insert_session(con, key4, 'antigravity', 'agy-' + _uuid(34), created_at=CREATED, pruned_at=558)
        untouched_host = FakeHost(error=AssertionError('zero host verbs'))
        untouched_room = FakeRoomSession(error=AssertionError('zero Room verbs'))
        refused = H.restore(key4, con=con, settings=settings, sources=sources, host=untouched_host,
                            room=untouched_room, antigravity_root=antigravity_root)
        refused_item = refused['conversations'][0]
        assert refused_item['outcome'] == 'refused'
        assert refused_item['code'] == 'antigravity_not_archived'
        assert 'oc.sh history show' not in refused_item['detail']
        assert 'oc.sh search' in refused_item['detail']
        assert untouched_host.calls == [] and untouched_room.calls == []
        assert not history.original_path(settings, {'key': key4, 'created_at': CREATED}).exists()
        row4 = con.execute('SELECT pruned_at, restored_at FROM sessions WHERE key=?', (key4,)).fetchone()
        assert row4['pruned_at'] == 558 and row4['restored_at'] is None
    finally:
        con.close()


# --------------------------------------------------------------------- focused restore cases


def test_antigravity_native_key_refuses_removed_with_zero_host_verbs_while_file_readable(tmp_path):
    settings = _settings(tmp_path)
    native_id = _uuid(41)
    key = 'antigravity-native:' + native_id
    path = Path(settings.originals_dir) / PERIOD / ('antigravity-native-' + native_id + '.tar.gz')
    _write_original(path, backend='antigravity-native', key=key, ident=native_id,
                    members={'native-index.json': b'{}',
                             'native/conversations/' + native_id + '.db': b'old-native-bytes'},
                    witnesses={})
    original = history.read_original(path)
    assert original['manifest']['backend'] == 'antigravity-native'
    assert original['members']['native/conversations/' + native_id + '.db'] == b'old-native-bytes'
    host = FakeHost(error=AssertionError('zero host verbs'))
    room = FakeRoomSession(error=AssertionError('zero Room verbs'))
    result = H.restore(key, settings=settings, host=host, room=room)
    item = result['conversations'][0]
    assert item['outcome'] == 'refused'
    assert item['code'] == 'antigravity_native_restore_removed'
    assert 'readable offline' in item['detail']
    assert host.calls == [] and room.calls == []
    assert path.exists()


def test_claude_restore_prefix_growth_conflict_and_no_replacement(tmp_path):
    settings = _settings(tmp_path)
    projects = tmp_path / 'projects'
    con = history.open_archive(settings.archive_path)
    try:
        # Prefix growth on a transcript counts as equal and leaves the grown file untouched.
        key, ident, record, path = _claude_original(settings, 51, transcript=b'{"type":"user","n":1}\n')
        _insert_session(con, key, 'claude', ident, created_at=CREATED, pruned_at=555)
        target = projects / 'slug' / (_uuid(51) + '.jsonl')
        target.parent.mkdir(parents=True, exist_ok=True)
        grown = b'{"type":"user","n":1}\n{"type":"assistant","n":2}\n'
        target.write_bytes(grown)
        inode_before = target.stat().st_ino
        host = FakeHost(error=AssertionError('no host call without run members'))
        result = H.restore(key, con=con, settings=settings,
                           sources=history.Sources(projects=projects), host=host)
        item = result['conversations'][0]
        assert item['outcome'] == 'restored', item
        assert item['files_written'] == []
        assert 'claude --resume ' + _uuid(51) + ' from /old/cwd' in item['detail']
        assert host.calls == []
        assert target.read_bytes() == grown
        assert target.stat().st_ino == inode_before
        assert result['history_cleared'] == [key]
        assert result['exports']['failures'] == []
        assert PERIOD in {image['period'] for image in result['exports']['exported']}
        row = con.execute('SELECT pruned_at, restored_at FROM sessions WHERE key=?', (key,)).fetchone()
        assert row['pruned_at'] is None and row['restored_at'] is not None
        # A differing transcript prefix conflicts with zero writes and pruned_at unchanged.
        key2, ident2, _, _ = _claude_original(settings, 52, transcript=b'{"type":"user","n":1}\n')
        _insert_session(con, key2, 'claude', ident2, created_at=CREATED, pruned_at=777)
        target2 = projects / 'slug' / (_uuid(52) + '.jsonl')
        altered = b'{"type":"user","n":999}\n'
        target2.write_bytes(altered)
        result2 = H.restore(key2, con=con, settings=settings,
                            sources=history.Sources(projects=projects), host=FakeHost())
        item2 = result2['conversations'][0]
        assert item2['outcome'] == 'conflict'
        assert 'existing target differs' in item2['detail']
        assert target2.read_bytes() == altered
        assert result2['history_cleared'] == []
        row2 = con.execute('SELECT pruned_at, restored_at FROM sessions WHERE key=?', (key2,)).fetchone()
        assert row2['pruned_at'] == 777 and row2['restored_at'] is None
        # No-replace primitive: exact bytes equal, transcript prefix growth equal, differing bytes conflict.
        existing = tmp_path / 'existing.bin'
        existing.write_bytes(b'old')
        assert H._restore_link_file(existing, b'new', 123, False) == 'conflict'
        assert existing.read_bytes() == b'old'
        assert H._restore_file_matches(existing, b'old', False) == 'equal'
        assert H._restore_file_matches(existing, b'ol', True) == 'equal'
        assert H._restore_file_matches(existing, b'ol', False) == 'conflict'
        fresh = tmp_path / 'fresh.bin'
        assert H._restore_link_file(fresh, b'payload', 123, False) == 'written'
        assert fresh.read_bytes() == b'payload'
    finally:
        con.close()


def test_claude_restore_host_health_only_for_run_members_and_marks_witness_keys(tmp_path):
    settings = _settings(tmp_path)
    projects = tmp_path / 'projects'
    host_state = tmp_path / 'host-state'
    con = history.open_archive(settings.archive_path)
    try:
        key, ident, record, path = _claude_original(
            settings, 61, transcript=b'main transcript\n', with_run=True,
            child_transcript=b'subagent transcript\n')
        _insert_session(con, key, 'claude', ident, created_at=CREATED, pruned_at=801)
        child_key = key + '/agent-sub1'
        _insert_session(con, child_key, 'claude', ident + '/agent-sub1', created_at=CREATED,
                        parent_key=key, pruned_at=802, kind='subagent')
        host = FakeHost(state_root=host_state)
        result = H.restore(key, con=con, settings=settings,
                           sources=history.Sources(projects=projects), host=host)
        item = result['conversations'][0]
        assert item['outcome'] == 'restored', item
        assert host.calls == [('health', {'wait': True})]
        assert (projects / 'slug' / (_uuid(61) + '.jsonl')).read_bytes() == b'main transcript\n'
        subagent_target = projects / 'slug' / _uuid(61) / 'subagents' / 'agent-sub1.jsonl'
        assert subagent_target.read_bytes() == b'subagent transcript\n'
        run_target = host_state / _uuid(61) / 'g000001' / 'prompt.md'
        assert run_target.read_bytes() == b'prompt'
        assert not (host_state / 'host-record.json').exists()
        assert sorted(result['history_cleared']) == sorted([key, child_key])
        rows = {row['key']: row for row in con.execute(
            'SELECT key, pruned_at, restored_at FROM sessions')}
        assert rows[key]['pruned_at'] is None and rows[key]['restored_at'] is not None
        assert rows[child_key]['pruned_at'] is None and rows[child_key]['restored_at'] is not None
        # Unreachable Host.health for an original with run members fails before any write.
        key2, ident2, _, _ = _claude_original(settings, 62, with_run=True)
        _insert_session(con, key2, 'claude', ident2, created_at=CREATED, pruned_at=803)
        broken = H.restore(key2, con=con, settings=settings,
                           sources=history.Sources(projects=projects),
                           host=FakeHost(error=RuntimeError('host unreachable')))
        assert broken['conversations'][0]['outcome'] == 'failed'
        assert 'host unreachable' in broken['conversations'][0]['detail']
        assert not (projects / 'slug' / (_uuid(62) + '.jsonl')).exists()
        assert not (host_state / _uuid(62)).exists()
        row2 = con.execute('SELECT pruned_at, restored_at FROM sessions WHERE key=?', (key2,)).fetchone()
        assert row2['pruned_at'] == 803 and row2['restored_at'] is None
    finally:
        con.close()


def test_claude_restore_heals_interrupted_restoration_on_retry(tmp_path):
    settings = _settings(tmp_path)
    projects = tmp_path / 'projects'
    con = history.open_archive(settings.archive_path)
    try:
        key, ident, _, path = _claude_original(settings, 71, transcript=b'restored transcript\n')
        _insert_session(con, key, 'claude', ident, created_at=CREATED, pruned_at=901)
        target = projects / 'slug' / (_uuid(71) + '.jsonl')
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(b'restored transcript\n')  # crashed after links, before _mark_restored
        first = H.restore(key, con=con, settings=settings,
                          sources=history.Sources(projects=projects), host=FakeHost())
        assert first['conversations'][0]['outcome'] == 'restored'
        assert first['history_cleared'] == [key]
        row = con.execute('SELECT pruned_at, restored_at FROM sessions WHERE key=?', (key,)).fetchone()
        assert row['pruned_at'] is None and row['restored_at'] is not None
        # Interrupted after _mark_restored but before export publication: the retry heals the image.
        for image in Path(settings.export_dir).glob('session-history-*.jsonl.gz'):
            image.unlink()
        second = H.restore(key, con=con, settings=settings,
                           sources=history.Sources(projects=projects), host=FakeHost())
        assert second['history_cleared'] == []
        assert second['exports']['failures'] == []
        assert PERIOD in {image['period'] for image in second['exports']['exported']}
        assert second['conversations'][0]['outcome'] == 'restored'
        # A completed re-run with a current image stays already-restored.
        third = H.restore(key, con=con, settings=settings,
                          sources=history.Sources(projects=projects), host=FakeHost())
        assert third['conversations'][0]['outcome'] == 'already-restored'
    finally:
        con.close()


def test_opencode_restore_parent_first_404_import_and_export(tmp_path):
    settings = _settings(tmp_path)
    con = history.open_archive(settings.archive_path)
    try:
        a_key, _, a_info, a_messages = _opencode_original(settings, 'ses_aaa')
        b_key, _, b_info, b_messages = _opencode_original(settings, 'ses_bbb', parent_id='ses_aaa')
        c_key, _, c_info, c_messages = _opencode_original(settings, 'ses_ccc', parent_id='ses_bbb')
        _insert_session(con, a_key, 'opencode', 'ses_aaa', created_at=CREATED, pruned_at=101)
        _insert_session(con, b_key, 'opencode', 'ses_bbb', created_at=CREATED,
                        parent_key=a_key, pruned_at=102)
        _insert_session(con, c_key, 'opencode', 'ses_ccc', created_at=CREATED,
                        parent_key=b_key, pruned_at=103)
        server = FakeOpenCodeSources(tmp_path / 'projects')
        imported = []

        def importer(info, messages, directory):
            imported.append(info['id'])
            server.sessions[info['id']] = copy.deepcopy(info)
            server.messages[info['id']] = copy.deepcopy(messages)
            return 200, {'ok': True}

        result = H.restore(b_key, con=con, settings=settings, sources=server, import_session=importer)
        assert imported == ['ses_aaa', 'ses_bbb', 'ses_ccc']
        assert [item['key'] for item in result['conversations']] == [a_key, b_key, c_key]
        assert all(item['outcome'] == 'restored' for item in result['conversations'])
        rows = {row['key']: row for row in con.execute(
            'SELECT key, pruned_at, restored_at FROM sessions')}
        assert all(rows[key]['pruned_at'] is None and rows[key]['restored_at'] is not None
                   for key in (a_key, b_key, c_key))
        assert result['exports']['failures'] == []
        assert PERIOD in {image['period'] for image in result['exports']['exported']}
        assert server.sessions['ses_aaa'] == a_info
        assert server.messages['ses_ccc'] == c_messages
        assert b_key in result['history_cleared'] or a_key in result['history_cleared']
    finally:
        con.close()


def test_opencode_restore_409_verifies_winner_without_overwrite_and_import_failure_halts(tmp_path):
    settings = _settings(tmp_path)
    con = history.open_archive(settings.archive_path)
    try:
        d_key, _, d_info, d_messages = _opencode_original(settings, 'ses_ddd')
        _insert_session(con, d_key, 'opencode', 'ses_ddd', created_at=CREATED, pruned_at=201)
        server = FakeOpenCodeSources(tmp_path / 'projects')
        imported = []

        def winner_409(info, messages, directory):
            imported.append(info['id'])
            server.sessions[info['id']] = copy.deepcopy(info)
            server.messages[info['id']] = copy.deepcopy(messages)
            return 409, {'error': 'already exists'}

        winner = H.restore(d_key, con=con, settings=settings, sources=server, import_session=winner_409)
        assert imported == ['ses_ddd']
        assert winner['conversations'][0]['outcome'] == 'restored'  # mark healed from already-restored
        assert server.sessions['ses_ddd'] == d_info
        assert server.messages['ses_ddd'] == d_messages
        # Server already holds a differing conversation: no overwrite, conflict, pruned_at unchanged.
        e_key, _, e_info, _ = _opencode_original(settings, 'ses_eee')
        _insert_session(con, e_key, 'opencode', 'ses_eee', created_at=CREATED, pruned_at=202)
        differing = copy.deepcopy(e_info)
        differing['title'] = 'winner title'
        server.sessions['ses_eee'] = differing
        server.messages['ses_eee'] = [{'id': 'msg-1', 'type': 'user', 'text': 'changed text'}]
        calls = []

        def should_not_import(info, messages, directory):
            calls.append(info['id'])
            raise AssertionError('must not import when the live session exists')

        conflict = H.restore(e_key, con=con, settings=settings, sources=server,
                             import_session=should_not_import)
        item = conflict['conversations'][0]
        assert item['outcome'] == 'conflict'
        assert item['conflicts']
        assert calls == []
        assert server.sessions['ses_eee'] == differing
        assert server.messages['ses_eee'] == [{'id': 'msg-1', 'type': 'user', 'text': 'changed text'}]
        row = con.execute('SELECT pruned_at, restored_at FROM sessions WHERE key=?', (e_key,)).fetchone()
        assert row['pruned_at'] == 202 and row['restored_at'] is None
        assert conflict['history_cleared'] == []
        # Import HTTP 500 fails loudly before any child row is imported or marked.
        f_key, _, f_info, f_messages = _opencode_original(settings, 'ses_fff')
        g_key, _, g_info, g_messages = _opencode_original(settings, 'ses_ggg', parent_id='ses_fff')
        _insert_session(con, f_key, 'opencode', 'ses_fff', created_at=CREATED, pruned_at=203)
        _insert_session(con, g_key, 'opencode', 'ses_ggg', created_at=CREATED,
                        parent_key=f_key, pruned_at=204)
        failed_imports = []

        def broken_import(info, messages, directory):
            failed_imports.append(info['id'])
            return 500, {'error': 'boom'}

        failed = H.restore(f_key, con=con, settings=settings, sources=server,
                           import_session=broken_import)
        assert failed_imports == ['ses_fff']
        assert failed['conversations'][0]['outcome'] == 'failed'
        assert failed['conversations'][0]['import_error']['status'] == 500
        assert 'HTTP 500' in failed['conversations'][0]['detail']
        rows = {row['key']: row for row in con.execute(
            'SELECT key, pruned_at, restored_at FROM sessions WHERE key IN (?,?)', (f_key, g_key))}
        assert rows[f_key]['pruned_at'] == 203 and rows[g_key]['pruned_at'] == 204
        assert rows[f_key]['restored_at'] is None and rows[g_key]['restored_at'] is None
    finally:
        con.close()


def test_opencode_restore_settled_prefix_and_changed_missing_rules(tmp_path):
    settings = _settings(tmp_path)
    info = {'id': 'ses_xxx', 'location': {'directory': '/synthetic'}, 'parentID': None}
    m1 = {'id': 'msg-1', 'type': 'user', 'text': 'hello'}
    m2 = {'id': 'msg-2', 'type': 'assistant', 'text': 'reply', 'time': {'created': 1, 'completed': 2}}
    m3 = {'id': 'msg-3', 'type': 'assistant', 'text': 'open reply', 'time': {'created': 3}}
    original = {'info': info, 'messages': [m1, m2, m3]}
    sources = FakeOpenCodeSources(tmp_path / 'projects')

    def run_one(live_info, live_messages):
        sources.sessions = {info['id']: live_info}
        sources.messages = {info['id']: live_messages}
        item = {'key': 'opencode:' + info['id'], 'backend': 'opencode', 'outcome': 'failed',
                'original': None, 'detail': '', 'differences': [], 'not_imported': []}
        keys = H._restore_opencode_original(original, sources, item)
        return item, keys

    # Settled prefix [m1, m2] plus an appended live message and a live-only key is already-restored.
    live_extra = copy.deepcopy(m2)
    live_extra_plus = copy.deepcopy(m2)
    live_extra_plus['live_only'] = 1
    item, keys = run_one(copy.deepcopy(info), [copy.deepcopy(m1), live_extra_plus,
                                               {'id': 'msg-4', 'type': 'user', 'text': 'appended'}])
    assert item['outcome'] == 'already-restored'
    assert keys == ['opencode:' + info['id']]
    assert item['not_imported'] == ['msg-3']
    assert all(entry['path'] != '$.messages[1]' or entry['kind'] == 'live-only' for entry in item['differences'])
    assert all(entry['kind'] == 'live-only' for entry in item['differences'] if entry['path'].startswith('$.messages'))
    assert 'conflicts' not in item
    # A changed settled message conflicts.
    changed = copy.deepcopy(m2)
    changed['text'] = 'edited'
    item, _ = run_one(copy.deepcopy(info), [copy.deepcopy(m1), changed])
    assert item['outcome'] == 'conflict'
    assert any(conflict['path'] == '$.messages[1].text' and conflict['kind'] == 'changed'
               for conflict in item['conflicts'])
    # A missing settled message breaks the settled-prefix id order.
    item, _ = run_one(copy.deepcopy(info), [copy.deepcopy(m1)])
    assert item['outcome'] == 'conflict'
    assert any(conflict['path'] == '$.messages.ids' for conflict in item['conflicts'])
    # Reordered prefix conflicts.
    item, _ = run_one(copy.deepcopy(info), [copy.deepcopy(m2), copy.deepcopy(m1)])
    assert item['outcome'] == 'conflict'
    assert any(conflict['path'] == '$.messages.ids' for conflict in item['conflicts'])
    # Changed info id/parentID conflicts even when messages match.
    other_info = copy.deepcopy(info)
    other_info['id'] = 'ses_other'
    other_info['parentID'] = 'ses_parent'
    item, _ = run_one(other_info, [copy.deepcopy(m1), copy.deepcopy(m2)])
    assert item['outcome'] == 'conflict'
    paths = {conflict['path'] for conflict in item['conflicts']}
    assert {'$.info.id', '$.info.parentID'} <= paths
    # A live-only info key is reported but is not a conflict.
    live_info = copy.deepcopy(info)
    live_info['extra'] = 'live'
    item, _ = run_one(live_info, [copy.deepcopy(m1), copy.deepcopy(m2)])
    assert item['outcome'] == 'already-restored'
    assert any(entry['path'] == '$.info.extra' and entry['kind'] == 'live-only'
               for entry in item['differences'])


def test_resolve_claude_rowed_paths_fences_carried_lookup_to_null_boot_id(tmp_path):
    """Post-C7 null-path Claude rows never scan projects/ via carried lookup; pre-C7 carried, recorded, and explicit paths still work."""
    settings = _settings(tmp_path)
    projects = tmp_path / 'projects'
    slug_dir = projects / 'proj-slug'
    slug_dir.mkdir(parents=True)
    native = _uuid(777)
    target = 'cc-' + native
    key = 'claude:' + target
    tpath = slug_dir / f'{native}.jsonl'
    tpath.write_text('{"type":"user","message":"hi"}\n', encoding='utf-8')
    st = tpath.stat()
    run_dir = tmp_path / 'run' / native
    run_dir.mkdir(parents=True)

    class _SpySources(history.Sources):
        def __init__(self, projects_dir):
            super().__init__(projects=projects_dir)
            self.transcript_calls = 0

        def transcripts(self):
            self.transcript_calls += 1
            return super().transcripts()

    con = history.open_archive(settings.archive_path)
    try:
        _insert_session(con, key, 'claude', target, created_at=CREATED)
        con.execute(
            'UPDATE sessions SET witness = ? WHERE key = ?',
            (
                json.dumps({
                    'kind': 'claude-transcript',
                    'ino': st.st_ino,
                    'size': st.st_size,
                    'mtime_ns': st.st_mtime_ns,
                }),
                key,
            ),
        )
        con.commit()

        # 1. Post-C7 row (boot_id is not None) with null transcript_path and no explicit --path:
        #    MUST hold transcript_path_not_recorded with ZERO directory scan via sources.transcripts().
        spy_post = _SpySources(projects)
        with pytest.raises(H.PurgeHold) as exc_info:
            H._resolve_claude_rowed_paths(
                target,
                {'transcript_path': None, 'run_dir': None, 'boot_id': 'boot-post-c7'},
                None,
                con=con,
                sources=spy_post,
            )
        assert exc_info.value.reason == 'transcript_path_not_recorded'
        assert spy_post.transcript_calls == 0

        # 2. Pre-C7 carried row (boot_id is None) with null transcript_path and matching History witness:
        #    retains carried archive lookup.
        spy_carried = _SpySources(projects)
        resolved_tpath, resolved_run_dir = H._resolve_claude_rowed_paths(
            target,
            {'transcript_path': None, 'run_dir': None, 'boot_id': None},
            None,
            con=con,
            sources=spy_carried,
        )
        assert resolved_tpath == str(tpath)
        assert resolved_run_dir is None
        assert spy_carried.transcript_calls == 1

        # 3. Post-C7 row with recorded transcript_path resolves directly without carried lookup.
        spy_rec = _SpySources(projects)
        rec_tpath, rec_run_dir = H._resolve_claude_rowed_paths(
            target,
            {'transcript_path': str(tpath), 'run_dir': str(run_dir), 'boot_id': 'boot-post-c7'},
            None,
            con=con,
            sources=spy_rec,
        )
        assert rec_tpath == str(tpath)
        assert rec_run_dir == str(run_dir)
        assert spy_rec.transcript_calls == 0

        # 4. Post-C7 row with null transcript_path and explicit operator --path resolves via explicit path without carried lookup.
        spy_exp = _SpySources(projects)
        exp_tpath, exp_run_dir = H._resolve_claude_rowed_paths(
            target,
            {'transcript_path': None, 'run_dir': None, 'boot_id': 'boot-post-c7'},
            [str(tpath)],
            con=con,
            sources=spy_exp,
        )
        assert exp_tpath == str(tpath)
        assert exp_run_dir is None
        assert spy_exp.transcript_calls == 0

        # 5. Pre-C7 carried row with no History witness still holds transcript_path_not_recorded.
        missing_native = _uuid(778)
        missing_target = 'cc-' + missing_native
        spy_missing = _SpySources(projects)
        with pytest.raises(H.PurgeHold) as exc_missing:
            H._resolve_claude_rowed_paths(
                missing_target,
                {'transcript_path': None, 'run_dir': None, 'boot_id': None},
                None,
                con=con,
                sources=spy_missing,
            )
        assert exc_missing.value.reason == 'transcript_path_not_recorded'
    finally:
        con.close()


def test_format_plan_notice_body_inline_bounded_single_line_and_footer():
    """Item 1C (R4): <= 25 held rows use single-line whitespace-collapsed UTF-8 bounded inline
    display (< 4,096 bytes) with --list footer while keeping the complete planned list intact."""
    planned = [
        (f'cc-{_uuid(100 + i)}', f'[ap:PRG{i:03d}]' if i % 2 == 0 else None, 'claude', i + 1)
        for i in range(30)
    ]

    # 1. Zero held rows -> complete planned list, no held section, no --list footer.
    no_held_body = H._format_plan_notice_body(planned, [], actor='job:oc-history-sweep')
    assert f'Planned for purge on next sweep ({len(planned)}):' in no_held_body
    for target, _, _, _ in planned:
        assert f'- {target} |' in no_held_body
    assert 'Held active purges' not in no_held_body
    assert 'Full held list:' not in no_held_body

    # 2. Exact boundary 25 held rows with 10 KiB multiline HTTP bodies, Unicode line separators,
    #    4-byte UTF-8 emojis across byte-clip boundaries, and missing/blank tokens -> 'unknown'.
    multiline_10k = (
        'opencode_delete_http_500:ses_1:<html>\n<body>\r\n\tline2\u2028line3\u2029line4\x85'
        + ('🔥' * 3000)
    )
    held_25 = [
        ('ses_http_1', 'opencode', multiline_10k),
        ('🔥' * 25, '🔥' * 10, '🔥' * 35),
        ('   \n\t  ', None, '  \r\n  '),
    ] + [
        (f'agy-{_uuid(200 + i)}-' + ('x' * 30), 'antigravity', f'sibling_held:agy-{i:04d}:' + ('R' * 500))
        for i in range(22)
    ]
    assert len(held_25) == 25

    body = H._format_plan_notice_body(planned, held_25, actor='job:oc-history-sweep')
    # Complete planned list stays unclipped.
    for target, _, _, _ in planned:
        assert f'- {target} |' in body

    held_marker = '\nHeld active purges (25):\n'
    assert held_marker in body
    held_section = body[body.index(held_marker):]
    held_bytes = held_section.encode('utf-8')
    assert len(held_bytes) < 4096
    held_lines = [line for line in held_section.split('\n') if line]
    assert len(held_lines) == 27  # header + 25 inline rows + footer
    assert held_lines[-1] == 'Full held list: oc.sh history purge --list'
    for row_line in held_lines[1:-1]:
        assert row_line.startswith('- ')
        assert '\r' not in row_line
        assert '\u2028' not in row_line
        assert '\u2029' not in row_line
        assert '\x85' not in row_line
        assert len(row_line.encode('utf-8')) <= 152
    assert 'opencode_delete_http_500:ses_1:<html> <body> line2 line3 line4' in held_lines[1]
    assert held_lines[1].endswith('...')
    assert held_lines[2].count('...') == 3  # target, engine, and reason all cleanly UTF-8 clipped
    assert held_lines[3] == '- unknown (unknown): unknown'


def test_format_plan_notice_body_grouped_over_25_bounded_and_overflow():
    """Item 1C (R4): > 25 held rows group by normalized, UTF-8-bounded (engine, reason_code),
    collapse per-ID reasons and long multiline uncolonized prefixes into <= 25 groups + 1 overflow
    line (< 4,096 bytes) + --list footer while keeping the complete planned list intact."""
    planned = [('cc-' + _uuid(500), '[ap:PROG99]', 'claude', 1)]

    # 2,500 distinct per-ID reasons + 40 distinct 500-char multiline uncolonized reasons (43 groups total).
    held_many = []
    for i in range(1500):
        held_many.append((f'agy-{i:04d}', 'antigravity', f'sibling_held:agy-{i:04d}:not_closed'))
    for i in range(500):
        held_many.append((f'cc-{i:04d}', 'claude', f'active_purge_use:use-{i:04d}'))
    for i in range(500):
        held_many.append((f'agy-m-{i:04d}', 'antigravity', f'purge_engine_session_id_mismatch:agy-m-{i:04d}:a!=b'))
    for i in range(40):
        uncolonized = f'uncolonized_reason_{i:02d}\nline2\r\n\u2028' + ('🔥' * 150)
        held_many.append((f'ses_u_{i:02d}', 'opencode', uncolonized))
    assert len(held_many) == 2540

    body = H._format_plan_notice_body(planned, held_many, actor='job:oc-history-sweep')
    assert f'- cc-{_uuid(500)} | program=[ap:PROG99] | engine=claude | plan_count=1' in body

    held_marker = '\nHeld active purges (2540):\n'
    assert held_marker in body
    held_section = body[body.index(held_marker):]
    assert len(held_section.encode('utf-8')) < 4096
    held_lines = [line for line in held_section.split('\n') if line]
    assert len(held_lines) == 28  # header + 25 groups + 1 overflow + footer
    assert held_lines[1] == '- antigravity | sibling_held: 1500'
    assert held_lines[2] == '- antigravity | purge_engine_session_id_mismatch: 500'
    assert held_lines[3] == '- claude | active_purge_use: 500'
    assert held_lines[26] == '- ... and 18 more (engine, reason) group(s) covering 18 held purge(s)'
    assert held_lines[27] == 'Full held list: oc.sh history purge --list'
    for line in held_lines[1:-1]:
        assert '\r' not in line and '\u2028' not in line and '\u2029' not in line and '\x85' not in line
    # Every long uncolonized group line is clipped cleanly to <= 64 UTF-8 bytes for code.
    for line in held_lines[4:26]:
        assert line.startswith('- opencode | uncolonized_reason_')
        assert line.endswith('...: 1')

    # 26 held rows collapsing into 2 groups -> grouped format, zero overflow line, footer present.
    held_26 = [(f'agy-{i:02d}', 'antigravity', 'transcript_path_not_recorded') for i in range(20)] + [
        (f'cc-{i:02d}', 'claude', f'marked:keep:{i}') for i in range(6)
    ]
    body_26 = H._format_plan_notice_body(planned, held_26, actor='job:oc-history-sweep')
    sec_26 = body_26[body_26.index('\nHeld active purges (26):\n'):]
    lines_26 = [line for line in sec_26.split('\n') if line]
    assert lines_26 == [
        'Held active purges (26):',
        '- antigravity | transcript_path_not_recorded: 20',
        '- claude | marked: 6',
        'Full held list: oc.sh history purge --list',
    ]
