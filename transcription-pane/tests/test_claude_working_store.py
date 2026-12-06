"""Working-store collection through the App's real pane fixtures.

Tick collection deletes superseded content deltas while keeping message/block starts, stops,
finals and operating events. These tests prove, through ``ClaudeFacade`` only:

* an unfinished live stream renders exact prose, thinking and partial tool input;
* the same closed stream rebuilds identical final prose, thinking, snapshot, witness and
  context from the retained skeleton after the deltas are gone;
* an obsolete partial cursor answers typed ``event_not_retained`` (never neighbour bytes and
  never a raw-fallback storm), and an ordinary reselect reaches the genuine final row;
* a missing required raw file answers typed ``raw_unavailable``;
* ``source_complete=False`` is displayed honestly and never masked by ``status='complete'``;
* an own-session local revision change at the same head/epoch invalidates only that cached
  replay index; and the stored-rows activity tail preserves its completed endpoint and pending
  permissions with zero content-delta representatives.

Fixtures are the existing isolated pane hosts (``InertHost``, ``RowsHost``), real scratch Unix
sockets (``ScratchHost``) and ephemeral in-process state only: no live host, database,
transcript or browser.
"""
import scratch_settings  # noqa: F401 - installs the scratch Library before pane project imports
import base64
import copy
import hashlib
import json
from pathlib import Path
import struct
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import claude_live as live
import claude_headless.errors as host_errors
from claude_headless.errors import coded, error_code, failure_envelope
from claude_reader import ClaudeReader, ReaderError
from test_claude_host_gap import ScratchHost
from test_claude_live import EX, UUID, InertHost
from test_claude_rows_pane import CheckedClient, RowsHost

EVENT_NOT_RETAINED = getattr(host_errors, 'EVENT_NOT_RETAINED', 'event_not_retained')
RAW_UNAVAILABLE = getattr(host_errors, 'RAW_UNAVAILABLE', 'raw_unavailable')
UUID2 = '22222222-2222-4222-8222-222222222222'
EX2 = 'cc-' + UUID2

SEED_TEXT = 'Hello 🌈'
SEED_THINKING = 'Consider a small example.'
SEED_TOOL_INPUT = {'file_path': '/fixture'}
SEED_OUTPUT = 'fixture result'
ACTIVITY_KEYS = ('state', 'thinkingTokens', 'tool', 'attempt', 'lastEventAt')


def cursor_sequence(cursor):
    """The sequence number a durable cursor names (0 for an unset or opaque start)."""
    text = str(cursor) if cursor else ''
    return int(text.rsplit(':', 1)[1]) if ':' in text else 0


def replay_page(host, params, *, gap, retention, prefix='store'):
    """One durable replay page in cursor order: SQLite deletion never renumbers cursors.

    ``cursor='store:N'`` names the last consumed sequence; the page carries events with a
    greater sequence. A deleted middle therefore simply is not re-served.
    """
    start = params.get('cursor')
    floor = cursor_sequence(start)
    remaining = [e for e in host.events if int(e['cursor'].rsplit(':', 1)[1]) > floor]
    limit = params.get('limit') or 500
    events = copy.deepcopy(remaining[:limit])
    page = {'events': events,
            'cursor': events[-1]['cursor'] if events else prefix + ':' + str(floor),
            'has_more': len(remaining) > limit, 'gap': bool(gap)}
    if retention is not None:
        page['retention'] = copy.deepcopy(retention)
    return page


def prefix_cursors(host, prefix):
    """Give one session its own opaque cursor family (both sids may start at sequence 1)."""
    raw = {}
    for event in host.events:
        old = event['cursor']
        event['cursor'] = prefix + ':' + old.rsplit(':', 1)[1]
        if old in host.raw:
            raw[event['cursor']] = host.raw.pop(old)
    host.raw.update(raw)


def seed_conversation(host, *, finish=True, include_deltas=True, with_tool_result=True,
                      with_result=True, activity_notices=False, times=False):
    """One genuine user turn and one streamed thinking/text/tool assistant turn.

    ``finish=False`` stops before every final frame, stop and message_stop: the live,
    unfinished stream. ``include_deltas=False`` keeps only the retained skeleton the
    collector leaves behind. ``finish_stream`` completes it later, as the host would.
    """
    seed_unfinished(host, include_deltas=include_deltas, activity_notices=activity_notices)
    if finish:
        finish_stream(host, with_tool_result=with_tool_result, with_result=with_result,
                      activity_notices=activity_notices)
    if times:
        for number, event in enumerate(host.events):
            event['time'] = 1792000000.0 + number


def seed_unfinished(host, *, include_deltas=True, activity_notices=False):
    """The live, still-streaming message: starts and deltas, no stop and no final."""
    host.user('write the file')
    host.stream({'type': 'message_start',
                 'message': {'id': 'fixture-message', 'role': 'assistant'}})
    host.stream({'type': 'content_block_start', 'index': 0,
                 'content_block': {'type': 'thinking', 'thinking': '',
                                   'signature': 'SIGNATURE-NOT-TEXT'}})
    host.add({'type': 'system', 'subtype': 'thinking_tokens', 'estimated_tokens': 17,
              'session_id': UUID})
    if include_deltas:
        host.stream({'type': 'content_block_delta', 'index': 0,
                     'delta': {'type': 'thinking_delta', 'thinking': SEED_THINKING}})
        host.stream({'type': 'content_block_delta', 'index': 0,
                     'delta': {'type': 'signature_delta',
                               'signature': 'ENCRYPTED-SIGNATURE-NOT-TEXT'}})
    if activity_notices:
        # The collector coalesces thinking notices in a run to the last one.
        host.add({'type': 'system', 'subtype': 'thinking_tokens', 'estimated_tokens': 42,
                  'session_id': UUID})
    host.stream({'type': 'content_block_start', 'index': 1,
                 'content_block': {'type': 'text', 'text': ''}})
    if include_deltas:
        host.stream({'type': 'content_block_delta', 'index': 1,
                     'delta': {'type': 'text_delta', 'text': 'Hel'}})
        host.stream({'type': 'content_block_delta', 'index': 1,
                     'delta': {'type': 'text_delta', 'text': 'lo 🌈'}})
    host.stream({'type': 'content_block_start', 'index': 2,
                 'content_block': {'type': 'tool_use', 'id': 'fixture-tool',
                                   'name': 'Read', 'input': {}}})
    if include_deltas:
        host.stream({'type': 'content_block_delta', 'index': 2,
                     'delta': {'type': 'input_json_delta',
                               'partial_json': '{"file_path":'}})
        host.stream({'type': 'content_block_delta', 'index': 2,
                     'delta': {'type': 'input_json_delta',
                               'partial_json': '"/fixture"}'}})


def finish_stream(host, *, with_tool_result=True, with_result=True, activity_notices=False):
    """Close every observed block and stop the message, as the native stream does."""
    host.frame('assistant', [{'type': 'thinking', 'thinking': SEED_THINKING,
                              'signature': 'FINAL-SIGNATURE-NOT-TEXT'}],
               'thinking-final', message_id='fixture-message')
    host.stream({'type': 'content_block_stop', 'index': 0})
    host.frame('assistant', [{'type': 'text', 'text': SEED_TEXT}],
               'text-final', message_id='fixture-message')
    host.stream({'type': 'content_block_stop', 'index': 1})
    host.frame('assistant', [{'type': 'tool_use', 'id': 'fixture-tool', 'name': 'Read',
                              'input': SEED_TOOL_INPUT}],
               'tool-final', message_id='fixture-message')
    host.stream({'type': 'content_block_stop', 'index': 2})
    if activity_notices:
        host.add({'type': 'control_request', 'request_id': 'req-1', 'session_id': UUID,
                  'request': {'subtype': 'can_use_tool', 'tool_name': 'Read',
                              'tool_use_id': 'fixture-tool', 'input': SEED_TOOL_INPUT}})
        host.add({'type': 'system', 'subtype': 'status', 'status': 'waiting_for_permission',
                  'session_id': UUID})
    host.stream({'type': 'message_stop'})
    if with_tool_result:
        host.frame('user', [{'type': 'tool_result', 'tool_use_id': 'fixture-tool',
                             'content': SEED_OUTPUT}], 'tool-result')
    if with_result:
        host.add({'type': 'result', 'uuid': 'result', 'session_id': UUID,
                  'subtype': 'success', 'is_error': False, 'result': SEED_TEXT})


class StoreFacts:
    """Event bytes, cursor lookup and the collector's deletion/coalescing rule."""

    def event_value(self, cursor):
        raw = self.raw.get(cursor)
        if raw is None:
            return None
        try:
            return json.loads(raw.decode('utf-8'))
        except (ValueError, UnicodeError):
            return None

    def cursor_for(self, predicate):
        for event in self.events:
            value = self.event_value(event['cursor'])
            if isinstance(value, dict) and predicate(value):
                return event['cursor']
        raise AssertionError('fixture event not found')

    def collect(self, *, revision=2, reason='finalized_stream_compaction', complete=None):
        """Delete content deltas and earlier thinking notices; publish schema-1 retention."""
        removed, kept, notices = set(), [], []
        for event in self.events:
            value = self.event_value(event['cursor'])
            typ = value.get('type') if isinstance(value, dict) else None
            inner = value.get('event') if typ == 'stream_event' else None
            if isinstance(inner, dict) and inner.get('type') == 'content_block_delta':
                removed.add(event['cursor'])
                continue
            if typ == 'system' and value.get('subtype') == 'thinking_tokens':
                notices.append(event)
                continue
            kept.append(event)
        if notices:
            kept.extend(notices[-1:])
            kept.sort(key=lambda item: int(item['cursor'].rsplit(':', 1)[1]))
            removed.update(event['cursor'] for event in notices[:-1])
        for cursor in removed:
            self.raw.pop(cursor, None)
        self.events = kept
        self.gap = True
        through = max([int(cursor.rsplit(':', 1)[1]) for cursor in removed] or
                      [int(event['cursor'].rsplit(':', 1)[1]) for event in kept] or [0])
        fields = {'rows': True, 'activity': True, 'inputs': True, 'incidents': True,
                  'raw_events': False}
        fields.update(complete or {})
        self.retention = {'schema': 1, 'revision': revision, 'through': through,
                          'reason': reason, 'complete': fields}
        return removed


class WorkingStoreHost(StoreFacts, InertHost):
    """InertHost with cursor-ordered replay, per-page retention and typed raw losses."""

    def __init__(self):
        super().__init__()
        self.record.update(native_retry_active=False, background_unsettled=False,
                           background_tasks={}, pending_escalations=[],
                           silence={'active': False})
        self.retention = None
        self.replay_log = []
        self.raw_errors = {}

    # -- durable replay ---------------------------------------------------------
    def page_gap(self, params):
        if not self.gap:
            return False
        if self.retention is None:
            return True  # an unclassified gap stays a gap
        through = self.retention.get('through', 0)
        return cursor_sequence(params.get('cursor')) < through

    def replay_page(self, params):
        page = replay_page(self, params, gap=self.page_gap(params),
                           retention=self.retention)
        self.replay_log.append(page)
        return page

    def raw_page(self, params):
        raw = self.raw[params['cursor']]
        start, length = params['start'], params['length']
        data = raw[start:start + length]
        return {'base64': base64.b64encode(data).decode(), 'start': start,
                'next_start': start + len(data), 'total': len(raw),
                'has_more': start + len(data) < len(raw)}

    def call(self, method, **params):
        if method in ('replay', 'raw'):
            self.calls.append((method, params))
        if method == 'replay':
            return self.replay_page(params)
        if method == 'raw':
            error = self.raw_errors.get(params.get('cursor'))
            if error is not None:
                raise error
            return self.raw_page(params)
        return super().call(method, **params)


class MultiSessionHost:
    """Two independent sessions with their own events, raw bytes and local revisions."""

    def __init__(self):
        self.hosts = {}
        for execution, native in ((EX, UUID), (EX2, UUID2)):
            host = WorkingStoreHost()
            host.record.update(execution_id=execution, native_uuid=native, generation=1,
                               initialized=True, owner='owned', state='ready', cwd='/fixture',
                               native_retry_active=False, background_unsettled=False,
                               background_tasks={}, pending_escalations=[],
                               silence={'active': False})
            self.hosts[execution] = host
        self.retention = {EX: None, EX2: None}
        self.gap = {EX: False, EX2: False}
        self.replay_log = []
        self.calls = []

    def session(self, execution):
        return self.hosts[execution]

    def page_gap(self, execution, params):
        if not self.gap[execution]:
            return False
        if self.retention[execution] is None:
            return True
        through = self.retention[execution].get('through', 0)
        return cursor_sequence(params.get('cursor')) < through

    def call(self, method, **params):
        self.calls.append((method, params))
        if method == 'health':
            return {'implemented': ['list', 'state', 'replay', 'raw', 'receipt']}
        if method == 'state':
            return copy.deepcopy(self.hosts[params['execution_id']].record)
        if method == 'list':
            return [copy.deepcopy(host.record) for host in self.hosts.values()]
        if method == 'replay':
            execution = params['execution_id']
            prefix = 'store' if execution == EX else 'store2'
            page = replay_page(self.hosts[execution], params,
                               gap=self.page_gap(execution, params),
                               retention=self.retention[execution], prefix=prefix)
            self.replay_log.append(page)
            return page
        if method == 'raw':
            prefix = str(params['cursor']).split(':', 1)[0]
            execution = EX if prefix == 'store' else EX2
            return self.hosts[execution].raw_page(params)
        if method == 'receipt':
            return self.hosts[params['execution_id']].receipts.get(params['message_uuid'])
        raise AssertionError('MUTATION/BODY STORM: ' + method)


class ShortReadRowsHost(RowsHost):
    """Stored rows that report a source-loss diagnostic and ``source_complete=False``."""

    def __init__(self):
        super().__init__()
        self.record.update(native_retry_active=False, background_unsettled=False,
                           background_tasks={}, pending_escalations=[],
                           silence={'active': False})
        self.source_complete = True
        self.source_revision = 4

    def call(self, method, **params):
        result = super().call(method, **params)
        if method == 'rows' and isinstance(result, dict) and 'epoch' in result:
            result['source_complete'] = self.source_complete
            result['source_revision'] = self.source_revision
        return result


class ActivityRowsHost(StoreFacts, RowsHost):
    """Stored rows whose activity-tail replay can report collected deltas (retention)."""

    def __init__(self):
        super().__init__()
        self.record.update(native_retry_active=False, background_unsettled=False,
                           background_tasks={}, pending_escalations=[],
                           silence={'active': False})
        self.record.pop('activity', None)  # let the activity tail's own observations show
        self.retention = None
        self.gap = False
        self.replay_log = []

    def page_gap(self, params):
        if not self.gap:
            return False
        if self.retention is None:
            return True
        through = self.retention.get('through', 0)
        return cursor_sequence(params.get('cursor')) < through

    def call(self, method, **params):
        if method == 'replay':
            self.calls.append((method, params))
            page = replay_page(self, params, gap=self.page_gap(params),
                               retention=self.retention)
            self.replay_log.append(page)
            return page
        return super().call(method, **params)


class CodedStoreHost(ScratchHost):
    """A real scratch Unix socket speaking the host framing for one ``WorkingStoreHost``.

    Unlike the base fixture it can answer a chosen raw cursor with the canonical coded
    Contract C failure envelope (``event_not_retained`` / ``raw_unavailable``).
    """

    def __init__(self, path, store):
        super().__init__(path, record=store.record, receipts=store.receipts)
        self.store = store
        self.answers = {'replay': store.replay_page, 'raw': store.raw_page}

    def serve(self):
        while True:
            try:
                connection, _ = self.server.accept()
            except OSError:
                return
            with connection:
                head = self.exact(connection, 8)
                if head is None:
                    continue
                request = json.loads(self.exact(connection, struct.unpack('!Q', head)[0]))
                method, params = request['method'], request['params']
                self.requests.append((method, params))
                if self.on_request:
                    self.on_request(method)
                error = self.store.raw_errors.get(params.get('cursor')) if method == 'raw' else None
                if error is not None:
                    body = json.dumps(failure_envelope(error)).encode()
                    connection.sendall(struct.pack('!Q', len(body)) + body)
                    continue
                result = self.apply(method, params)
                if method in self.hold:
                    self.released.wait(10)
                    continue
                if method in self.lose:
                    self.lose.remove(method)
                    continue
                body = json.dumps({'ok': True, 'result': result}).encode()
                connection.sendall(struct.pack('!Q', len(body)) + body)


class ClaudeWorkingStoreTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)

    # -- fixture plumbing -------------------------------------------------------
    def facade(self, host):
        reader = live.ClaudeFacade(ClaudeReader([{'id': 'fixture', 'root': self.temp.name}]), host)
        self.addCleanup(reader.claude_list.close)
        return reader

    def address(self, reader):
        row = reader.sessions()['sessions'][0]
        return {'sessionRef': row['sessionRef'], 'scopeRef': row['scopes'][0]['scopeRef']}

    def scratch(self, store):
        self._scratch_count = getattr(self, '_scratch_count', 0) + 1
        path = Path(self.temp.name) / ('host-%d.sock' % self._scratch_count)
        host = CodedStoreHost(path, store).start()
        self.addCleanup(lambda: host.server.fileno() != -1 and host.stop())
        return host

    def wire_facade(self, host):
        reader = live.ClaudeFacade(ClaudeReader([]), live.PaneHostClient(host.path))
        self.addCleanup(reader.claude_list.close)
        return reader

    @staticmethod
    def row_of(page, kind):
        return next(event for event in page['events'] if event['kind'] == kind)

    @staticmethod
    def call_of(row):
        return row['calls'][0]

    def assert_no_send(self, calls):
        self.assertEqual([method for method, _ in calls if method in ('send', 'steer')], [])

    # ---------------------------------------------------------------------------
    def test_live_partials_collected_finals_and_stale_raw(self):
        # (a) Unfinished live stream: prose, thinking and partial tool input, zero loss.
        live_host = WorkingStoreHost()
        seed_conversation(live_host, finish=False)
        live_reader = self.facade(live_host)
        live_page = live_reader.events(**self.address(live_reader))
        self.assertEqual(live_page['status'], 'complete')
        self.assertIs(live_page['sourceComplete'], True)
        self.assertIs(live_page['sourceProgress']['sourceComplete'], True)
        partial_row = self.row_of(live_page, 'assistant')
        self.assertTrue(partial_row['partial'])
        self.assertEqual(partial_row['text'], SEED_TEXT)
        self.assertEqual(partial_row['thinking'][0]['text'], SEED_THINKING)
        self.assertTrue(partial_row['thinking'][0]['streaming'])
        partial_call = self.call_of(partial_row)
        self.assertEqual((partial_call['name'], partial_call['status']),
                         ('Read', 'not-final-fragment'))
        partial_snapshot = live_reader.snapshot(partial_call['callRef'], live_page['fileEpoch'])
        self.assertFalse(partial_snapshot['inputFinal'])
        self.assertEqual(json.loads(partial_snapshot['input']), SEED_TOOL_INPUT)
        activity = live_page['liveState']['activity']
        self.assertEqual((activity['state'], activity['thinkingTokens'], activity['tool']),
                         ('tool', 17, 'Read'))

        # (b) The closed stream keeps every exact final body after the deltas are collected.
        full_host = WorkingStoreHost()
        seed_conversation(full_host, finish=True)
        full_reader = self.facade(full_host)
        full_page = full_reader.events(**self.address(full_reader))
        full_row = self.row_of(full_page, 'assistant')
        full_call = self.call_of(full_row)
        full_snapshot = full_reader.snapshot(full_call['callRef'], full_page['fileEpoch'])
        full_witness = full_reader.witness(full_call['callRef'], full_page['fileEpoch'])
        full_context = full_reader.context(full_page['targetRef'], full_page['indexRevision'])

        collected_host = WorkingStoreHost()
        seed_conversation(collected_host, finish=True, include_deltas=False)
        collected_host.collect(revision=2)
        collected_reader = self.facade(collected_host)
        collected_page = collected_reader.events(**self.address(collected_reader))
        self.assertEqual(collected_page['status'], 'complete')
        self.assertIs(collected_page['sourceComplete'], True)
        collected_row = self.row_of(collected_page, 'assistant')
        collected_call = self.call_of(collected_row)
        collected_snapshot = collected_reader.snapshot(collected_call['callRef'],
                                                       collected_page['fileEpoch'])
        collected_witness = collected_reader.witness(collected_call['callRef'],
                                                     collected_page['fileEpoch'])
        collected_context = collected_reader.context(collected_page['targetRef'],
                                                     collected_page['indexRevision'])
        self.assertEqual(collected_row['text'], full_row['text'])
        self.assertEqual(collected_row['thinking'], full_row['thinking'])
        stable_call = ('block', 'id', 'name', 'inputBytes', 'outputBytes', 'status')
        self.assertEqual([{key: call[key] for key in stable_call} for call in collected_row['calls']],
                         [{key: call[key] for key in stable_call} for call in full_row['calls']])
        stable_snapshot = ('input', 'output', 'inputBytes', 'outputBytes', 'inputFinal', 'status')
        self.assertEqual({key: collected_snapshot[key] for key in stable_snapshot},
                         {key: full_snapshot[key] for key in stable_snapshot})
        self.assertIs(collected_snapshot['inputFinal'], True)
        self.assertEqual(json.loads(collected_snapshot['input']), SEED_TOOL_INPUT)
        self.assertEqual(collected_snapshot['output'], SEED_OUTPUT)
        stable_witness = ('recordHash', 'leafUuid', 'recordUuid', 'sessionUuid', 'scope',
                          'blockIndex', 'callId')
        self.assertEqual({key: collected_witness['identity'][key] for key in stable_witness},
                         {key: full_witness['identity'][key] for key in stable_witness})
        origin = full_host.cursor_for(
            lambda value: value.get('type') == 'stream_event'
            and (value.get('event') or {}).get('type') == 'message_start')
        self.assertEqual(full_witness['identity']['recordHash'],
                         hashlib.sha256(full_host.raw[origin]).hexdigest())
        self.assertEqual(collected_context['text'], full_context['text'])
        self.assertIn('[USER]\nwrite the file', collected_context['text'])
        self.assertIn('[ASSISTANT]\n' + SEED_TEXT, collected_context['text'])

        # (c) An obsolete partial-fragment tick answers typed event_not_retained, with no
        # neighbour bytes, no raw-fallback storm and no Send; then a reselect reaches the final.
        obsolete_host = WorkingStoreHost()
        seed_conversation(obsolete_host, finish=False)
        obsolete_reader = self.facade(obsolete_host)
        obsolete_page = obsolete_reader.events(**self.address(obsolete_reader))
        obsolete_call = self.call_of(self.row_of(obsolete_page, 'assistant'))
        obsolete_cursor = obsolete_host.cursor_for(
            lambda value: value.get('type') == 'stream_event'
            and (value.get('event') or {}).get('type') == 'content_block_delta'
            and (value['event'].get('delta') or {}).get('type') == 'input_json_delta')
        obsolete_host.raw_errors[obsolete_cursor] = coded(
            ValueError('the retained tick is no longer indexed'), EVENT_NOT_RETAINED,
            {'cursor': obsolete_cursor, 'retained': False})
        before = len(obsolete_host.calls)
        with self.assertRaises(ReaderError) as caught:
            obsolete_reader.snapshot(obsolete_call['callRef'], obsolete_page['fileEpoch'])
        error = caught.exception
        self.assertEqual((error.code, error.status), (409, 'stale-epoch'))
        self.assertEqual(error_code(error), EVENT_NOT_RETAINED)
        self.assertNotIn(SEED_TEXT, str(error))
        self.assertNotIn(SEED_OUTPUT, str(error))
        window = obsolete_host.calls[before:]
        self.assertEqual([params.get('cursor') for method, params in window if method == 'raw'],
                         [obsolete_cursor])
        self.assertLessEqual(len([1 for method, _ in window if method == 'replay']), 1,
                             'a typed loss never starts a raw-fallback replay storm')
        self.assert_no_send(obsolete_host.calls)
        finish_stream(obsolete_host)
        obsolete_host.collect(revision=2)
        reselected = obsolete_reader.events(**self.address(obsolete_reader))
        self.assertNotEqual(reselected['fileEpoch'], obsolete_page['fileEpoch'])
        final_call = self.call_of(self.row_of(reselected, 'assistant'))
        final_snapshot = obsolete_reader.snapshot(final_call['callRef'], reselected['fileEpoch'])
        self.assertIs(final_snapshot['inputFinal'], True)
        self.assertEqual(json.loads(final_snapshot['input']), SEED_TOOL_INPUT)
        self.assertEqual(final_snapshot['output'], SEED_OUTPUT)
        self.assert_no_send(obsolete_host.calls)

        # (c, wire) The same obsolete request over a real scratch Unix socket: the coded
        # envelope decodes to the same typed App refusal and the same clean reselect.
        wire_store = WorkingStoreHost()
        seed_conversation(wire_store, finish=False)
        wire_host = self.scratch(wire_store)
        wire_reader = self.wire_facade(wire_host)
        wire_session = wire_reader._ref('session', (EX, 1))
        wire_scope = wire_reader._ref('scope', (EX, 1, 'main'))
        wire_page = wire_reader.events(sessionRef=wire_session, scopeRef=wire_scope)
        wire_call = self.call_of(self.row_of(wire_page, 'assistant'))
        wire_cursor = wire_store.cursor_for(
            lambda value: value.get('type') == 'stream_event'
            and (value.get('event') or {}).get('type') == 'content_block_delta'
            and (value['event'].get('delta') or {}).get('type') == 'input_json_delta')
        wire_store.raw_errors[wire_cursor] = coded(
            ValueError('the retained tick is no longer indexed'), EVENT_NOT_RETAINED,
            {'cursor': wire_cursor, 'retained': False})
        raw_before = len([1 for method, _ in wire_host.requests if method == 'raw'])
        replay_before = len([1 for method, _ in wire_host.requests if method == 'replay'])
        with self.assertRaises(ReaderError) as caught:
            wire_reader.snapshot(wire_call['callRef'], wire_page['fileEpoch'])
        wire_error = caught.exception
        self.assertEqual((wire_error.code, wire_error.status), (409, 'stale-epoch'))
        self.assertEqual(error_code(wire_error), EVENT_NOT_RETAINED)
        self.assertEqual(wire_host.count('send', 'steer'), 0)
        wire_raws = [params.get('cursor') for method, params in wire_host.requests if method == 'raw']
        self.assertEqual(wire_raws[raw_before:], [wire_cursor])
        self.assertLessEqual(len([1 for method, _ in wire_host.requests if method == 'replay'])
                             - replay_before, 1)
        finish_stream(wire_store)
        wire_store.collect(revision=2)
        wire_fresh = wire_reader.events(sessionRef=wire_session, scopeRef=wire_scope)
        self.assertNotEqual(wire_fresh['fileEpoch'], wire_page['fileEpoch'])
        wire_final_call = self.call_of(self.row_of(wire_fresh, 'assistant'))
        wire_final = wire_reader.snapshot(wire_final_call['callRef'], wire_fresh['fileEpoch'])
        self.assertIs(wire_final['inputFinal'], True)
        self.assertEqual(json.loads(wire_final['input']), SEED_TOOL_INPUT)
        self.assertEqual(wire_final['output'], SEED_OUTPUT)
        self.assertEqual(wire_host.count('send', 'steer'), 0)

        # (d) A missing required raw file answers typed raw_unavailable, never a loop.
        missing_host = WorkingStoreHost()
        seed_conversation(missing_host, finish=True)
        missing_reader = self.facade(missing_host)
        missing_page = missing_reader.events(**self.address(missing_reader))
        missing_call = self.call_of(self.row_of(missing_page, 'assistant'))
        missing_cursor = missing_host.cursor_for(
            lambda value: value.get('type') == 'assistant'
            and any(block.get('type') == 'tool_use'
                    for block in value.get('message', {}).get('content', [])))
        missing_host.raw_errors[missing_cursor] = coded(
            ValueError('Required raw data is unavailable.'), RAW_UNAVAILABLE,
            {'cursor': missing_cursor, 'reason': 'missing_file'})
        before = len(missing_host.calls)
        with self.assertRaises(ReaderError) as caught:
            missing_reader.snapshot(missing_call['callRef'], missing_page['fileEpoch'])
        missing_error = caught.exception
        self.assertEqual((missing_error.code, missing_error.status), (502, 'read-failure'))
        self.assertEqual(error_code(missing_error), RAW_UNAVAILABLE)
        window = missing_host.calls[before:]
        self.assertEqual([params.get('cursor') for method, params in window if method == 'raw'],
                         [missing_cursor])
        self.assertLessEqual(len([1 for method, _ in window if method == 'replay']), 1)
        self.assert_no_send(missing_host.calls)

        wire_missing_store = WorkingStoreHost()
        seed_conversation(wire_missing_store, finish=True)
        wire_missing_host = self.scratch(wire_missing_store)
        wire_missing_reader = self.wire_facade(wire_missing_host)
        wire_session = wire_missing_reader._ref('session', (EX, 1))
        wire_scope = wire_missing_reader._ref('scope', (EX, 1, 'main'))
        wire_missing_page = wire_missing_reader.events(sessionRef=wire_session, scopeRef=wire_scope)
        wire_missing_call = self.call_of(self.row_of(wire_missing_page, 'assistant'))
        wire_missing_cursor = wire_missing_store.cursor_for(
            lambda value: value.get('type') == 'assistant'
            and any(block.get('type') == 'tool_use'
                    for block in value.get('message', {}).get('content', [])))
        wire_missing_store.raw_errors[wire_missing_cursor] = coded(
            ValueError('Required raw data is unavailable.'), RAW_UNAVAILABLE,
            {'cursor': wire_missing_cursor, 'reason': 'missing_file'})
        raw_before = len([1 for method, _ in wire_missing_host.requests if method == 'raw'])
        with self.assertRaises(ReaderError) as caught:
            wire_missing_reader.snapshot(wire_missing_call['callRef'],
                                         wire_missing_page['fileEpoch'])
        wire_missing_error = caught.exception
        self.assertEqual((wire_missing_error.code, wire_missing_error.status),
                         (502, 'read-failure'))
        self.assertEqual(error_code(wire_missing_error), RAW_UNAVAILABLE)
        wire_raws = [params.get('cursor') for method, params in wire_missing_host.requests
                     if method == 'raw']
        self.assertEqual(wire_raws[raw_before:], [wire_missing_cursor])
        self.assertEqual(wire_missing_host.count('send', 'steer'), 0)

        # (e) source_complete=False is displayed honestly and never masked by status complete.
        rows_host = ShortReadRowsHost()
        rows_host.user('hello')
        rows_host.frame('assistant', [{'type': 'text', 'text': 'stored answer'}], 'stored-a1')
        rows_host.build()
        rows_host.source_complete = False
        rows_host.projection.diagnostics.append(
            {'cursor': 'store:900', 'status': 'short-read', 'generation': 1, 'revision': 0})
        rows_reader = live.ClaudeFacade(ClaudeReader([]), CheckedClient(rows_host, True))
        self.addCleanup(rows_reader.claude_list.close)
        stored_page = rows_reader.events(**self.address(rows_reader))
        self.assertEqual(stored_page['status'], 'complete')
        self.assertIs(stored_page['sourceComplete'], False, 'status complete never certifies the source')
        self.assertIs(stored_page['sourceProgress']['sourceComplete'], False)
        self.assertEqual([row['status'] for row in stored_page['diagnostics']], ['short-read'])
        self.assertTrue(stored_page['events'])
        stored_context = rows_reader.context(stored_page['targetRef'],
                                             stored_page['indexRevision'])
        self.assertIs(stored_context['sourceComplete'], False)

        short_host = WorkingStoreHost()
        short_host.user('hello')
        broken_cursor = short_host.frame(
            'assistant', [{'type': 'text', 'text': 'unreadable answer'}], 'short-a1')
        short_host.raw_errors[broken_cursor] = ReaderError(
            410, 'short-read', 'short native frame')
        short_reader = self.facade(short_host)
        short_page = short_reader.events(**self.address(short_reader))
        self.assertEqual(short_page['status'], 'complete')
        self.assertIs(short_page['sourceComplete'], False)
        self.assertIs(short_page['sourceProgress']['sourceComplete'], False)
        self.assertIn('short-read', [diagnostic['status'] for diagnostic in short_page['diagnostics']])
        self.assertEqual([event['kind'] for event in short_page['events']], ['user'])
        short_context = short_reader.context(short_page['targetRef'],
                                             short_page['indexRevision'])
        self.assertIs(short_context['sourceComplete'], False)
        self.assertIn('hello', short_context['text'])

    # ---------------------------------------------------------------------------
    def test_replay_index_and_activity_tail_coverage_and_local_revision(self):
        # The frozen coverage predicate: no gap, or schema-1 retention covering the domain.
        predicate = getattr(live, 'replay_complete', None) or getattr(live, '_replay_complete', None)
        self.assertTrue(callable(predicate), 'claude_live owns the frozen replay coverage predicate')
        retention = {'schema': 1, 'revision': 1, 'through': 1,
                     'reason': 'finalized_stream_compaction',
                     'complete': {'rows': True, 'activity': True, 'inputs': True,
                                  'incidents': True, 'raw_events': False}}
        self.assertTrue(predicate({'events': [], 'has_more': False}, 'rows'))
        self.assertTrue(predicate({'gap': True, 'retention': retention}, 'rows'))
        self.assertFalse(predicate({'gap': True, 'retention': dict(retention, schema=99)}, 'rows'))
        self.assertFalse(predicate({'gap': True, 'retention': dict(
            retention, complete=dict(retention['complete'], rows=False))}, 'rows'))
        self.assertFalse(predicate({'gap': True}, 'rows'))
        self.assertFalse(predicate({'gap': True, 'retention': dict(
            retention, complete=dict(retention['complete'], activity=False))}, 'activity'))

        # (a) Own-session source_revision invalidation at the same head and the same epoch,
        # with the unrelated sibling's cached index and fileEpoch left exactly intact.
        host = MultiSessionHost()
        host.session(EX).frame('assistant', [{'type': 'text', 'text': 'EX answer'}], 'ex-a1')
        host.session(EX2).add({'type': 'assistant', 'uuid': 'ex2-a1', 'session_id': UUID2,
                               'parent_tool_use_id': None,
                               'message': {'role': 'assistant',
                                           'content': [{'type': 'text', 'text': 'EX2 answer'}]}})
        prefix_cursors(host.session(EX), 'store')
        prefix_cursors(host.session(EX2), 'store2')
        reader = self.facade(host)
        ex_session = reader._ref('session', (EX, 1))
        ex_scope = reader._ref('scope', (EX, 1, 'main'))
        ex2_session = reader._ref('session', (EX2, 1))
        ex2_scope = reader._ref('scope', (EX2, 1, 'main'))
        first_ex = reader.events(sessionRef=ex_session, scopeRef=ex_scope)
        first_ex2 = reader.events(sessionRef=ex2_session, scopeRef=ex2_scope)
        cached_ex, cached_ex2 = reader.indexes[EX], reader.indexes[EX2]
        epoch_ex, epoch_ex2 = first_ex['fileEpoch'], first_ex2['fileEpoch']
        self.assertEqual([event['text'] for event in first_ex2['events']], ['EX2 answer'])
        # Only EX's local revision advances; its head cursor and retained events stay identical.
        host.retention[EX] = {'schema': 1, 'revision': 2, 'through': 0,
                              'reason': 'finalized_stream_compaction',
                              'complete': {'rows': True, 'activity': True, 'inputs': True,
                                           'incidents': True, 'raw_events': False}}
        mark = len(host.calls)
        with self.assertRaises(ReaderError) as caught:
            reader.events(sessionRef=ex_session, scopeRef=ex_scope, fileEpoch=epoch_ex)
        self.assertEqual((caught.exception.code, caught.exception.status), (409, 'stale-epoch'))
        fresh = reader.events(sessionRef=ex_session, scopeRef=ex_scope)
        self.assertNotEqual(fresh['fileEpoch'], epoch_ex)
        self.assertEqual(fresh['status'], 'complete')
        self.assertIsNot(reader.indexes[EX], cached_ex)
        self.assertEqual([event['text'] for event in fresh['events']], ['EX answer'])
        ex2_again = reader.events(sessionRef=ex2_session, scopeRef=ex2_scope,
                                  fileEpoch=epoch_ex2)
        self.assertEqual(ex2_again['fileEpoch'], epoch_ex2)
        self.assertIs(reader.indexes[EX2], cached_ex2, 'an unrelated sid collects nothing')
        ex2_replays = [params.get('cursor') for method, params in host.calls[mark:]
                       if method == 'replay' and params.get('execution_id') == EX2]
        self.assertTrue(ex2_replays)
        self.assertTrue(all(cursor not in (None, 'store2:0') for cursor in ex2_replays),
                        'the unrelated index never replays from the beginning')

        # (b) Schema-1 rows coverage is accepted on an explicit gap; unknown schema, an
        # unclassified gap and conversation_forgotten stay unavailable.
        accepted = WorkingStoreHost()
        accepted.user('hello')
        accepted.frame('assistant', [{'type': 'text', 'text': 'answer'}], 'accepted-a1')
        accepted.gap = True
        accepted.retention = copy.deepcopy(retention)
        accepted_reader = self.facade(accepted)
        accepted_page = accepted_reader.events(**self.address(accepted_reader))
        self.assertEqual(accepted_page['status'], 'complete')
        self.assertEqual([event['kind'] for event in accepted_page['events']],
                         ['user', 'assistant'])
        for label, value in (
                ('unknown-schema', dict(retention, schema=99)),
                ('unclassified-gap', None),
                ('conversation-forgotten', dict(
                    retention, reason='conversation_forgotten',
                    complete=dict(retention['complete'], rows=False)))):
            with self.subTest(coverage=label):
                host = WorkingStoreHost()
                host.user('hello')
                host.frame('assistant', [{'type': 'text', 'text': 'answer'}], 'gap-a1')
                host.gap = True
                host.retention = copy.deepcopy(value) if value is not None else None
                reader = self.facade(host)
                with self.assertRaises(ReaderError) as caught:
                    reader.events(**self.address(reader))
                self.assertEqual((caught.exception.code, caught.exception.status),
                                 (409, 'gap'))

        # (c) The stored-rows activity tail replays only retained events and preserves the
        # completed endpoint and pending permission; unknown coverage clears both.
        activity_host = ActivityRowsHost()
        seed_conversation(activity_host, finish=True, include_deltas=True,
                          with_tool_result=False, with_result=False,
                          activity_notices=True, times=True)
        activity_host.build()
        activity_reader = live.ClaudeFacade(ClaudeReader([]), CheckedClient(activity_host, True))
        self.addCleanup(activity_reader.claude_list.close)
        before_page = activity_reader.events(**self.address(activity_reader))
        before_index = activity_reader.indexes[EX]
        self.assertIsInstance(before_index, live.RowsIndex)
        before_activity = copy.deepcopy(before_index.activity[1])
        before_permissions = dict(before_index.permission_requests)
        self.assertEqual(before_activity['thinkingTokens'], 42)
        self.assertEqual(before_activity['state'], 'permission')
        self.assertIsNotNone(before_activity['lastEventAt'])
        self.assertEqual(before_permissions, {(1, 'req-1'): 'Read'})
        self.assertEqual({key: before_page['liveState']['activity'][key] for key in ACTIVITY_KEYS},
                         {key: before_activity[key] for key in ACTIVITY_KEYS})
        removed = activity_host.collect(revision=2)
        self.assertTrue(removed)
        activity_host.replay_log.clear()
        after_page = activity_reader.events(**self.address(activity_reader))
        after_index = activity_reader.indexes[EX]
        after_activity = copy.deepcopy(after_index.activity[1])
        self.assertEqual({key: after_activity[key] for key in ACTIVITY_KEYS},
                         {key: before_activity[key] for key in ACTIVITY_KEYS})
        self.assertEqual(dict(after_index.permission_requests), before_permissions)
        self.assertEqual({key: after_page['liveState']['activity'][key] for key in ACTIVITY_KEYS},
                         {key: before_page['liveState']['activity'][key] for key in ACTIVITY_KEYS})
        replayed = {event['cursor'] for page in activity_host.replay_log
                    for event in page['events']}
        self.assertTrue(replayed)
        self.assertFalse(replayed & removed,
                         'the activity tail replays zero content-delta representatives')
        through = activity_host.retention['through']
        for label, value in (
                ('unknown-schema', dict(retention, through=through, schema=99)),
                ('unclassified-gap', None),
                ('activity-not-complete', dict(
                    retention, through=through,
                    complete=dict(retention['complete'], activity=False)))):
            with self.subTest(activity=label):
                activity_host.gap = True
                activity_host.retention = copy.deepcopy(value) if value is not None else None
                page = activity_reader.events(**self.address(activity_reader))
                index = activity_reader.indexes[EX]
                self.assertEqual(page['liveState']['activity']['state'], 'unknown')
                self.assertIsNone(page['liveState']['activity']['thinkingTokens'])
                self.assertEqual(dict(index.permission_requests), {})
                self.assertNotIn(1, index.activity)

        # (d) A metadata-only v2 incident renders without asking for its private raw payload.
        incident_reader = live.ClaudeFacade(ClaudeReader([]), InertHost())
        self.addCleanup(incident_reader.claude_list.close)
        state = {'execution_id': EX, 'generation': 1, 'pending_escalations': ['incident-1']}
        calls = []

        def incident_call(method, **params):
            calls.append((method, params))
            self.assertEqual(method, 'incident')
            self.assertNotIn('request_raw', params)
            return {'category': 'permission_request', 'time': 1792000000.0,
                    'detail': {'request_ref': {'cursor': 'store:41', 'path': ['request'], 'sha256': 'a' * 64},
                               'disclosure': 'Bash needs permission'}}

        with patch.object(incident_reader, '_call', side_effect=incident_call):
            shown = incident_reader._open_incidents(state)
        self.assertEqual(calls, [('incident', {'execution_id': EX,
                                               'incident_id': 'incident-1'})])
        self.assertEqual(shown[0]['incidentId'], 'incident-1')
        self.assertIn('Bash needs permission', shown[0]['summary'])
        self.assertNotIn('request_raw', json.dumps(shown))


if __name__ == '__main__':
    unittest.main()
