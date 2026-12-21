"""Inert host + stateless 9g/9h ClaudeReader / ClaudeFacade + actual ephemeral pane HTTP."""
import scratch_settings
import copy
from datetime import datetime, timezone
import http.client
from http.server import ThreadingHTTPServer
import json
from pathlib import Path
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch
from urllib.parse import urlencode
import uuid

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / 'scripts'))
import server
import claude_live
from claude_reader import ClaudeReader, ReaderError, BODY_LIMIT
from claude_live import ClaudeFacade, PaneHostClient

UUID = '11111111-1111-4111-8111-111111111111'
EX = 'cc-' + UUID


class InertHost:
    """Inert host control fixture + native JSONL writer (zero card_writer/engine.meta/replay)."""

    def __init__(self):
        self.record = {
            'execution_id': EX, 'id': EX, 'engine': 'claude', 'native_uuid': UUID,
            'engine_session_id': UUID, 'generation': 1, 'role': 'Manager', 'cwd': '/fixture',
            'state': 'ready', 'owner': 'owned', 'process': 'alive',
            'live_state': 'running', 'ended_by_act': False, 'purge_state': None,
            'started_at': 1792000000.0,
            'native_retry_active': True, 'background_unsettled': True,
            'background_tasks': {'t': {'status': 'running'}},
            'silence': {'active': True, 'duration': 601}, 'pending_escalations': ['incident'],
        }
        self.receipts, self.calls = {}, []
        self.offline = False
        self._version, self._last_digest = 1, None
        self.clock = 1792000000.0
        self.project, self.transcript, self.native = None, None, []
        self.main_uuid = None

    def attach(self, root):
        """Write the live session's native transcript into one project folder under the fixture root."""
        self.project = Path(root) / '-fixture'
        self.project.mkdir(parents=True, exist_ok=True)
        self.transcript = self.project / (UUID + '.jsonl')
        self.record['transcript_path'] = str(self.transcript)

    def room_row(self):
        """Recorded Room.session data row for this inert session."""
        row = copy.deepcopy(self.record)
        row.setdefault('id', row.get('execution_id', EX))
        row.setdefault('engine', 'claude')
        row.setdefault('engine_session_id', row.get('native_uuid', UUID))
        row.setdefault('process', 'alive')
        row.setdefault('live_state', 'running')
        row.setdefault('ended_by_act', False)
        row.setdefault('purge_state', None)
        row['transcript_path'] = str(self.transcript) if self.transcript is not None else row.get('transcript_path')
        return row

    def session_facts(self):
        """ClaudeReader recorded_session input for this inert session."""
        return {
            'id': self.record['execution_id'],
            'engine_session_id': self.record.get('native_uuid', UUID),
            'transcript_path': str(self.transcript) if self.transcript is not None else None,
            'copy': 'live',
            'sender': None,
        }

    @staticmethod
    def _native_uuid(value):
        try:
            return str(uuid.UUID(str(value)))
        except (ValueError, TypeError, AttributeError):
            return str(uuid.uuid5(uuid.NAMESPACE_URL, 'claude-live-fixture:' + UUID + ':' + str(value)))

    def _native_record(self, value):
        """The native JSONL record for one host observation; only conversation records have a native form."""
        typ = value.get('type')
        if typ not in ('user', 'assistant'):
            return None
        record = {
            'type': typ, 'uuid': self._native_uuid(value.get('uuid')), 'parentUuid': None,
            'sessionId': UUID, 'version': 'synthetic-v1',
            'timestamp': datetime.fromtimestamp(self.clock, timezone.utc).isoformat(),
            'message': copy.deepcopy(value.get('message') or {}),
        }
        for key in ('origin', 'isMeta', 'isApiErrorMessage', 'error', 'subtype', 'isSidechain', 'agentId',
                    'sourceToolAssistantUUID'):
            if key in value:
                record[key] = value[key]
        if value.get('is_api_error_message') is not None:
            record['isApiErrorMessage'] = value['is_api_error_message']
        if value.get('tool_use_result') is not None:
            record['toolUseResult'] = value['tool_use_result']
        if typ == 'user' and 'origin' not in record:
            record['origin'] = {'kind': 'human'}
        if value.get('parent_tool_use_id'):
            record['isSidechain'] = True
        if record.get('isSidechain') is True:
            record['parentUuid'] = self.main_uuid
        elif self.main_uuid:
            record['parentUuid'] = self.main_uuid
        if record.get('isSidechain') is not True:
            self.main_uuid = record['uuid']
        return record

    def add(self, value=None, *, raw=None, kind='native_frame', detail=None, generation=None):
        """Append one native transcript record; a non-conversation observation has no native body."""
        if value is None or kind != 'native_frame' or self.transcript is None:
            return None
        record = self._native_record(value)
        if record is None:
            return None
        if raw is not None:
            text = raw.decode('utf-8').strip()
            text = text.replace('"uuid":"' + str(value.get('uuid')) + '"',
                                '"uuid":"' + record['uuid'] + '"', 1)
            prefix = ('{"sessionId":"' + UUID + '","parentUuid":'
                      + json.dumps(record['parentUuid']) + ',"version":"synthetic-v1",'
                      + '"timestamp":' + json.dumps(record['timestamp']) + ',')
            text = prefix + text[1:]
        else:
            text = json.dumps(record, ensure_ascii=False)
        self.native.append(record)
        with self.transcript.open('a', encoding='utf-8') as stream:
            stream.write(text + '\n')
        return record['uuid']

    def frame(self, typ, content, uuid, *, message_id=None, **fields):
        value = {'type': typ, 'uuid': uuid, 'session_id': UUID, 'parent_tool_use_id': None,
                 'message': {'role': typ, 'content': content}, **fields}
        if message_id:
            value['message']['id'] = message_id
        return self.add(value)

    def user(self, text='human', uuid='input-1', recovery=False):
        self.receipts[uuid] = {'submitted': text, 'acknowledged': True, 'generation': 1,
                              **({'recovery_id': 'r'} if recovery else {})}
        # A recovery re-prompt is the host's synthetic input, never Dan's own prose.
        self.frame('user', text, uuid, **({'isMeta': True} if recovery else {}))

    def call(self, method, **params):
        self.calls.append((method, params))
        if method not in ('list', 'session', 'changes', 'state', 'receipt', 'health', 'begin_control'):
            raise AssertionError('MUTATION/BODY STORM: ' + method)
        if self.offline:
            raise OSError('offline fixture')
        if method == 'health':
            return {'implemented': ['list', 'session', 'changes', 'state', 'receipt', 'begin_control']}
        if method == 'list':
            return [copy.deepcopy(self.record)]
        if method == 'state':
            return copy.deepcopy(self.record)
        if method == 'receipt':
            return self.receipts.get(params['message_uuid'])
        if method == 'begin_control':
            return {'request_id': params['request_id'], 'generation': params['generation'],
                    'operation': params['operation'], 'status': 'pending', 'applied': False}
        return {'store': 'inert', 'version': 1, 'row': None, 'rows': [], 'has_more': False}


def host_room(host):
    """Stateless Room.session(session_id) callable returning the inert host's recorded session row."""
    def read(session_id):
        if session_id == host.record.get('execution_id'):
            return {'ok': True, 'data': host.room_row()}
        return {'ok': False, 'code': 'not_found', 'message': f'no session row for {session_id!r}'}
    return read


class _InertRoom:
    """Minimal Room double serving server.Handler routes directly from InertHost without engine.meta."""

    def __init__(self, host):
        self.host = host

    def session(self, sid):
        return host_room(self.host)(sid)

    def running_sessions(self, *, engine=None, role=None, live=True):  # §2.2 Room.running_sessions
        row = self.host.room_row()
        if engine is not None and row.get('engine') != engine:
            return {'ok': True, 'items': []}
        if role is not None and (row.get('role') or '').lower() != role.lower():
            return {'ok': True, 'items': []}
        return {'ok': True, 'items': [row]}

    def purge(self, sid):
        return {'ok': False, 'code': 'not_found', 'message': 'no purge record'}

    def messages(self, *, passed_to=None, state=None, native_id_required=None, is_carry=None, limit=200, cursor=None):
        if passed_to is not None and state is None:  # the real Room's own rule
            raise ValueError("messages(passed_to=...) requires state")
        return {'ok': True, 'items': [], 'has_more': False, 'next_cursor': None}


class LiveTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.host = InertHost()
        self.host.attach(self.temp.name)
        self.native = ClaudeReader()
        self.resumed_calls = []

        def fake_resume(sid, **kwargs):
            self.resumed_calls.append((sid, kwargs))
            self.host.record['generation'] = kwargs['expect_generation'] + 1
            self.host.record['process'] = 'alive'
            return {'session': sid, 'generation': self.host.record['generation']}

        self.reader = ClaudeFacade(
            self.native, self.host,
            room=host_room(self.host),
            open_managers=lambda: [self.host.room_row()],
            resume=fake_resume,
        )
        self.httpd = ThreadingHTTPServer(('127.0.0.1', 0), server.Handler)
        self.httpd.claude_reader = self.reader
        self.httpd.room = _InertRoom(self.host)
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.thread.start()
        self.port = self.httpd.server_address[1]

    def tearDown(self):
        self.httpd.shutdown()
        self.httpd.server_close()
        self.thread.join()
        self.temp.cleanup()

    def request(self, route, method='GET', data=None, headers=None):
        connection = http.client.HTTPConnection('127.0.0.1', self.port, timeout=15)
        headers = dict(headers or {})
        if data is not None:
            data = json.dumps(data).encode()
            headers['Content-Type'] = 'application/json'
        connection.request(method, route, body=data, headers=headers)
        response = connection.getresponse()
        body = json.loads(response.read())
        result = response.status, dict(response.getheaders()), body
        connection.close()
        return result

    def test_host_recorded_diff_reaches_snapshot_and_inspect_with_exact_raw(self):
        from test_tool_diff import claude_fixture
        from tool_diff import claude_diff
        f = claude_fixture()
        self.host.frame('assistant', [{'type': 'tool_use', 'id': 'diff-call', 'name': 'Edit', 'input': f['input']}], 'diff-in')
        self.host.frame('user', [{'type': 'tool_result', 'tool_use_id': 'diff-call', 'content': 'raw result 雪\n'}],
                        'diff-out', tool_use_result=f['toolUseResult'])
        page = self.native.events(self.host.session_facts())
        call = next(c for e in page['events'] for c in e['calls'])
        snap = self.reader.snapshot(call['callRef'], page['fileEpoch'])
        self.assertEqual(snap['diff'], claude_diff('Edit', f['input'], f['toolUseResult'], 'stored'))
        self.assertEqual(snap['diff']['files'][0]['hunks'][0]['oldStart'], 124)
        self.assertEqual((snap['input'], snap['output']), (json.dumps(f['input'], ensure_ascii=False), 'raw result 雪\n'))
        self.assertEqual((snap['inputBytes'], snap['outputBytes']), tuple(len(snap[k].encode()) for k in ('input', 'output')))
        code, headers, inspected = self.request('/api/claude/inspect', 'POST', {
            'callRef': call['callRef'], 'fileEpoch': page['fileEpoch'],
        })
        self.assertEqual(code, 200, inspected)
        self.assertEqual(headers['Cache-Control'], 'no-store')
        self.assertEqual(inspected['diff'], snap['diff'])
        self.assertEqual(inspected['output'], 'raw result 雪\n')
        self.assertTrue(all('diff' not in c for e in page['events'] for c in e['calls']))

    def test_host_malformed_optional_diff_does_not_lose_raw_snapshot(self):
        self.host.frame('assistant', [{'type': 'tool_use', 'id': 'diff-call', 'name': 'Edit', 'input': {}}], 'diff-in')
        self.host.frame('user', [{'type': 'tool_result', 'tool_use_id': 'diff-call', 'content': 'still readable'}],
                        'diff-out', tool_use_result={'filePath': 'file', 'structuredPatch': [{'oldStart': False}]})
        page = self.native.events(self.host.session_facts())
        call = next(c for e in page['events'] for c in e['calls'])
        snap = self.reader.snapshot(call['callRef'], page['fileEpoch'])
        self.assertFalse(snap['diff']['complete'])
        self.assertTrue(snap['diff']['reason'])
        self.assertEqual((snap['output'], snap['outputBytes']), ('still readable', 14))

    def test_u1_t16_live_state_projects_background_tasks_before_metadata_budget(self):
        task = {'task_id': 'a1', 'run_id': 'run1', 'task_type': 'local_agent', 'status': 'running',
                'description': '🌈' * 250, 'tool_use_id': 'tool1', 'subagent_type': 'worker',
                'prompt': 'private prompt ' + 'x' * 40000}
        record = {'execution_id': EX, 'state': 'ready', 'primary_turn_open': True,
                  'pending_message_uuids': ['pending'], 'background_tasks': {'a1': task},
                  'last_retry': 'x' * (16 * 1024 - 2), 'silence_observation': 'z' * 15000}
        used = sum(len(json.dumps(record[key], ensure_ascii=False).encode())
                   for key in ('state', 'pending_message_uuids', 'last_retry'))
        record['pending_recovery'] = 'y' * (32 * 1024 - used - 2)
        before = copy.deepcopy(record)
        live = self.reader._live_state(record)
        self.assertIs(live['primary_turn_open'], True)
        self.assertEqual(live['pending_message_uuids'], ['pending'])
        self.assertIsInstance(live['background_tasks'], dict)
        self.assertNotEqual(live['background_tasks'].get('status'), 'detail-limit')
        self.assertEqual(live['background_tasks']['a1'], {key: value for key, value in task.items()
                         if key != 'prompt'} | {'description': '🌈' * 200})
        self.assertNotIn('prompt', live['background_tasks']['a1'])
        self.assertEqual(live['pending_recovery']['status'], 'detail-limit')
        self.assertEqual(live['silence_observation'], record['silence_observation'])
        self.assertEqual(record, before, 'the projection never mutates host observations')

    def test_u1_live_state_large_task_projection_falls_back_to_identity_fields_without_a_stub(self):
        tasks = {('agent-' + str(n) + 'x' * 150): {'task_id': 'task-' + str(n), 'run_id': 'run1',
                 'task_type': 'local_agent', 'status': 'running', 'description': 'd' * 200,
                 'prompt': 'p' * 40000} for n in range(150)}
        live = self.reader._live_state({**self.host.record, 'background_tasks': tasks, 'primary_turn_open': False})
        self.assertIs(live['primary_turn_open'], False)
        self.assertEqual(live['background_tasks'], {key: {field: task[field] for field in
                         ('task_id', 'run_id', 'task_type')} for key, task in tasks.items()})
        self.assertGreater(len(json.dumps(live['background_tasks']).encode()), 16 * 1024)

    def test_u1_live_state_unknown_shapes_and_other_key_bounds_keep_the_existing_handling(self):
        for value in (None, ['unknown'], 'future', 'x' * (16 * 1024 + 1)):
            with self.subTest(value_type=type(value).__name__, size=len(str(value))):
                live = self.reader._live_state({**self.host.record, 'background_tasks': value,
                                               'last_retry': 'x' * (16 * 1024 + 1), 'owner': 'owned'})
                expected = {'status': 'detail-limit', 'message': 'Host observation exceeds viewer metadata bound; not inferred.'}
                self.assertEqual(live['background_tasks'], expected if isinstance(value, str) and len(value) > 16 * 1024 else value)
                self.assertEqual(live['last_retry'], expected)
                self.assertEqual(live['owner'], 'owned')

    def test_retired_quota_check_is_not_projected_and_weekly_halt_stays_read_only(self):
        halt = {'status': 'halted', 'generation': 1, 'rate_limit_type': 'seven_day',
                'resets_at': 1792829400.0, 'authority': 'usage-limit lockout'}
        check = {'episode_id': '1792829400.000000', 'resets_at': 1792829400.0, 'due_at': 1792829700.0,
                 'status': 'scheduled', 'recipient': None,
                 'message_uuid': '22222222-2222-4222-8222-222222222222', 'failure': None, 'sent_at': None}
        recovery = {'status': 'pending', 'operation_id': 'restart-1'}
        before = copy.deepcopy({**self.host.record, 'quota_halt': halt, 'quota_recovery_check': check,
                                'pending_recovery': recovery})
        huge = dict(check, failure='x' * (16 * 1024 + 1))
        live = self.reader._live_state({**before, 'quota_recovery_check': huge})
        self.assertNotIn('quota_recovery_check', live)
        self.assertEqual(live['quota_halt'], halt)
        self.assertEqual(live['pending_recovery'], recovery)

    def test_u4_t45_background_command_start_time_projection_bounds_and_immutability(self):
        task = {'task_id': 'bash', 'run_id': 'run1', 'task_type': 'local_bash', 'tool_use_id': 'tool1',
                'tool_input': {'name': 'Bash', 'command': '🌈' * 2000, 'description': 'd' * 300,
                               'unrelated': 'private'}, 'started_at': 1700000000.5, 'prompt': 'private prompt'}
        record = {**self.host.record, 'background_tasks': {'bash': task}}
        before = copy.deepcopy(record)
        live = self.reader._live_state(record)
        expected = {key: value for key, value in task.items() if key != 'prompt'} | {
            'tool_input': {'name': 'Bash', 'command': '🌈' * 1024, 'description': 'd' * 256}}
        self.assertEqual(live['background_tasks']['bash'], expected)
        self.assertEqual(record, before, 'projection never rewrites the host record')
        for started_at in ('yesterday', None, True):
            with self.subTest(started_at=started_at):
                bad = self.reader._live_state({**before, 'background_tasks': {'bad': {
                    'tool_input': {'name': None, 'command': 42, 'description': []}, 'started_at': started_at}}})
                self.assertEqual(bad['background_tasks']['bad'], {
                    'tool_input': {'name': '', 'command': '', 'description': ''}})
        self.assertNotIn('tool_snapshot', [method for method, _ in self.host.calls])

    def test_dense_forty_calls_exact_unicode_and_context_without_snapshot_storm(self):
        self.host.user('genuine 🌈')
        huge = '🌈\n\t' * 50000 + 'TAIL'
        blocks = [{'type': 'text', 'text': 'answer'}] + [
            {'type': 'tool_use', 'id': 'c' + str(n), 'name': 'Read',
             'input': {'n': 900719925474099312345, 'text': huge} if n == 0 else {'x': n}}
            for n in range(40)
        ]
        self.host.clock = 1792000000.0
        self.host.frame('assistant', blocks, 'assistant-1', message_id='provider-id')
        self.host.clock += 60
        self.host.frame('user', [{'type': 'tool_result', 'tool_use_id': 'c' + str(n),
                                  'content': 'stored\nresult 🌈' + str(n)} for n in range(40)], 'outputs')
        page = self.native.events(self.host.session_facts())
        calls = [c for e in page['events'] for c in e['calls']]
        self.assertEqual(len(calls), 40)
        self.assertEqual(calls[0]['previewData']['status'], 'unavailable')  # >2^53 integer refused by preview parser
        self.assertTrue(all(c['status'] == 'stored' for c in calls))
        self.assertFalse(any(m in ('raw', 'tool_snapshot') for m, _ in self.host.calls))
        snap = self.reader.snapshot(calls[0]['callRef'], page['fileEpoch'])
        self.assertEqual(json.loads(snap['input']), {'n': 900719925474099312345, 'text': huge})
        self.assertEqual(snap['output'], 'stored\nresult 🌈0')
        self.assertEqual(snap['resultTime'] - snap['time'], 60.0)
        self.assertEqual((calls[0]['time'], calls[0]['resultTime']), (snap['time'], snap['resultTime']))
        self.assertEqual(snap['provenance'], 'recorded-jsonl')
        self.assertEqual(snap['inputBytes'], len(snap['input'].encode('utf-8')))
        compact_input = json.dumps({'n': 900719925474099312345, 'text': huge},
                                   ensure_ascii=False, separators=(',', ':'))
        self.assertEqual(calls[0]['inputBytes'], len(compact_input.encode('utf-8')))
        # HTTP /api/claude/events serves the same live conversation through Room.session without touching the host.
        code, headers, http_page = self.request('/api/claude/events?' + urlencode({'session': EX}))
        self.assertEqual(code, 200, http_page)
        self.assertEqual(headers['Cache-Control'], 'no-store')
        self.assertEqual(http_page['copy'], 'live')
        self.assertEqual(len([c for e in http_page['events'] for c in e['calls']]), 40)
        context = self.native.context(page['targetRef'], 7)
        self.assertEqual(context['text'], '[USER]\ngenuine 🌈\n\n---\n\n[ASSISTANT]\nanswer')
        self.assertEqual(context['fileEpoch'], page['fileEpoch'])
        self.assertEqual(context['leafRef'], page['leafRef'])

    def test_every_event_carries_its_position_and_from_seq_pagination(self):
        for n in range(150):
            self.host.frame('assistant', [{'type': 'text', 'text': str(n)}], 'a' + str(n), message_id='m-' + str(n))
        facts = self.host.session_facts()
        first = self.native.events(facts)
        second = self.native.events(facts, cursor=first['nextCursor'])
        self.assertEqual([e['seq'] for e in first['events'] + second['events']], list(range(150)))
        self.assertFalse(second['hasMore'])
        window = self.native.events(facts, from_seq=120)
        self.assertEqual([(e['seq'], e['text']) for e in window['events']], [(n, str(n)) for n in range(120, 150)])
        self.assertEqual(self.native.events(facts, from_seq=9999)['events'], [])
        for bad in (-1, 'x', 1.5, True):
            with self.assertRaises(ReaderError) as caught:
                self.native.events(facts, from_seq=bad)
            self.assertEqual((caught.exception.code, caught.exception.status), (400, 'schema'))
        with self.assertRaises(ReaderError) as mixed:
            self.native.events(facts, from_seq=3, cursor=first['nextCursor'])
        self.assertEqual((mixed.exception.code, mixed.exception.status), (400, 'schema'))

    def test_context_budget_unicode_and_prose_exclusions(self):
        self.host.user('🌈' * 4000)
        self.host.user('continue RECOVERY SECRET', 'recovery', recovery=True)
        self.host.frame('user', 'INTERNAL SECRET', 'unknown-user', isMeta=True)
        self.host.frame('assistant', [
            {'type': 'thinking', 'thinking': 'THINKING SECRET'},
            {'type': 'text', 'text': 'answer'},
            {'type': 'tool_use', 'id': 'c', 'name': 'Read', 'input': {'secret': 'INPUT SECRET'}},
        ], 'a', message_id='a1')
        self.host.frame('user', [{'type': 'tool_result', 'tool_use_id': 'c', 'content': 'OUTPUT SECRET'}], 'r')
        self.host.frame('assistant', [
            {'type': 'tool_use', 'id': 'c2', 'name': 'Read', 'input': {'secret': 'TOOL ONLY SECRET'}},
        ], 'tool-only', message_id='a-tool')
        self.host.frame('user', [{'type': 'tool_result', 'tool_use_id': 'c2', 'content': 'TOOL ONLY OUTPUT SECRET'}], 'r2')
        self.host.frame('assistant', [{'type': 'text', 'text': 'BACKGROUND SECRET'}], 'side',
                        parent_tool_use_id='agent', message_id='a2')
        self.host.frame('user', '<system-reminder> CONTROL SECRET',
                        'internal', isMeta=True)
        page = self.native.events(self.host.session_facts())
        context = self.native.context(page['targetRef'], 1, budget_bytes=5120)
        self.assertLessEqual(context['bytes'], 5120)
        self.assertNotIn('SECRET', context['text'])
        self.assertTrue(context['text'].startswith('[USER]\n…🌈'))
        self.assertEqual(context['bytes'], len(context['text'].encode()))
        self.assertTrue(context['exclusions'])
        self.assertTrue(all(isinstance(e.get('uuid'), str) and e.get('reason') for e in context['exclusions']))

    def test_missing_offload_stub_and_oversize_tool_snapshots_and_removed_routes(self):
        self.host.frame('assistant', [
            {'type': 'tool_use', 'id': 'missing', 'name': 'Read'},
            {'type': 'tool_use', 'id': 'stub', 'name': 'Read', 'input': {}},
            {'type': 'tool_use', 'id': 'large', 'name': 'Read', 'input': {'text': '🌈' * (BODY_LIMIT // 4 + 1)}},
        ], 'a', message_id='a1')
        self.host.frame('user', [{'type': 'tool_result', 'tool_use_id': 'stub',
                                  'content': 'Saved to /private/path; retained stub'}], 'r',
                        tool_use_result='DIAGNOSTIC FULL NOT MODEL FACING')
        page = self.native.events(self.host.session_facts())
        calls = [c for e in page['events'] for c in e['calls']]
        self.assertEqual([c['id'] for c in calls], ['missing', 'stub', 'large'])
        missing = self.reader.snapshot(calls[0]['callRef'], page['fileEpoch'])
        self.assertIsNone(missing['inputBytes'])
        self.assertIsNone(missing['outputBytes'])
        stub = self.reader.snapshot(calls[1]['callRef'], page['fileEpoch'])
        self.assertEqual(stub['output'], 'Saved to /private/path; retained stub')
        self.assertIsNone(stub['artifactRef'])
        with self.assertRaises(ReaderError) as caught:
            self.reader.snapshot(calls[2]['callRef'], page['fileEpoch'])
        self.assertEqual(caught.exception.code, 413)
        for route in ('/api/claude/interrupt', '/api/claude/set_model', '/api/claude/apply_effort', '/api/claude/send'):
            self.assertEqual(self.request(route, 'POST', {})[0], 404)

    def test_read_client_whitelisted_and_control_authority_enforces_room_generation_and_lifecycle(self):
        for method in ('send', 'resume', 'launch', 'interrupt', 'set_model', 'close_input'):
            with self.assertRaises(ValueError):
                PaneHostClient().call(method)
        auth = self.reader.target_authority(executionId=EX)
        self.assertEqual((auth['executionId'], auth['generation'], auth['role']), (EX, 1, 'Manager'))
        self.assertEqual(auth['targetInfo']['lifecycle'], 'live')
        self.assertTrue(auth['targetInfo']['capabilities']['controls'])
        self.assertFalse(auth['targetInfo']['capabilities']['reconnect'])
        # Advancing Room's recorded generation invalidates the pinned targetRef immediately.
        self.host.record['generation'] = 2
        with self.assertRaises(ReaderError) as stale:
            self.reader.target_authority(targetRef=auth['targetRef'])
        self.assertEqual((stale.exception.code, stale.exception.status), (409, 'stale-generation'))
        # A gone unclosed Manager sleeps and reconnects through the admitted resume act.
        self.host.record['process'] = 'gone'
        gone = self.reader.target_authority(executionId=EX)
        self.assertEqual(gone['targetInfo']['lifecycle'], 'sleeping')
        self.assertTrue(gone['targetInfo']['capabilities']['reconnect'])
        reconnected = self.reader.reconnect(gone['targetRef'], EX, 2, door='cloudflare_access:dan@example.test')
        self.assertEqual((reconnected['previousGeneration'], reconnected['generation']), (2, 3))
        self.assertEqual(reconnected['lifecycle'], 'live')
        self.assertEqual(self.resumed_calls, [(EX, {
            'expect_generation': 2, 'live_replacement': False, 'attested_actor': True,
            'door': 'cloudflare_access:dan@example.test',
        })])


if __name__ == '__main__':
    unittest.main()
