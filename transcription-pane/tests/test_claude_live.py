"""Inert durable host + actual ephemeral pane HTTP; no production socket/process."""
import scratch_settings
import copy
import http.client
import json
import sqlite3
from pathlib import Path
import sys
import tempfile
import threading
import time
import unittest
import uuid
from datetime import datetime, timezone
from http.server import ThreadingHTTPServer
from urllib.parse import urlencode, urlsplit, parse_qs
from unittest.mock import patch

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import server
import claude_live
from claude_reader import ClaudeReader, ReaderError, BODY_LIMIT
from claude_live import ClaudeFacade, PaneHostClient
from claude_headless import card_writer

UUID = '11111111-1111-4111-8111-111111111111'
EX = 'cc-' + UUID


class _NoMarks:
    """Empty star and visual-pin readers for a fixture with no engine mark store."""

    def all(self):
        return {}


def inert_universe():
    """A private UniverseEvidence whose membership never opens the engine mark store.

    The inert host fixtures keep OC_ENGINE_DIR empty on purpose (the follower must take its host-only
    path); the App's default star and visual-pin readers would otherwise open that store on every
    follower lap for membership."""
    from universe import UniverseEvidence
    return UniverseEvidence(pins=_NoMarks(), showcase=_NoMarks(), ledger=lambda: {})


class InertHost:
    """The surviving host control fixture: registry rows, cards and receipts, never conversation content.

    Content is written as native JSONL under the reader's configured root, because the App reads Claude
    conversation only through ClaudeReader; the removed host replay and raw-frame verbs are absent."""

    def __init__(self):
        self.record = {'execution_id': EX, 'native_uuid': UUID, 'generation': 1,
                       'role': 'Manager', 'cwd': '/fixture', 'state': 'ready', 'owner': 'owned',
                       'native_retry_active': True, 'background_unsettled': True,
                       'background_tasks': {'t': {'status': 'running'}},
                       'silence': {'active': True, 'duration': 601}, 'pending_escalations': ['incident']}
        self.receipts, self.calls = {}, []
        self.offline = False
        self._version, self._last_digest = 1, None
        self.clock = 1792000000.0
        self.project, self.transcript, self.native = None, None, []
        self.main_uuid = None

    def attach(self, root):
        """Write the live session's native transcript into one project folder under the reader root."""
        self.project = Path(root) / '-fixture'
        self.project.mkdir(parents=True, exist_ok=True)
        self.transcript = self.project / (UUID + '.jsonl')

    def _sync_version(self):
        digest = json.dumps(self.record, sort_keys=True, default=str)
        if self._last_digest is None:
            self._last_digest = digest
        elif digest != self._last_digest:
            self._version += 1
            self._last_digest = digest
        return self._version

    def _card_row(self, version):
        rec = copy.deepcopy(self.record)
        if rec.get('owner') == 'owned':
            rec['owner'] = 'host'
        resident = 1 if rec.get('owner') == 'host' else 0
        c1 = card_writer.claude_card(rec, live=(resident, None))
        if c1['process']['state'] == 'alive':
            c1['process']['ready'] = bool(rec.get('initialized')) and c1['process']['ready']
        return {
            'id': rec['execution_id'], 'native_uuid': rec.get('native_uuid'), 'generation': rec.get('generation'),
            'role': rec.get('role'), 'labels': copy.deepcopy(rec.get('labels') or {}), 'card1': c1,
            'version': version, 'record_rowid': version, 'session_rowid': version,
            'resident': resident, 'settled_at': None, 'writer': {'tick_age_ms': 10, 'stalled': False},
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
        record = {'type': typ, 'uuid': self._native_uuid(value.get('uuid')), 'parentUuid': None,
                  'sessionId': UUID, 'version': 'synthetic-v1',
                  'timestamp': datetime.fromtimestamp(self.clock, timezone.utc).isoformat(),
                  'message': copy.deepcopy(value.get('message') or {})}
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
        if method not in ('list', 'session', 'changes', 'state', 'receipt', 'health'):
            raise AssertionError('MUTATION/BODY STORM: ' + method)
        if self.offline:
            raise OSError('offline fixture')
        if method == 'health':
            return {'implemented': ['list', 'session', 'changes', 'state', 'receipt']}
        if method == 'list':
            return [copy.deepcopy(self.record)]
        if method == 'session':
            ver = self._sync_version()
            row = self._card_row(ver) if params.get('id') == self.record.get('execution_id') else None
            return {'store': 'inert', 'version': ver, 'row': row, 'writer': {'tick_age_ms': 10, 'stalled': False}}
        if method == 'changes':
            ver = self._sync_version()
            wanted = set(params['ids']) if params.get('ids') is not None else None
            eid = self.record.get('execution_id')
            rows = ([self._card_row(ver) if params.get('fields') == 'card' else copy.deepcopy(self.record)]
                    if ver > params.get('since', 0) and (wanted is None or eid in wanted) else [])
            return {'store': 'inert', 'version': ver, 'rows': rows, 'has_more': False,
                    'writer': {'tick_age_ms': 10, 'stalled': False}}
        if method == 'state':
            return copy.deepcopy(self.record)
        if method == 'receipt':
            return self.receipts.get(params['message_uuid'])


def host_room(host):
    """The local test's Room reader: the fixture host's own card/1 assessed exactly as Room.session's data.

    Injected into ClaudeFacade so the App's canonical projection is exercised without the live engine;
    the fixture row is the same card the host publishes, and every other id stays unknown."""
    def read(ids):
        from session_card import assess
        card = host._card_row(1)['card1']
        assessment = assess(card)
        data = {'phase': assessment['work']['phase'], 'turn_live': assessment['work']['turn_live'],
                'settled': assessment['work']['settled'],
                'process_kept': assessment['lifecycle']['process_kept'],
                'state': assessment['lifecycle']['state'],
                'end_reason': assessment['lifecycle']['end_reason'], 'assessment': assessment}
        return {sid: data for sid in ids}
    return read


class LiveTests(unittest.TestCase):
    def test_host_recorded_diff_reaches_snapshot_and_mailbox_with_exact_raw(self):
        from test_tool_diff import claude_fixture
        from tool_diff import claude_diff
        f = claude_fixture()
        self.host.frame('assistant',[{'type':'tool_use','id':'diff-call','name':'Edit','input':f['input']}], 'diff-in')
        self.host.frame('user',[{'type':'tool_result','tool_use_id':'diff-call','content':'raw result 雪\n'}],
                        'diff-out',tool_use_result=f['toolUseResult'])
        page = self.page(self.address()); call = next(c for e in page['events'] for c in e['calls'])
        snap = self.reader.snapshot(call['callRef'], page['fileEpoch'])
        self.assertEqual(snap['diff'],claude_diff('Edit',f['input'],f['toolUseResult'],'stored'))
        self.assertEqual(snap['diff']['files'][0]['hunks'][0]['oldStart'],124)
        self.assertEqual((snap['input'],snap['output']),(json.dumps(f['input'],ensure_ascii=False),'raw result 雪\n'))
        self.assertEqual((snap['inputBytes'],snap['outputBytes']),tuple(len(snap[k].encode()) for k in ('input','output')))
        _, result = self.inspect(page,call)
        self.assertEqual(result['snapshot']['diff'],snap['diff'])
        self.assertTrue(all('diff' not in c for e in page['events'] for c in e['calls']))

    def test_host_malformed_optional_diff_does_not_lose_raw_snapshot(self):
        self.host.frame('assistant',[{'type':'tool_use','id':'diff-call','name':'Edit','input':{}}],'diff-in')
        self.host.frame('user',[{'type':'tool_result','tool_use_id':'diff-call','content':'still readable'}],
                        'diff-out',tool_use_result={'filePath':'file','structuredPatch':[{'oldStart':False}]})
        page = self.page(self.address()); call = next(c for e in page['events'] for c in e['calls'])
        snap = self.reader.snapshot(call['callRef'],page['fileEpoch'])
        self.assertFalse(snap['diff']['complete']); self.assertTrue(snap['diff']['reason'])
        self.assertEqual((snap['output'],snap['outputBytes']),('still readable',14))

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.host = InertHost()
        self.host.attach(self.temp.name)
        self.list_clock = [time.time()]
        self.reader = ClaudeFacade(ClaudeReader([{'id': 'fixture', 'root': self.temp.name}]), self.host,
                                   clock=lambda: self.list_clock[0], room=host_room(self.host),
                                   universe_state=inert_universe())
        self.reader.claude_list.autostart = False
        self.httpd = ThreadingHTTPServer(('127.0.0.1', 0), server.Handler)
        self.httpd.claude_reader = self.reader
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.thread.start()
        self.port = self.httpd.server_address[1]
        self.mailbox = patch.object(server, '_tools', server.ToolMailbox())
        self.mailbox.start()

    def tearDown(self):
        self.mailbox.stop()
        self.reader.claude_list.close()
        self.httpd.shutdown(); self.httpd.server_close(); self.thread.join()
        self.temp.cleanup()

    def request(self, route, method='GET', data=None, headers=None):
        if urlsplit(route).path == '/api/claude/sessions' and 'cursor' not in parse_qs(urlsplit(route).query):
            if hasattr(self, 'list_clock'):
                self.list_clock[0] += 11
            else:
                # RowsPaneTests reuses this HTTP helper with its own setup.
                now = self.reader.clock() + 11
                self.reader.clock = self.reader.claude_list.clock = lambda: now
                self.reader.claude_list.autostart = False
            query = parse_qs(urlsplit(route).query)
            view = 'Manager' if query.get('role') == ['Manager'] else 'live' if query.get('live') == ['1'] else query.get('view', ['week'])[0]
            self.reader.claude_list.request_view(view)
            self.reader.claude_list.follow()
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

    def address(self):
        code, headers, inventory = self.request('/api/claude/sessions')
        self.assertEqual(code, 200, inventory)
        self.assertEqual(headers['Cache-Control'], 'no-store')
        row = inventory['sessions'][0]
        self.assertEqual(row['source'], 'host')
        self.assertEqual(row['role'], 'Manager')
        self.assertFalse(row['capabilities']['nativeInput'])
        return {'sessionRef': row['sessionRef'], 'scopeRef': row['scopes'][0]['scopeRef']}

    def page(self, address):
        # The native reader indexes a transcript in bounded steps per request; the viewer keeps
        # asking while the source reports indexing. Poll like the viewer instead of assuming one
        # request scanned the whole file.
        for _ in range(300):
            code, _, page = self.request('/api/claude/events?' + urlencode(address))
            self.assertEqual(code, 200, page)
            if page.get('status') not in ('indexing', 'validating'):
                break
        return page

    def test_old_synthetic_model_alarm_is_not_a_separate_manager_alarm(self):
        self.host.record['pending_escalations'] = ['synthetic-model', 'real-model']
        def incident(method, **params):
            self.assertEqual(method, 'incident')
            return {'category': 'execution_model_mismatch', 'detail': {
                'execution_model': '<synthetic>' if params['incident_id'] == 'synthetic-model' else 'real-other-model'}}
        with patch.object(self.reader, '_call', side_effect=incident):
            shown = self.reader._open_incidents(self.host.record)
        self.assertEqual([row['incidentId'] for row in shown], ['real-model'])

    def inspect(self, page, call):
        code, _, ack = self.request('/api/claude/inspect', 'POST', {
            'schemaVersion': 1, 'backend': 'claude', 'callRef': call['callRef'], 'fileEpoch': page['fileEpoch'],
            'selectorId': 'fixture', 'sequence': 1, 'observedAt': int(time.time()*1000)})
        self.assertEqual(code, 200, ack)
        code, _, result = self.request('/api/tool-record?' + urlencode({'epoch': ack['epoch'], 'revision': ack['revision']}))
        self.assertEqual(code, 200, result)
        return ack, result

    def test_u22_inventory_window_is_the_selected_view_not_the_hosts_script_default(self):
        original = self.host.call
        window = 14

        def call(method, **params):
            if method == 'health':
                return {'list_window_days': window}
            return original(method, **params)

        with patch.object(self.host, 'call', side_effect=call):
            for value in (14, 28, 7.5, None, '14', True, 0, -1, float('nan'), float('inf')):
                window = value
                code, _, inventory = self.request('/api/claude/sessions')
                self.assertEqual(code, 200, inventory)
                self.assertIn('listWindowDays', inventory)
                self.assertEqual(inventory['listWindowDays'], 7)
                self.assertEqual(inventory['sessions'][0]['executionId'], EX)
        # An older host can answer health without this optional field.
        with patch.object(self.host, 'call', side_effect=lambda method, **params:
                          {} if method == 'health' else original(method, **params)):
            code, _, inventory = self.request('/api/claude/sessions')
            self.assertEqual(code, 200)
            self.assertEqual(inventory['listWindowDays'], 7)

    def test_u10_health_outage_is_cosmetic_and_does_not_refuse_the_inventory(self):
        original = self.host.call

        def call(method, **params):
            if method == 'health':
                raise OSError('health unavailable fixture')
            return original(method, **params)

        with patch.object(self.host, 'call', side_effect=call):
            code, _, inventory = self.request('/api/claude/sessions')
            self.assertEqual(code, 200, inventory)
            self.assertIn('listWindowDays', inventory)
            self.assertEqual(inventory['listWindowDays'], 7)
            self.assertEqual(inventory['sessions'][0]['executionId'], EX)
        self.host.offline = True
        code, _, inventory = self.request('/api/claude/sessions')
        self.assertEqual(code, 200, inventory)
        self.assertEqual(inventory['listWindowDays'], 7)
        self.assertEqual(inventory['host']['state'], 'not-answering')
        self.assertEqual(inventory['sessions'][0]['executionId'], EX)

    def test_inventory_row_carries_last_context_from_the_card_context_only(self):
        measured_at = 1793000000.5
        context = {
            'state': 'measured', 'generation': self.host.record['generation'],
            'occupancy_tokens': 420000, 'window_tokens': 1000000, 'measured_at': measured_at,
            'model': 'claude-opus-5-5', 'message_id': 'msg_1', 'source': 'claude_host',
            'reason': None, 'planning_reference': None, 'advisory': None,
        }
        holder = {'context': context}
        original_card_row = self.host._card_row

        def card_row(version):
            row = original_card_row(version)
            row['card1']['context'] = copy.deepcopy(holder['context'])
            return row

        self.host._card_row = card_row
        self.host.record['context'] = dict(context)
        # The list reads the one card/1.context carrier: never a transcript or raw stream.
        with patch.object(self.reader.history, 'context_readout_for_uuid',
                          side_effect=AssertionError('transcript read')):
            code, _, inventory = self.request('/api/claude/sessions?role=Manager')
        self.assertEqual(code, 200, inventory)
        self.assertEqual(inventory['sessions'][0]['lastContext'],
                         {'tokens': 420000, 'window': 1000000, 'at': measured_at})
        # A measured figure without a positive window still carries its tokens.
        context['window_tokens'] = None
        self.host.record['context'] = dict(context)
        code, _, inventory = self.request('/api/claude/sessions?role=Manager')
        self.assertEqual(inventory['sessions'][0]['lastContext'],
                         {'tokens': 420000, 'window': None, 'at': measured_at})
        # Neon compaction (state unknown) clears the figure immediately.
        context.update(state='unknown', occupancy_tokens=None, measured_at=None,
                       reason='context epoch advanced')
        self.host.record['context'] = dict(context)
        code, _, inventory = self.request('/api/claude/sessions?role=Manager')
        self.assertNotIn('lastContext', inventory['sessions'][0], 'an unknown state is never a stale figure')
        # A pruned or never-called row carries no figure either.
        holder['context'] = None
        self.host.record['context'] = None
        code, _, inventory = self.request('/api/claude/sessions?role=Manager')
        self.assertNotIn('lastContext', inventory['sessions'][0])

    def test_u10_window_is_read_once_per_fresh_inventory_never_per_member_or_page(self):
        original = self.host.call
        health_calls = []
        records = [{**self.host.record, 'execution_id': 'cc-' + str(n), 'native_uuid': str(n)}
                   for n in range(claude_live.HOST_INVENTORY_PAGE + 1)]

        def call(method, **params):
            if method == 'health':
                health_calls.append(method)
                return {'list_window_days': 14}
            return records if method == 'list' else original(method, **params)

        with patch.object(self.host, 'call', side_effect=call):
            self.reader.claude_list.follow()
            first = self.reader.sessions()
            self.assertEqual(first.get('listWindowDays'), 7)
            self.assertEqual(len(first['sessions']), claude_live.HOST_INVENTORY_PAGE)
            self.assertEqual(len(health_calls), 1)
            second = self.reader.sessions(cursor=first['nextCursor'])
            self.assertEqual(len(second['sessions']), 1)
            self.reader.sessions(cursor=second['nextCursor'])
            self.assertEqual(len(health_calls), 1)
            self.reader.sessions()
            self.assertEqual(len(health_calls), 1, 'full requests do not ask the host')
            self.list_clock[0] += 11
            self.reader.claude_list.request_view('week')
            self.reader.claude_list.follow()
            self.assertEqual(len(health_calls), 2, 'the follower refreshes health on its ten-second cadence')

    def test_u1_t16_live_state_projects_background_tasks_before_metadata_budget(self):
        task = {'task_id': 'a1', 'run_id': 'run1', 'task_type': 'local_agent', 'status': 'running',
                'description': '🌈' * 250, 'tool_use_id': 'tool1', 'subagent_type': 'manager-quick',
                'prompt': 'private prompt ' + 'x' * 40000}
        record = {'execution_id': EX, 'state': 'ready', 'primary_turn_open': True,
                  'pending_message_uuids': ['pending'], 'background_tasks': {'a1': task},
                  'last_retry': 'x' * (16 * 1024 - 2), 'silence_observation': 'z' * 15000}
        # Spend the old projection's entire 32 KiB before its last key (primary_turn_open).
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
        self.host.record.update(quota_halt=halt, quota_recovery_check=check, pending_recovery=recovery)
        before = copy.deepcopy(self.host.record)
        code, _, inventory = self.request('/api/claude/sessions')
        self.assertEqual(code, 200)
        row = inventory['sessions'][0]
        self.assertNotIn('quota_recovery_check', row['liveState'])
        self.assertEqual(row['liveState']['quota_halt'], halt)
        self.assertEqual(row['liveState']['pending_recovery'], recovery)
        self.assertEqual(self.host.record, before, 'projection never rewrites the host record')
        # Even oversized legacy metadata is omitted, not turned into a replacement check or bound warning.
        huge = dict(check, failure='x' * (16 * 1024 + 1))
        live = self.reader._live_state({**before, 'quota_recovery_check': huge})
        self.assertNotIn('quota_recovery_check', live)
        self.assertEqual(live['quota_halt'], halt)
        self.assertEqual(live['pending_recovery'], recovery)

    def test_u4_t45_background_command_start_time_and_socket_reach_the_session_row(self):
        task = {'task_id': 'bash', 'run_id': 'run1', 'task_type': 'local_bash', 'tool_use_id': 'tool1',
                'tool_input': {'name': 'Bash', 'command': '🌈' * 2000, 'description': 'd' * 300,
                               'unrelated': 'private'}, 'started_at': 1700000000.5, 'prompt': 'private prompt'}
        self.host.record.update(background_tasks={'bash': task}, socket='[ap:SOCK04]')
        before = copy.deepcopy(self.host.record)
        code, _, inventory = self.request('/api/claude/sessions')
        self.assertEqual(code, 200)
        row = inventory['sessions'][0]
        self.assertEqual(row['socket'], '[ap:SOCK04]', 'non-program sessions carry their socket too')
        self.assertNotIn('lineage', row)
        expected = {key: value for key, value in task.items() if key != 'prompt'} | {
            'tool_input': {'name': 'Bash', 'command': '🌈' * 1024, 'description': 'd' * 256}}
        self.assertEqual(row['liveState']['background_tasks']['bash'], expected)
        self.assertEqual(self.host.record, before, 'projection never rewrites the host record')
        for socket in (None, 42, 's' * 129):
            with self.subTest(socket=socket):
                self.assertNotIn('socket', self.reader._inventory_record({**before, 'socket': socket}))
        self.assertEqual(self.reader._inventory_record({**before, 'socket': 's' * 128})['socket'], 's' * 128)
        for started_at in ('yesterday', None, True):
            with self.subTest(started_at=started_at):
                live = self.reader._live_state({**before, 'background_tasks': {'bad': {
                    'tool_input': {'name': None, 'command': 42, 'description': []}, 'started_at': started_at}}})
                self.assertEqual(live['background_tasks']['bad'], {
                    'tool_input': {'name': '', 'command': '', 'description': ''}})
        self.assertNotIn('tool_snapshot', [method for method, _ in self.host.calls])

    def test_dense_forty_calls_exact_unicode_lexical_raw_no_snapshot_storm(self):
        self.host.user('genuine 🌈')
        huge = '🌈\n\t' * 50000 + 'TAIL'
        lexical = '{"n":900719925474099312345,"n":-0,"e":1.2300e+400,"text":' + json.dumps(huge, ensure_ascii=False) + '}'
        blocks = ','.join('{"type":"tool_use","id":"c'+str(n)+'","name":"Read","input":'+(lexical if n==0 else '{"x":'+str(n)+'}')+'}' for n in range(40))
        value = {'type': 'assistant', 'uuid': 'assistant-1'}
        raw = ('{"type":"assistant","uuid":"assistant-1","session_id":"'+UUID+'","parent_tool_use_id":null,"message":{"role":"assistant","id":"provider-id","content":[{"type":"text","text":"answer"},'+blocks+']}}\n').encode()
        self.host.clock = 1792000000.0  # the transcript's own recorded moment
        self.host.add(value, raw=raw)
        self.host.clock += 60  # the tool result arrives a minute later
        self.host.frame('user', [{'type':'tool_result','tool_use_id':'c'+str(n),'content':'stored\nresult 🌈'+str(n)} for n in range(40)], 'outputs')
        page = self.page(self.address())
        calls = [c for e in page['events'] for c in e['calls']]
        self.assertEqual(len(calls), 40)
        self.assertEqual(calls[0]['inputBytes'], len(lexical.encode()))
        self.assertEqual(calls[0]['previewData']['status'], 'unavailable')  # duplicate/huge numbers remain raw
        self.assertTrue(all(c['status']=='stored' for c in calls))
        self.assertLessEqual(sum(m=='raw' for m,p in self.host.calls), 6)
        self.assertFalse(any(m=='tool_snapshot' for m,p in self.host.calls))
        ack, result = self.inspect(page, calls[0])
        self.assertEqual(result['snapshot']['input'], lexical)
        self.assertEqual(result['snapshot']['output'], 'stored\nresult 🌈0')
        # The call's row time and its result's row time: how long the call took (display only).
        self.assertEqual(result['snapshot']['resultTime'] - result['snapshot']['time'], 60.0)
        # The page's call rows carry the same two times (the collapsed row's total time), read from rows in hand.
        self.assertEqual((calls[0]['time'], calls[0]['resultTime']), (result['snapshot']['time'], result['snapshot']['resultTime']))
        self.assertEqual(result['provenance'], 'recorded-jsonl')
        self.assertEqual(result['snapshot']['inputBytes'], len(lexical.encode()))
        self.assertEqual(len(ack['selection']['identity']), 14)
        info = page['targetInfo']
        self.assertFalse(info['capabilities']['nativeInput'])
        self.assertEqual(info['executionId'], EX)
        self.assertTrue(page['liveState']['native_retry_active'])
        self.assertTrue(page['liveState']['silence']['active'])
        code, _, context = self.request('/api/claude/context?' + urlencode({'targetRef':page['targetRef'], 'targetRevision':7}))
        self.assertEqual(code, 200, context)
        self.assertEqual(context['text'], '[USER]\ngenuine 🌈\n\n---\n\n[ASSISTANT]\nanswer')
        for key in ('fileEpoch', 'leafRef', 'contextIdentity', 'generation'):
            self.assertEqual(context[key], info[key])

    def test_same_provider_id_distinct_events_and_generations_never_collapsed(self):
        for n in range(3):
            self.host.frame('assistant', [{'type':'text','text':'same'}], 'a'+str(n), message_id='same-provider')
        first = self.page(self.address())
        self.assertEqual(len(first['events']), 3)
        self.host.record['generation'] = 2
        self.reader.claude_list.follow()  # W2.2: autostart=False; step the follower's card map
        self.host.frame('assistant', [{'type':'text','text':'same'}], 'a3', message_id='same-provider')
        code, _, error = self.request('/api/claude/events?' + urlencode({'targetRef':first['targetRef']}))
        self.assertEqual(code, 409, error)
        self.assertEqual(error['status'], 'stale-generation')
        second = self.page(self.address())
        self.assertEqual(len(second['events']), 4)

    def test_every_event_carries_its_position_so_the_viewer_never_splices_a_gap(self):
        # Round 9b: the viewer keeps one contiguous run of rows; it needs each row's position.
        for n in range(150):
            self.host.frame('assistant', [{'type':'text','text':str(n)}], 'a'+str(n), message_id='p')
        address = self.address()
        first = self.page(address)
        second = self.page({**address, 'cursor':first['nextCursor']})
        self.assertEqual([e['seq'] for e in first['events'] + second['events']], list(range(150)))
        self.host.frame('assistant', [{'type':'text','text':'later'}], 'later', message_id='q')
        delta = self.page({**address, 'cursor':second['deltaCursor']})
        self.assertEqual([(e['seq'], e['text']) for e in delta['events']], [(150, 'later')])
        again = self.page({**address, 'cursor':first['nextCursor']})  # a page read again keeps its positions
        self.assertEqual([e['seq'] for e in again['events']][:3], [100, 101, 102])

    def test_from_seq_reads_the_rows_on_screen_again_by_position_after_a_restart(self):
        # FMPZO7: a restart voids every handle; the viewer asks the fresh server for its window by
        # position (fromSeq) and checks each row there by UUID. The row list itself is unchanged.
        for n in range(150):
            self.host.frame('assistant', [{'type':'text','text':str(n)}], 'a'+str(n), message_id='p')
        address = self.address()
        page = self.page({**address, 'fromSeq': 120})
        self.assertEqual([(e['seq'], e['text']) for e in page['events']], [(n, str(n)) for n in range(120, 150)])
        self.assertFalse(page['hasMore'])
        self.host.frame('assistant', [{'type':'text','text':'later'}], 'later', message_id='q')
        delta = self.page({**address, 'cursor':page['deltaCursor']})
        self.assertEqual([(e['seq'], e['text']) for e in delta['events']], [(150, 'later')])
        self.assertEqual(self.page({**address, 'fromSeq': 9999})['events'], [])  # past the end: an empty page
        for bad in ('-1', 'x', '1.5'):
            code, _, body = self.request('/api/claude/events?' + urlencode({**address, 'fromSeq': bad}))
            self.assertEqual((code, body['status']), (400, 'schema'), bad)
        code, _, body = self.request('/api/claude/events?' + urlencode({**address, 'fromSeq': 3, 'cursor': page['deltaCursor']}))
        self.assertEqual((code, body['status']), (400, 'schema'))

    def test_context_budget_unicode_and_prose_exclusions(self):
        self.host.user('🌈' * 4000)
        self.host.user('continue RECOVERY SECRET', 'recovery', recovery=True)
        self.host.frame('user', 'INTERNAL SECRET', 'unknown-user', isMeta=True)
        self.host.frame('assistant', [{'type':'thinking','thinking':'THINKING SECRET'},
            {'type':'text','text':'answer'}, {'type':'tool_use','id':'c','name':'Read','input':{'secret':'INPUT SECRET'}}], 'a')
        self.host.frame('user', [{'type':'tool_result','tool_use_id':'c','content':'OUTPUT SECRET'}], 'r')
        self.host.frame('assistant', [{'type':'text','text':'BACKGROUND SECRET'}], 'side', parent_tool_use_id='agent')
        self.host.frame('assistant', [{'type':'text','text':'<system-reminder> CONTROL SECRET'}], 'internal')
        page = self.page(self.address())
        code, _, context = self.request('/api/claude/context?' + urlencode({'targetRef':page['targetRef'], 'targetRevision':1, 'budgetBytes':5120}))
        self.assertEqual(code, 200, context)
        self.assertLessEqual(context['bytes'], 5120)
        self.assertNotIn('SECRET', context['text'])
        self.assertTrue(context['text'].startswith('[USER]\n…🌈'))
        self.assertEqual(context['bytes'], len(context['text'].encode()))
        self.assertTrue(context['exclusions'])
        self.assertTrue(all(isinstance(e.get('uuid'), str) and e.get('reason') for e in context['exclusions']))

    def test_missing_offload_stub_and_oversize_tool_snapshots_and_no_control_routes(self):
        self.host.frame('assistant', [{'type':'tool_use','id':'missing','name':'Read'},
            {'type':'tool_use','id':'stub','name':'Read','input':{}},
            {'type':'tool_use','id':'large','name':'Read','input':{'text':'🌈'*(BODY_LIMIT//4+1)}}], 'a')
        self.host.frame('user', [{'type':'tool_result','tool_use_id':'stub','content':'Saved to /private/path; retained stub'}], 'r', tool_use_result='DIAGNOSTIC FULL NOT MODEL FACING')
        page = self.page(self.address())
        calls = [c for e in page['events'] for c in e['calls']]
        self.assertEqual([c['id'] for c in calls], ['missing', 'stub', 'large'])
        missing = self.reader.snapshot(calls[0]['callRef'], page['fileEpoch'])
        self.assertIsNone(missing['inputBytes']); self.assertIsNone(missing['outputBytes'])
        stub = self.reader.snapshot(calls[1]['callRef'], page['fileEpoch'])
        self.assertEqual(stub['output'], 'Saved to /private/path; retained stub')
        self.assertIsNone(stub['artifactRef'])
        with self.assertRaises(ReaderError) as caught:
            self.reader.snapshot(calls[2]['callRef'], page['fileEpoch'])
        self.assertEqual(caught.exception.code, 413)
        for route in ('/api/claude/interrupt','/api/claude/set_model','/api/claude/apply_effort'):
            self.assertEqual(self.request(route, 'POST', {})[0], 405)
        self.assertEqual(self.request('/api/claude/send', 'POST', {})[0], 400)

    def test_read_client_is_whitelisted_and_context_generation_race_refuses(self):
        for method in ('send','resume','launch','interrupt','set_model','close_input'):
            with self.assertRaises(ValueError):
                PaneHostClient().call(method)
        self.host.user('human')
        page = self.page(self.address())
        original = self.reader.history._prose
        def changed(fields, message, record, **kwargs):
            value = original(fields, message, record, **kwargs)
            self.host.record['generation'] = 2
            self.reader.claude_list.follow()  # W2.2: autostart=False; step the follower's card map mid-walk
            return value
        with patch.object(self.reader.history, '_prose', side_effect=changed):
            code, _, body = self.request('/api/claude/context?' + urlencode({'targetRef':page['targetRef'],'targetRevision':1}))
        self.assertEqual(code, 409, body)
        self.assertEqual(body['status'], 'stale-generation')
        self.assertNotIn('text', body)
        # Repeated reads refuse the replaced generation too.
        code, _, body = self.request('/api/claude/context?' + urlencode({'targetRef':page['targetRef'],'targetRevision':1}))
        self.assertEqual(code, 409, body)
        self.assertEqual(body['status'], 'stale-generation')
        self.assertNotIn('text', body)

    def test_metadata_only_result_update_never_rereads_input_or_prose_and_frozen_context_survives(self):
        self.host.user('human')
        self.host.frame('assistant', [{'type':'text','text':'long prose '*10000},
            {'type':'tool_use','id':'c','name':'Read','input':{'huge':'🌈'*100000}}], 'a')
        address = self.address()
        first = self.page(address)
        frozen = self.reader.context(first['targetRef'], 1)
        self.assertIn('long prose', frozen['text'])
        self.host.calls.clear()
        self.host.frame('user', [{'type':'tool_result','tool_use_id':'c','content':'done'}], 'r')
        delta = self.page({**address, 'cursor':first['deltaCursor']})
        self.assertEqual(delta.get('eventUpdates', []), [])
        self.assertEqual(len(delta['summaryUpdates']), 1)
        self.assertEqual([m for m, _ in self.host.calls if m in ('raw', 'replay')], [],
                         'the native delta never rereads host raw frames')
        # The session target is unchanged by a metadata-only result update ...
        verified = self.page({'targetRef':first['targetRef']})
        self.assertEqual(verified['targetRef'], first['targetRef'])
        self.assertEqual(verified['targetInfo']['executionId'], first['targetInfo']['executionId'])
        self.assertEqual(verified['targetInfo']['generation'], first['targetInfo']['generation'])
        self.assertEqual(verified['targetInfo']['capabilities'], first['targetInfo']['capabilities'])
        # ... and the frozen Refine read is witnessed by its own path, revalidated
        # through targetRef+leafRef+fileEpoch without rereading prose bodies.
        pinned = self.page({'targetRef':first['targetRef'], 'leafRef':frozen['leafRef'],
                            'fileEpoch':frozen['fileEpoch']})
        self.assertEqual(pinned['targetRef'], first['targetRef'])
        self.assertEqual(pinned['targetInfo']['leafRef'], frozen['leafRef'])
        self.assertEqual(pinned['targetInfo']['leafUuid'], frozen['leafUuid'])
        self.assertEqual(pinned['targetInfo']['fileEpoch'], frozen['fileEpoch'])
        self.assertEqual(pinned['targetInfo']['contextIdentity'], frozen['contextIdentity'])

    def test_a_managed_sessions_own_native_transcript_is_never_a_second_history_row(self):
        content = [{'type': 'text', 'text': 'same'}]
        event_uuid = '22222222-2222-4222-8222-222222222222'
        self.host.frame('assistant', content, event_uuid)
        self.page(self.address())
        # The managed session reads this transcript as its own conversation; the native
        # inventory (the independent history lane) must not list it a second time.
        _, _, inventory = self.request('/api/claude/sessions')
        _, _, native = self.request('/api/claude/sessions?' + urlencode({'cursor': inventory['nextCursor']}))
        self.assertEqual(native['sessions'], [])
        # A transcript for a session the host does not own is independent history.
        other = '33333333-3333-4333-8333-333333333333'
        (self.host.project / (other + '.jsonl')).write_text(json.dumps({
            'type': 'user', 'uuid': other, 'parentUuid': None, 'sessionId': other, 'version': 'synthetic-v1',
            'origin': {'kind': 'human'}, 'message': {'role': 'user', 'content': 'unmanaged'}}) + '\n')
        _, _, inventory = self.request('/api/claude/sessions')
        _, _, native = self.request('/api/claude/sessions?' + urlencode({'cursor': inventory['nextCursor']}))
        self.assertEqual([row['uuid'] for row in native['sessions']], [other])

    def test_measured_tokens_survive_a_context_without_a_reported_window(self):
        context = {
            'state': 'measured', 'generation': self.host.record['generation'],
            'occupancy_tokens': 294246, 'window_tokens': None, 'measured_at': 1792000000.0,
            'model': 'claude-opus-5-5', 'message_id': 'msg_2', 'source': 'claude_host',
            'reason': None, 'planning_reference': None, 'advisory': None,
        }
        self.host.record['context'] = dict(context)
        original_card_row = self.host._card_row

        def card_row(version):
            row = original_card_row(version)
            row['card1']['context'] = copy.deepcopy(context)
            return row

        self.host._card_row = card_row
        self.host.user('hello')
        readout = self.page(self.address())['contextReadout']
        self.assertEqual(readout['state'], 'measured')
        self.assertEqual(readout['occupancy_tokens'], 294246)  # the number is never erased
        self.assertIsNone(readout['window_tokens'])            # an unobserved window stays unknown
        self.assertIsNone(readout.get('fraction_used'))

    def test_the_generation_cutoff_uses_launch_stamp_then_launch_json_mtime(self):
        base = Path(self.temp.name)
        run = base / UUID / 'g000002'
        run.mkdir(parents=True)
        record = {'run_dir': str(run), 'context_generation_started_at': 1792006000.25}
        self.assertEqual(ClaudeFacade._host_generation_cutoff(record), 1792006000.25)
        # Without the launch stamp, launch.json's mtime is the immutable launch evidence;
        # the directory's st_ctime moves when a new stream file is created and is not used.
        (run / 'launch.json').write_text('{}')
        launched = (run / 'launch.json').stat().st_mtime
        self.assertEqual(ClaudeFacade._host_generation_cutoff({'run_dir': str(run)}), launched)
        self.assertIsNone(ClaudeFacade._host_generation_cutoff({'run_dir': str(base / UUID / 'g000001')}))
        self.assertIsNone(ClaudeFacade._host_generation_cutoff({'run_dir': 'relative/path'}))

    def test_a_measured_generation_context_wins_and_a_foreign_generation_is_unknown(self):
        context = {
            'state': 'measured', 'generation': self.host.record['generation'],
            'occupancy_tokens': 298875, 'window_tokens': 1000000, 'measured_at': 1792005364.917,
            'model': 'claude-opus-5-5', 'message_id': 'msg_1', 'source': 'claude_host',
            'reason': None, 'planning_reference': {'tokens': 900000},
            'advisory': {'target_fraction': 0.8, 'fraction_used': 0.33},
        }
        self.host.record['context'] = dict(context)
        original_card_row = self.host._card_row

        def card_row(version):
            row = original_card_row(version)
            row['card1']['context'] = copy.deepcopy(context)
            return row

        self.host._card_row = card_row
        self.host.user('hello')
        readout = self.page(self.address())['contextReadout']
        self.assertEqual(readout['state'], 'measured')
        self.assertEqual(readout['occupancy_tokens'], 298875)
        self.assertEqual(readout['window_tokens'], 1000000)  # the recorded window is used as it stands
        self.assertEqual((readout['model'], readout['message_id']), ('claude-opus-5-5', 'msg_1'))
        self.assertEqual(readout['source'], 'claude_host')
        self.assertEqual(readout['planning_reference'], {'tokens': 900000})
        self.assertEqual(readout['advisory'], {'target_fraction': 0.8, 'fraction_used': 0.33})
        # A context recorded for another generation is never borrowed.
        context['generation'] = self.host.record['generation'] + 1
        self.host.record['context'] = dict(context)
        page = self.page(self.address())
        self.assertEqual((page['contextReadout']['state'], page['contextReadout']['reason']),
                         ('unknown', 'no measured model call in current generation'))
        self.assertIsNone(page['contextReadout']['occupancy_tokens'])

    def test_an_absent_or_unknown_context_is_an_honest_unknown_that_never_breaks_the_page(self):
        holder = {'context': None}
        original_card_row = self.host._card_row

        def card_row(version):
            row = original_card_row(version)
            row['card1']['context'] = copy.deepcopy(holder['context'])
            return row

        self.host._card_row = card_row
        self.host.record['context'] = None
        self.host.user('hello')
        page = self.page(self.address())
        readout = page['contextReadout']
        self.assertEqual((readout['state'], readout['reason']),
                         ('unknown', 'no measured model call in current generation'))
        self.assertIsNone(readout['occupancy_tokens'])
        self.assertEqual(readout['source'], 'claude_host')
        self.assertTrue(page['events'])
        # A recorded unknown (Neon compaction) says exactly its own reason and erases no page.
        holder['context'] = {
            'state': 'unknown', 'generation': self.host.record['generation'],
            'occupancy_tokens': None, 'window_tokens': None, 'measured_at': None,
            'model': None, 'message_id': None, 'source': 'claude_host',
            'reason': 'context epoch advanced', 'planning_reference': None, 'advisory': None,
        }
        self.host.record['context'] = dict(holder['context'])
        page = self.page(self.address())
        self.assertEqual((page['contextReadout']['state'], page['contextReadout']['reason']),
                         ('unknown', 'context epoch advanced'))

    def test_a_foreign_generation_context_is_never_borrowed(self):
        self.host.record['context'] = {
            'state': 'measured', 'generation': self.host.record['generation'] - 1,
            'occupancy_tokens': 294246, 'window_tokens': 1000000, 'measured_at': 1792000000.0,
            'model': 'claude-opus-5-5', 'message_id': 'msg_0', 'source': 'claude_host',
            'reason': None, 'planning_reference': None, 'advisory': None,
        }
        self.host.user('hello')
        page = self.page(self.address())
        # W1-F3: the exact card/Room carrier answers unknown for a foreign generation; the wording is free.
        self.assertEqual(page['contextReadout']['state'], 'unknown')
        self.assertIsNone(page['contextReadout']['occupancy_tokens'])



class ConsumerParityTests(unittest.TestCase):
    """C19 (W1-F2 A2): the App consumes Room's canonical session envelope.

    The two Neon witnesses whose empty pending list and absent primary_turn_open defeat the old raw
    fields, the resident-done membership process_kept keeps, and the no-fallback rule: no envelope,
    stale/silent/unknown evidence or a raw host phase never becomes a projected verdict.
    """

    LEAD = 'agy-11111111-1111-4111-8111-111111111111'
    WAIT = 'agy-22222222-2222-4222-8222-222222222222'
    DONE = 'cc-33333333-3333-4333-8333-333333333333'

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.facade = ClaudeFacade(ClaudeReader([{'id': 'fixture', 'root': self.temp.name}]),
                                   clock=lambda: 1800000000.0,
                                   universe_state=inert_universe())
        self.facade.claude_list.autostart = False

    def tearDown(self):
        self.facade.claude_list.close()
        self.temp.cleanup()

    def _card(self, sid, *, runtime='neon', native_id=None, turn='in_progress', running=0, tasks=(), native_idle=False):
        from session_card import card
        return card(id=sid, runtime=runtime,
                    native_id=native_id if native_id is not None else sid[4:],
                    generation=1,
                    lifetime_class='conductor', process={'state': 'alive', 'ready': True},
                    turn={'state': turn},
                    episode={'state': 'closed', 'input': 'in-1', 'outcome': 'succeeded', 'consumed': True},
                    work={'coverage': 'complete', 'tasks': list(tasks), 'running': running, 'wake': 'none',
                          'pending_inputs': 0, 'unconsumed_inputs': 0, 'retry': False, 'recovery': False,
                          'native_idle': native_idle, 'advisories': []},
                    close={'state': 'none'},
                    store={'kind': 'host_neon' if runtime == 'neon' else 'host_claude', 'identity': None})

    def _record(self, card, **extra):
        record = {'execution_id': card['id'], 'backend': 'antigravity' if card['runtime'] == 'neon' else 'claude',
                  'role': 'conductor', 'owner': 'owned', 'state': 'ready', 'card1': card,
                  'pending_message_uuids': [], 'labels': {}, 'generation': card.get('generation')}
        record.update(extra)
        return record

    def _envelope(self, card):
        """Room's canonical session answer for one card, exactly the keys Room.session serves."""
        from session_card import assess
        assessment = assess(card)
        return {'phase': assessment['work']['phase'], 'turn_live': assessment['work']['turn_live'],
                'settled': assessment['work']['settled'],
                'process_kept': assessment['lifecycle']['process_kept'],
                'state': assessment['lifecycle']['state'], 'end_reason': assessment['lifecycle']['end_reason'],
                'assessment': assessment}

    def test_neon_lead_and_background_wait_project_running_and_waiting(self):
        lead = self._card(self.LEAD, turn='in_progress')
        wait = self._card(self.WAIT, turn='idle', running=1, native_idle=True,
                          tasks=({'id': 't1', 'generation': 1, 'state': 'running', 'end_reason': None},))
        records = [self._record(lead), self._record(wait)]
        envelopes = {card['id']: self._envelope(card) for card in (lead, wait)}
        lead_row, wait_row = self.facade._universe_rows(records, envelopes=envelopes)
        # The two witnesses the raw fields cannot answer: pending_message_uuids == [] and no primary_turn_open.
        for record in records:
            self.assertEqual(record['pending_message_uuids'], [])
            self.assertNotIn('primary_turn_open', record)
        self.assertEqual((lead_row['phase'], lead_row['turn_live'], lead_row['live']), ('running', True, True))
        self.assertEqual((wait_row['phase'], wait_row['turn_live'], wait_row['live']), ('waiting', True, True))
        self.assertIs(lead_row['process_kept'], True)
        self.assertIs(wait_row['process_kept'], True)
        self.assertIs(lead_row['settled'], False)
        self.assertIs(wait_row['settled'], False)
        self.assertIs(lead_row['projected'], True)
        # The served row carries the same five facts.
        for card, phase in ((lead, 'running'), (wait, 'waiting')):
            record = {**self._record(card), **self._envelope(card)}
            state = self.facade._live_state(record)
            self.assertEqual(state['phase'], phase)
            self.assertIs(state['turn_live'], True)
            self.assertIs(state['process_kept'], True)
        projected = claude_live._card_to_record(wait)
        self.assertEqual(projected['phase'], 'waiting')
        self.assertIs(projected['turn_live'], True)
        self.assertFalse(projected['primary_turn_open'])
        self.assertEqual(projected['pending_message_uuids'], [])

    def test_a_resident_done_process_is_kept_for_membership_but_never_a_live_turn(self):
        card = self._card(self.DONE, runtime='claude', turn='idle', native_idle=True,
                          native_id='33333333-3333-4333-8333-333333333333')
        envelope = self._envelope(card)
        row = self.facade._universe_rows([self._record(card)], envelopes={card['id']: envelope})[0]
        self.assertEqual(row['phase'], 'done')
        self.assertIs(row['turn_live'], False)
        self.assertIs(row['live'], True)          # membership: process_kept keeps the resident done row
        self.assertIs(row['process_kept'], True)

    def test_no_envelope_stays_unknown_and_never_falls_through_to_a_raw_phase_or_card(self):
        card = self._card(self.LEAD, turn='in_progress')
        record = self._record(card, phase='running', owner='host', state='ready',
                              primary_turn_open=True, background_tasks={'t': {'status': 'running'}})
        row = self.facade._universe_rows([record], envelopes=None)[0]
        self.assertEqual((row['phase'], row['turn_live'], row['settled'], row['process_kept']),
                         ('unknown', None, None, None))
        self.assertIs(row['projected'], True)   # Room is the always-wired authority; absent is unknown
        # Canonical unknown from a wired Room also stays unknown, never the native busy or raw fields.
        unknown = {'phase': 'unknown', 'turn_live': None, 'settled': None, 'process_kept': None,
                   'assessment': {'work': {'phase': 'unknown'}, 'lifecycle': {}}}
        row = self.facade._universe_rows([record], envelopes={card['id']: unknown})[0]
        self.assertEqual((row['phase'], row['turn_live'], row['process_kept']), ('unknown', None, None))
        self.assertIs(row['live'], None)
        self.assertIs(row['projected'], True)

    def test_collected_manager_card_sleeps_and_build_resolves_projected_live_successor(self):
        old = {'execution_id': EX, 'native_uuid': UUID, 'generation': 1, 'role': 'Manager',
               'cwd': '/fixture', 'owner': 'gone', 'state': 'collected', 'close_reason': 'collected',
               'resumable': True, 'first_launched_at': 100, 'last_activity_at': 100}
        new = {**old, 'execution_id': self.DONE, 'native_uuid': self.DONE[3:],
               'owner': 'host', 'state': 'ready', 'initialized': True, 'close_reason': None,
               'first_launched_at': 200, 'last_activity_at': 200, 'primary_turn_open': False,
               'native_session_state': 'idle', 'pending_message_uuids': []}
        envelopes = {r['execution_id']: self._envelope(card_writer.claude_card(
            r, live=(int(r['owner'] == 'host'), None))) for r in (old, new)}
        self.assertEqual(envelopes[EX]['state'], 'closed')
        self.assertIs(envelopes[EX]['process_kept'], False)
        self.facade.room = lambda ids: {sid: envelopes[sid] for sid in ids}
        held, touched = self.facade.claude_list, set()
        held._hold([old, new], touched)
        held._build(touched, {'Manager': frozenset((EX, self.DONE))}, complete=True)
        row = held.snapshot.rows.get(EX)
        self.assertEqual(row['lifecycle'], 'sleeping')
        self.assertEqual(row['successor']['executionId'], self.DONE)
        self.assertEqual(held.snapshot.records.get(EX)['lifecycle']['state'], 'closed')
        message = self.facade._ended_message(held.snapshot.records.get(EX))
        self.assertIn('sleeping', message)
        self.assertIn('The live Manager is', message)
        # The live view consumes Room, not the raw host row's kept/terminal guesses.
        members = held._membership({'Manager', 'live'}, touched, True)
        self.assertEqual(members['live'], frozenset((self.DONE,)))

    def test_resumable_exited_manager_card_is_ended_not_pending(self):
        record = {'execution_id': EX, 'native_uuid': UUID, 'generation': 1, 'role': 'Manager',
                  'owner': 'gone', 'state': 'exited', 'resumable': True, 'close_reason': 'process_exit'}
        envelope = self._envelope(card_writer.claude_card(record, live=(0, None)))
        self.assertEqual(envelope['state'], 'closed')
        self.facade.room = lambda ids: {sid: envelope for sid in ids}
        held, touched = self.facade.claude_list, set()
        held._hold([record], touched)
        held._build(touched, {'Manager': frozenset((EX,))}, complete=True)
        self.assertEqual(held.snapshot.rows.get(EX)['lifecycle'], 'ended')
        self.assertIn('has ended', self.facade._ended_message(held.snapshot.records.get(EX)))
        for state, kept in (('closed', True), ('ended', True), ('ready', False)):
            self.assertEqual(self.facade._lifecycle_word(
                {**record, 'lifecycle': {'state': state}, 'process_kept': kept}), 'ended')
        self.assertEqual(self.facade._lifecycle_word(
            {**record, 'close_reason': 'collected', 'lifecycle': {'state': 'closed'},
             'process_kept': False, 'archived': True}), 'ended')

    def test_follow_refreshes_room_projection_when_host_summary_bytes_do_not_change(self):
        host = InertHost()
        host.record = {'execution_id': EX, 'native_uuid': UUID, 'generation': 1, 'role': 'Manager',
                       'cwd': '/fixture', 'owner': 'host', 'state': 'ready', 'initialized': True,
                       'first_launched_at': 1800000000, 'last_activity_at': 1800000000,
                       'primary_turn_open': True, 'pending_message_uuids': []}
        call = host.call
        def read(method, **params):
            if method == 'health':
                host.calls.append((method, params))
                return {'questions': 1, 'host_pid': 42, 'implemented': []}
            return call(method, **params)
        host.call = read
        current = [self._envelope(self._card(EX, runtime='claude', native_id=UUID))]
        now = [1800000000.0]
        self.facade.client = host
        self.facade.room = lambda ids: {sid: copy.deepcopy(current[0]) for sid in ids}
        self.facade.clock = self.facade.claude_list.clock = lambda: now[0]
        held = self.facade.claude_list
        held.follow()
        self.assertIsNone(held.last_error)
        before = held.snapshot
        self.assertEqual(before.rows.get(EX)['liveState']['phase'], 'running')
        raw = held._bytes(held.rows[EX])
        observed = held.observed[EX]
        current[0] = self._envelope(self._card(EX, runtime='claude', native_id=UUID,
                                             turn='idle', native_idle=True))
        now[0] += 1
        host.calls.clear()
        held.follow()
        self.assertIsNone(held.last_error)
        self.assertEqual(held._bytes(held.rows[EX]), raw)
        self.assertEqual(held.observed[EX], observed)
        self.assertFalse(any(method in ('list', 'state', 'session') for method, _ in host.calls))
        after = held.snapshot
        self.assertGreater(after.seq, before.seq)
        self.assertEqual(after.rows.get(EX)['liveState']['phase'], 'done')
        self.assertIs(after.rows.get(EX)['liveState']['turn_live'], False)
        self.assertEqual(held.evidence[EX]['phase'], 'done')
        self.assertEqual(self.facade.universe._rows['claude'][0]['phase'], 'done')
        self.assertEqual(before.rows.get(EX)['liveState']['phase'], 'running')
        # The _hold path also notices a changed projection on an identical host summary.
        current[0]['assessment']['lifecycle']['state'] = 'ended'
        current[0]['process_kept'] = False
        touched = set()
        held._hold([copy.deepcopy(host.record)], touched)
        self.assertIn(EX, touched)
        self.assertEqual(held.evidence[EX]['lifecycle']['state'], 'ended')

    def test_room_sessions_reads_only_the_local_index_in_one_batched_read(self):
        from engine.room import Room
        from types import SimpleNamespace
        calls = []
        closed = []
        def sessions_by_id(ids):
            calls.append(list(ids))
            return {sid: {'phase': 'unknown'} for sid in ids}
        room = SimpleNamespace(sessions_by_id=sessions_by_id, store=SimpleNamespace(close=lambda: closed.append(True)))
        with patch.object(Room, 'open', return_value=room):
            self.assertEqual(claude_live.room_sessions([EX, EX]), {EX: {'phase': 'unknown'}})
        self.assertEqual(calls, [[EX]])
        self.assertEqual(closed, [True])

    def test_snapshot_order_uses_projected_turns_not_raw_busy_fields(self):
        stale = {'execution_id': EX, 'generation': 1, 'role': 'worker', 'owner': 'gone',
                 'primary_turn_open': True, 'first_launched_at': 1000, 'projected': True,
                 'turn_live': False, 'process_kept': False, 'lifecycle': {'state': 'closed'}}
        live = {'execution_id': self.LEAD, 'generation': 1, 'role': 'worker', 'owner': 'owned',
                'first_launched_at': 1, 'projected': True, 'turn_live': True,
                'phase': 'waiting', 'process_kept': True, 'lifecycle': {'state': 'ready'}}
        ordered = self.facade._order_records([stale, live])
        self.assertEqual([r['execution_id'] for r in ordered], [self.LEAD, EX])

    def test_opencode_fast_activity_carries_current_room_truth_for_cached_idle_rows(self):
        from opencode_programs import OpenCodePrograms
        sid = 'ses_fastroom001'
        current = [self._envelope(self._card(sid, runtime='opencode', native_id=sid))]
        reader = OpenCodePrograms(clock=lambda: 100, room=lambda ids: {sid: current[0]})
        reader.cached = (99, {'sessions': [{'id': sid}]})
        reader._active_map = lambda timeout: {}
        reader._activity_sessions = lambda ids, deadline: {'sessions': [], 'shellLocations': []}
        answer = reader._activity_read(2)
        self.assertEqual(answer['active'], [])  # native idle is independent, not the work verdict
        self.assertEqual(answer['projections'][sid]['phase'], 'running')
        self.assertIs(answer['projections'][sid]['turn_live'], True)
        current[0] = self._envelope(self._card(sid, runtime='opencode', native_id=sid,
                                             turn='idle', native_idle=True))
        self.assertEqual(reader._activity_read(2)['projections'][sid]['phase'], 'done')
        reader.room = lambda ids: {}
        self.assertEqual(reader._activity_read(2)['projections'][sid]['phase'], 'unknown')

    def test_sessions_js_running_functions_consume_only_the_projected_envelope(self):
        source = (Path(claude_live.__file__).resolve().parent / 'static' / 'sessions.js').read_text()
        active = source[source.index('function activeNow(row)'):source.index('function backgroundCount(row)')]
        wstart = source.index('function waitingNow(row)')
        waiting = source[wstart:source.index('// @beacon[', wstart)]
        for body in (active, waiting):
            self.assertIn('live.projected===true', body)
            self.assertNotIn('live.primary_turn_open', body)      # no raw host evidence stands in
            self.assertNotIn('live.pending_message_uuids', body)
            self.assertNotIn('.background_tasks', body)   # the banner may describe the rule; the code reads none
            self.assertNotIn('backgroundCount(', body)
            self.assertNotIn('process_kept', body)
        self.assertIn("live.turn_live===true", active)
        self.assertIn("live.phase==='waiting'", waiting)


class ReapingCloseProjectionTests(unittest.TestCase):
    """R2-local health fixtures; no C19 or global host fixture changes."""

    def test_room_lists_become_numeric_browser_faults(self):
        from types import SimpleNamespace
        closes = {"populated_by": "w1-g", "close_stuck": [{"session_id": "cc-one"}],
                  "release_stuck": [{"generation": 1}, {"generation": 2}],
                  "closes_in_flight": {"claude": 4, "neon": 1, "opencode": 0},
                  "host_durability": {"status": "degraded", "unhealthy": [], "syncer_lag": True}}
        fixture = SimpleNamespace(
            reaping_reader=lambda: {"items_open": 3, "oldest_item_s": 45},
            reaping_health_reader=lambda: {"ok": True, "data": {"closes": closes}})
        got = server._reaping_status(fixture, None)
        self.assertEqual((got["close_stuck"], got["release_stuck"]), (1, 2))
        self.assertIs(got["host_durability_unhealthy"], True)
        self.assertEqual(got["closes_in_flight"], {"claude": 4, "neon": 1, "opencode": 0})
        self.assertFalse(got["ok"])
        self.assertTrue(got["degraded"])
        self.assertEqual(got["items_open"], 3)
        self.assertIsInstance(closes["close_stuck"], list)

    def test_unreadable_room_is_visible_and_never_a_clean_zero(self):
        from types import SimpleNamespace
        def unreadable():
            raise OSError("isolated unreadable Room fixture")
        fixture = SimpleNamespace(reaping_reader=lambda: {}, reaping_health_reader=unreadable)
        got = server._reaping_status(fixture, None)
        self.assertFalse(got["ok"])
        self.assertFalse(got["available"])
        self.assertIsNone(got["close_stuck"])
        self.assertIn("close evidence unavailable", got["line"])


# W1-E WorkOrder O0I7QP: use the real Room fixture and existing native card adapter.
# The dispatch keeps the cumulative repair in this file and claude_live.py only.
from test_w1e_room_readers import (
    claude_record as w1e_claude_record, neon_record as w1e_neon_record,
    execution as w1e_execution, memory_room_app, room_app,
)
from engine.meta import index as w1e_index
from engine.room import Room
from engine.store import StoreError
import session_card


def seed_mark_migration(rig):
    """Open and migrate the fixture engine's mark schema the way the W5-A seed does.

    RoomRig seeds a meta store only; the App's star and visual-pin membership readers also read the
    mark schema, so a follower lap must find a migrated mark store instead of a live Library."""
    from engine.mark import MarkStore, schema
    from engine.store import Store
    with Store.open(rig.path) as store:
        schema.ensure(store)
        MarkStore(store).mark_migrated_for_test(ts=0)


def _w1e_watched_managers(rig, backends):
    """Seed actual Room membership and unchanged native cards for the requested backends."""
    seed_mark_migration(rig)
    rig.program()
    ids, native = {}, {}
    for number, backend in enumerate(backends, 400):
        sid = ids[backend] = w1e_execution(backend, number)
        rig.session(sid, phase='done', kind='manager', role='Manager')
        factory = w1e_claude_record if backend == 'claude' else w1e_neon_record
        native[backend] = factory(sid, role='Manager')
    facade, host = rig.facade(
        [native['claude']] if 'claude' in native else [],
        [native['antigravity']] if 'antigravity' in native else [],
    )
    follower = facade.claude_list
    for sid in ids.values():
        follower.watch_card(sid)
    follower.follow()
    states = {}
    for sid in ids.values():
        card, base = follower.card_for(sid)
        states[sid] = server._project_card_state(facade, sid, card, base=base)
        assert states[sid]['phase'] == 'done' and states[sid]['maySend'] is True
        assert follower.snapshot.records.get(sid)['_room_state'] == 'open'
    return facade, host, ids, states


@pytest.mark.parametrize('backend,fault', [
    (backend, fault)
    for backend in ('claude',)
    for fault in ('changes_reader', 'changes_gap', 'card_reader', 'card_gap')
])
def test_w1e_F1_recovery_retries_transient_native_sync_at_unchanged_version(
        memory_room_app, monkeypatch, backend, fault):
    rig = memory_room_app
    facade, host, ids, initial_states = _w1e_watched_managers(rig, [backend])
    follower, sid = facade.claude_list, ids[backend]
    initial_card = copy.deepcopy(follower.cards[sid])
    with rig.writer.write('meta') as tx:
        w1e_index.set_silent(tx, backend, 'Fixture backend silence before recovery', now=rig.now)
    follower.follow()
    assert 'room_unknown' in follower.snapshot.cards.get(sid)['unknown']
    with rig.writer.write('meta') as tx:
        w1e_index.set_cursor(tx, backend, '0', now=rig.now)
    host_identity = (host.store, host.version, host.agy_store, host.agy_version)
    failed_reads = []
    with monkeypatch.context() as failing:
        if fault == 'disabled':
            failing.setattr(follower, '_agy_enabled', lambda: False)
        else:
            original_call = host.call
            operation = fault.split('_')[0]
            error_type = claude_live.HostGap if fault.endswith('_gap') else ReaderError

            def failed_call(method, **params):
                is_changes = ((method == 'changes' and params.get('fields') == 'card')
                              if backend == 'claude' else
                              method == 'antigravity' and params.get('operation') == 'changes')
                is_card = ((method == 'session' and params.get('fields') == 'card')
                           if backend == 'claude' else
                           method == 'antigravity' and params.get('operation') == 'card')
                if (operation == 'changes' and is_changes) or (operation == 'card' and is_card):
                    failed_reads.append((method, params))
                    raise error_type(502, 'read-failure', 'Fixture native recovery read failed')
                return original_call(method, **params)

            failing.setattr(host, 'call', failed_call)
        follower.follow()
        assert follower.last_error is None
        assert follower.snapshot.records.get(sid)['_room_state'] == 'open'
        synthetic, base = follower.card_for(sid)
        assert synthetic['version'] == 0 and 'room_only' in synthetic['unknown']
        assert 'room_unknown' not in synthetic['unknown']
        assert server._project_card_state(facade, sid, synthetic, base=base)['maySend'] is False
        assert fault == 'disabled' or failed_reads
    # Browser polling keeps this idle session watched. Neither store nor native version moves.
    host.clear_calls()
    for _ in range(3):
        rig.now += 1
        follower.card_for(sid)
        follower.follow()
    assert (host.store, host.version, host.agy_store, host.agy_version) == host_identity
    exact_reads = (host.reads('session', id=sid, fields='card') if backend == 'claude'
                   else host.reads('antigravity', operation='card', execution_id=sid))
    assert len(exact_reads) == 1, 'Recovery must retry once, then stop reading an unchanged native card'
    for card in (follower.cards[sid], follower.snapshot.cards.get(sid), follower.card_for(sid)[0]):
        assert card['version'] == initial_card['version']
        assert not {'room_unknown', 'room_only'} & set(card.get('unknown') or ())
        state = server._project_card_state(facade, sid, card, base=follower.snapshot.records.get(sid))
        assert state['phase'] == 'done' and state['maySend'] is True and state['sendCode'] is None
        assert state['capabilities'] == initial_states[sid]['capabilities']
        assert state['capabilities']['nativeInput'] is True
        if backend == 'claude':
            assert state['archived'] is False


@pytest.mark.parametrize('backend', ['claude'])
def test_w1e_F1_confirmed_native_absence_clears_room_unknown_without_hot_polling(memory_room_app, backend):
    rig = memory_room_app
    facade, host, ids, _ = _w1e_watched_managers(rig, [backend])
    follower, sid = facade.claude_list, ids[backend]
    with rig.writer.write('meta') as tx:
        w1e_index.set_silent(tx, backend, 'Fixture backend silence before native absence', now=rig.now)
    follower.follow()
    assert 'room_unknown' in follower.snapshot.cards.get(sid)['unknown']
    (host.rows if backend == 'claude' else host.agy).clear()
    with rig.writer.write('meta') as tx:
        w1e_index.set_cursor(tx, backend, '0', now=rig.now)
    host.clear_calls()
    follower.follow()
    for _ in range(4):
        card, _ = follower.card_for(sid)
        assert card['version'] == 0 and 'room_only' in card['unknown']
        assert 'room_unknown' not in card['unknown']
        rig.now += 1
        follower.follow()
    exact_reads = (host.reads('session', id=sid, fields='card') if backend == 'claude'
                   else host.reads('antigravity', operation='card', execution_id=sid))
    assert len(exact_reads) == 1, 'Confirmed absence must not become a per-lap native card read'


def _w1e_room_double_fault(monkeypatch, fault):
    """Fault both coverage and exact Room reads, with an independently controlled changes failure."""
    state = {'active': True, 'changes': False, 'hits': []}
    real_sessions, real_session, real_changes = Room.sessions, Room.session, Room.changes

    def unavailable(method):
        state['hits'].append(method)
        if fault == 'silent':
            return {'ok': False, 'items': None, 'data': None, 'coverage': {'store': 'silent'}}
        error_type = {'sqlite': sqlite3.OperationalError, 'store': StoreError, 'os': OSError}[fault]
        raise error_type('Fixture Room store is unavailable')

    def sessions(room, **kwargs):
        if state['active'] and kwargs.get('limit') == 1:
            return unavailable('sessions')
        return real_sessions(room, **kwargs)

    def session(room, sid, **kwargs):
        if state['active']:
            return unavailable(sid)
        return real_session(room, sid, **kwargs)

    def changes(room, **kwargs):
        if state['active'] and state['changes']:
            return unavailable('changes')
        return real_changes(room, **kwargs)

    monkeypatch.setattr(Room, 'sessions', sessions)
    monkeypatch.setattr(Room, 'session', session)
    monkeypatch.setattr(Room, 'changes', changes)
    return state


@pytest.mark.parametrize('fault', ['sqlite', 'store', 'os', 'silent'])
@pytest.mark.parametrize('recovered_state', ['open', 'closed', 'ended'])
def test_w1e_F2_double_room_fault_recovers_all_held_backends_without_events(
        memory_room_app, monkeypatch, fault, recovered_state):
    rig = memory_room_app
    facade, host, ids, initial_states = _w1e_watched_managers(rig, ['claude', 'antigravity'])
    follower = facade.claude_list
    cursor, coverage = follower.room_cursor, dict(follower.room_coverage)
    host_identity = (host.store, host.version, host.agy_store, host.agy_version)
    outage = _w1e_room_double_fault(monkeypatch, fault)
    follower.follow()
    assert follower.room_cursor == cursor and follower.room_coverage == coverage
    assert {'sessions', *ids.values()} <= set(outage['hits'])
    for sid in ids.values():
        assert follower.rows[sid]['_room_state'] == 'unknown'
        card, base = follower.card_for(sid)
        assert 'room_unknown' in card['unknown']
        assert server._project_card_state(facade, sid, card, base=base)['maySend'] is False
        # Change authoritative lifecycle too, without inserting any Room events.
        rig.session(sid, phase='gone' if recovered_state == 'ended' else 'done',
                    owner_gone=recovered_state == 'closed', kind='manager', role='Manager')
    outage['active'] = False
    rig.clear_calls()
    follower.follow()
    assert follower.last_error is None and follower.room_cursor == cursor
    assert rig.calls['changes'] and all(not answer['items'] for _, _, answer in rig.calls['changes'])
    assert all(kw['limit'] == 1 for _, kw, _ in rig.calls['sessions'])
    assert {args[0] for args, kw, _ in rig.calls['session'] if kw.get('index_only')} == set(ids.values())
    for sid in ids.values():
        assert follower.rows[sid]['_room_state'] == recovered_state
        assert follower.snapshot.records.get(sid)['_room_state'] == recovered_state
        assert follower._room_items[sid]['state'] == recovered_state
        card, base = follower.card_for(sid)
        assert not {'room_unknown', 'room_only'} & set(card.get('unknown') or ())
        state = server._project_card_state(facade, sid, card, base=base)
        assert state['maySend'] is True and state['sendCode'] is None
        assert state['capabilities'] == initial_states[sid]['capabilities']
    assert (host.store, host.version, host.agy_store, host.agy_version) == host_identity
    rig.clear_calls()
    follower.follow()
    assert rig.calls['session'] == [], 'A steady healthy lap must not query every held session'
    assert all(kw['limit'] == 1 for _, kw, _ in rig.calls['sessions'])


@pytest.mark.parametrize('backend', ['claude', 'antigravity'])
@pytest.mark.parametrize('fault', ['sqlite', 'store', 'os', 'silent'])
def test_w1e_F3_lookup_drain_cannot_revive_stale_room_state_during_outage(
        memory_room_app, monkeypatch, backend, fault):
    rig = memory_room_app
    facade, host, ids, initial_states = _w1e_watched_managers(rig, [backend])
    follower, sid = facade.claude_list, ids[backend]
    live_card, live_record = copy.deepcopy(follower.cards[sid]), copy.deepcopy(follower.rows[sid])
    outage = _w1e_room_double_fault(monkeypatch, fault)
    follower.follow()
    assert {'sessions', sid} <= set(outage['hits'])
    assert follower.rows[sid]['_room_state'] == 'unknown'
    assert 'room_unknown' in follower.snapshot.cards.get(sid)['unknown']
    live_card['version'] += 1
    with follower.lookup_lock:
        follower.lookup_rows[sid] = claude_live._LookupRow(
            live_card, live_record, follower.snapshot.rows.get(sid), rig.now, live_card['version'])
    outage['changes'] = True
    follower.follow()
    assert 'changes' in outage['hits'] and follower.last_error is not None
    # The lookup is drained and published before the failed Room changes read aborts this lap.
    assert follower.rows[sid]['_room_state'] == 'unknown'
    assert follower._room_items[sid]['state'] == 'unknown'
    assert follower.snapshot.records.get(sid)['_room_state'] == 'unknown'
    assert follower.snapshot.rows.get(sid)['liveState']['phase'] == 'unknown'
    for card in (follower.cards[sid], follower.snapshot.cards.get(sid), follower.card_for(sid)[0]):
        assert card['version'] == live_card['version']
        assert 'room_unknown' in card['unknown'] and session_card.phase(card) == 'unknown'
        assert server._project_card_state(
            facade, sid, card, base=follower.snapshot.records.get(sid))['maySend'] is False
    # The native writer catches up to the queued lookup; Room then recovers with no new event.
    if backend == 'claude':
        host.put_claude(host.rows[sid])
    else:
        host.put_neon(host.agy[sid])
    outage['active'] = False
    follower.follow()
    assert follower.last_error is None and follower.rows[sid]['_room_state'] == 'open'
    assert follower.snapshot.records.get(sid)['_room_state'] == 'open'
    card, base = follower.card_for(sid)
    assert card['version'] == live_card['version']
    assert not {'room_unknown', 'room_only'} & set(card.get('unknown') or ())
    state = server._project_card_state(facade, sid, card, base=base)
    assert state['phase'] == 'done' and state['maySend'] is True and state['sendCode'] is None
    assert state['capabilities'] == initial_states[sid]['capabilities']


@pytest.mark.parametrize('backend,fault', [
    (backend, fault)
    for backend in ('claude',)
    for fault in ('reader', 'gap', 'not_found')
])
def test_w1e_r5_cold_lookup_recovers_native_without_polling_confirmed_absence(
        memory_room_app, monkeypatch, backend, fault):
    """A cold Room arrival must recover without a native version change or poll genuine absence."""
    rig = memory_room_app
    seed_mark_migration(rig)
    rig.program()
    seed, sid = (w1e_execution(backend, number) for number in (500, 501))
    rig.session(seed, phase='done', kind='manager', role='Manager')
    factory = w1e_claude_record if backend == 'claude' else w1e_neon_record
    natives = [factory(seed, role='Manager')]
    if fault != 'not_found':
        natives.append(factory(sid, role='Manager'))
    facade, host = rig.facade(natives if backend == 'claude' else [],
                              natives if backend == 'antigravity' else [])
    follower = facade.claude_list
    follower.watch_card(seed)
    follower.follow()
    assert follower.snapshot.cards.get(seed) is not None and follower.snapshot.cards.get(sid) is None
    native_head = host.version if backend == 'claude' else host.agy_version
    assert (follower.card_cursor[backend]['version'] >= native_head) if backend == 'claude' else follower.snapshot.cards.get(seed) is not None
    # Room learns the session after the native cursor has already passed its unchanged card.
    rig.session(sid, phase='done', kind='manager', role='Manager')
    rig.event(sid)
    identity = (host.store, host.version, host.agy_store, host.agy_version)
    failures = []
    with monkeypatch.context() as degraded:
        if fault == 'disabled':
            degraded.setattr(follower, '_agy_enabled', lambda: False)
        elif fault != 'not_found':
            original = host.call
            error_type = ReaderError if fault == 'reader' else claude_live.HostGap

            def fail_native_card(method, **params):
                exact = ((method == 'session' and params.get('id') == sid and params.get('fields') == 'card')
                         if backend == 'claude' else
                         method == 'antigravity' and params.get('operation') == 'card'
                         and params.get('execution_id') == sid)
                if exact:
                    failures.append((method, params))
                    raise error_type(502, 'read-failure', 'Fixture cold native lookup failed')
                return original(method, **params)

            degraded.setattr(host, 'call', fail_native_card)
        card, base = follower.card_for(sid)
        assert 'room_only' in card['unknown']
        assert server._project_card_state(facade, sid, card, base=base)['maySend'] is False
        assert fault in ('disabled', 'not_found') or failures
        host.clear_calls()
        follower.follow()
        assert 'room_only' in follower.snapshot.cards.get(sid)['unknown']
        if fault == 'not_found':
            absent_polls = (host.reads('session', id=sid, fields='card') if backend == 'claude'
                            else host.reads('antigravity', operation='card', execution_id=sid))
            assert absent_polls == [], 'Even the first follower lap must not repeat a confirmed absence lookup'
    host.clear_calls()
    for _ in range(4):
        rig.now += 1
        follower.card_for(sid)
        follower.follow()
    assert (host.store, host.version, host.agy_store, host.agy_version) == identity
    exact_reads = (host.reads('session', id=sid, fields='card') if backend == 'claude'
                   else host.reads('antigravity', operation='card', execution_id=sid))
    assert len(exact_reads) == (0 if fault == 'not_found' else 1)
    for card in (follower.cards[sid], follower.snapshot.cards.get(sid), follower.card_for(sid)[0]):
        state = server._project_card_state(facade, sid, card, base=follower.snapshot.records.get(sid))
        if fault == 'not_found':
            assert 'room_only' in card['unknown'] and state['maySend'] is False
        else:
            assert not {'room_only', 'room_unknown'} & set(card.get('unknown') or ())
            assert state['maySend'] is True and state['capabilities']['nativeInput'] is True


@pytest.mark.parametrize('backend', ['claude', 'antigravity'])
def test_w1e_r5_exact_room_unknown_beats_undrained_higher_version_lookup(
        memory_room_app, monkeypatch, backend):
    """A failed Room opener must not expose a queued pre-outage known exact row."""
    rig = memory_room_app
    facade, _, ids, _ = _w1e_watched_managers(rig, [backend])
    follower, sid = facade.claude_list, ids[backend]
    known_card = copy.deepcopy(follower.snapshot.cards.get(sid))
    known_record = copy.deepcopy(follower.snapshot.records.get(sid))
    known_row = copy.deepcopy(follower.snapshot.rows.get(sid))
    assert known_row['liveState']['phase'] == 'done'
    with rig.writer.write('meta') as tx:
        w1e_index.set_silent(tx, backend, 'Fixture active Room outage before exact lookup', now=rig.now)
    follower.follow()
    assert follower.snapshot.records.get(sid)['_room_state'] == 'unknown'
    known_card['version'] += 1
    with follower.lookup_lock:
        follower.lookup_rows[sid] = claude_live._LookupRow(
            known_card, known_record, known_row, rig.now, known_card['version'])
    monkeypatch.setattr(claude_live.pane_room, 'open_room', lambda *a, **kw: None)
    follower.follow()
    assert follower.last_error is not None and sid in follower.lookup_rows
    assert follower.snapshot.rows.get(sid)['liveState']['phase'] == 'unknown'
    assert 'room_unknown' in follower.card_for(sid)[0]['unknown']
    answer = follower.answer('Manager', execution=sid)
    assert answer['sessions'][0]['liveState']['phase'] == 'unknown'


if __name__ == '__main__':
    unittest.main()
