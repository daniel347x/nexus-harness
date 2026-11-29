"""The lean outline of an events page (lean_rows; ?lean=1 on the Claude and OpenCode events routes) for the rounds map."""
import scratch_settings
import copy
import importlib.util
import json
import pathlib
import sys
import threading
import unittest
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer
from urllib.parse import urlencode

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
import lean_rows  # noqa: E402

spec = importlib.util.spec_from_file_location("lean_rows_pane", pathlib.Path(__file__).resolve().parents[1] / "server.py")
pane = importlib.util.module_from_spec(spec)
spec.loader.exec_module(pane)

STAR = {'key': 'item:claude:cc-11111111-1111-4111-8111-111111111111@msg_01', 'ref': 'opaque-ref-1'}
CALL_STAR = {'key': 'item:claude:cc-11111111-1111-4111-8111-111111111111@msg_01/toolu_01', 'ref': 'opaque-ref-2'}


def host_page(stars=True):
    """A Claude host page as ClaudeFacade.events builds it: rows, then the page's extras."""
    star = (lambda value: {'star': value}) if stars else (lambda value: {})
    events = [
        {'seq': 40, 'recordRef': 'r40', 'uuid': 'u40', 'kind': 'user', 'scope': 'main', 'status': 'stored', 'text': 'D' * 5000,
         'textBytes': 5000, 'calls': [], 'orphanResults': [], 'thinking': [], 'partial': False, 'time': 1760000040.5, 'source': 'host',
         'generation': 1, 'provenance': 'host-durable-feed', 'replays': 0, 'replayGenerations': [], **star(STAR)},
        {'seq': 41, 'recordRef': 'r41', 'uuid': 'u41', 'kind': 'assistant', 'scope': 'main', 'status': 'stored', 'text': '',
         'calls': [{'block': 1, 'id': 'toolu_01', 'name': 'Bash', 'callRef': 'cr41', 'input': {'command': 'x' * 9000},
                    'previewData': {'command': 'x' * 300}, 'inputBytes': 9000, 'outputBytes': 70000, 'status': 'stored',
                    'time': 1, 'resultTime': 2, **star(CALL_STAR)}],
         'thinking': [{'blockIndex': 0, 'text': 'T' * 8000, 'textBytes': 8000, 'availability': 'stored', 'streaming': False}],
         'partial': False, 'time': 1760000041, 'model': 'claude-opus-5-5'},
        {'seq': 42, 'recordRef': 'r42', 'uuid': 'u42', 'kind': 'result', 'scope': 'main', 'status': 'stored', 'text': 'Done.',
         'calls': [], 'thinking': [], 'partial': False, 'time': 1760000042,
         'receipt': {'subtype': 'success', 'is_error': False, 'origin': {'kind': 'task-notification', 'runId': 'run-1'}, 'task_acceptance': 'unjudged'}},
        {'seq': 43, 'recordRef': 'r43', 'uuid': 'u43', 'kind': 'task', 'scope': 'main', 'status': 'stored',
         'text': 'Native task observation\ndescription: Doorbell', 'calls': [], 'thinking': [], 'partial': False, 'time': 1760000043, 'runId': 'run-1'},
    ]
    return {'schemaVersion': 1, 'backend': 'claude', 'source': 'host', 'role': 'Manager', 'executionId': 'cc-x', 'generation': 1,
            'sessionRef': 'sess-1', 'scopeRef': 'scope-1', 'leafRef': 'leaf-1', 'fileEpoch': 'epoch-1', 'targetRef': 'target-1',
            'events': events, 'branches': [], 'traces': [], 'diagnostics': [{'offset': 1}], 'incidents': [], 'liveState': {'busy': True},
            'status': 'complete', 'change': 'snapshot', 'hasMore': True, 'rowsAhead': True, 'nextCursor': 'next-1', 'deltaCursor': 'delta-1',
            'eventUpdates': [], 'summaryUpdates': [], 'subagentActivity': [{'x': 1}], 'subagents': [], 'contextReadout': {'usedTokens': 5},
            'sourceProgress': {'indexedBytes': 9}, 'indexRevision': 7, 'snapshotRevision': 7, 'indexLimit': None, 'rowSource': 'host',
            'rowsUnreadable': False, 'indexingContinuation': None}


class LeanProjectionTests(unittest.TestCase):
    def test_rows_keep_position_and_round_fields_text_cut_bodies_gone_star_copied(self):
        page = host_page()
        before = copy.deepcopy(page)
        lean = lean_rows.lean_page(page)
        self.assertEqual(page, before, 'the reader\'s page is never altered')
        self.assertTrue(lean['lean'])
        self.assertEqual([e['seq'] for e in lean['events']], [40, 41, 42, 43])
        user, tools, result, task = lean['events']
        self.assertEqual(user['text'], 'D' * lean_rows.TEXT_CUT)
        self.assertEqual({k: user[k] for k in ('uuid', 'kind', 'time', 'partial', 'recordRef')},
                         {'uuid': 'u40', 'kind': 'user', 'time': 1760000040.5, 'partial': False, 'recordRef': 'r40'})
        self.assertIs(user['star'], page['events'][0]['star'], 'the row star is copied as is')
        self.assertEqual(user['textBytes'], 5000, 'the byte count survives the cut text')
        self.assertEqual(tools['calls'], [{'block': 1, 'id': 'toolu_01', 'name': 'Bash', 'star': CALL_STAR}])
        self.assertEqual(tools['thinking'], [{'blockIndex': 0, 'availability': 'stored', 'streaming': False, 'textBytes': 8000,
                                              'text': 'T' * lean_rows.THINKING_CUT}])
        self.assertEqual(result['receipt'], page['events'][2]['receipt'])
        self.assertEqual(task['runId'], 'run-1')
        for row in lean['events']:
            self.assertFalse({'orphanResults', 'source', 'generation', 'provenance', 'replays', 'model'} & set(row))
        self.assertLess(len(json.dumps(lean)), len(json.dumps(page)) // 4)

    def test_turn_end_and_unavailable_bodies_survive_the_projection(self):
        page = host_page()
        # An exact OpenCode round boundary, and a body too large to send (text null, bytes kept).
        page['events'][1]['turnEnd'] = 'succeeded'
        page['events'][2]['text'] = None
        lean = lean_rows.lean_page(page)
        self.assertEqual(lean['events'][1]['turnEnd'], 'succeeded')
        self.assertIsNone(lean['events'][2]['text'])
        self.assertNotIn('textEnd', lean['events'][2])
        self.assertNotIn('turnEnd', lean['events'][0], 'only rows that carry one keep it')

    def test_page_keeps_identity_and_paging_and_drops_host_extras(self):
        lean = lean_rows.lean_page(host_page())
        for key in ('schemaVersion', 'backend', 'source', 'role', 'executionId', 'generation', 'sessionRef', 'scopeRef', 'fileEpoch',
                    'status', 'change', 'hasMore', 'rowsAhead', 'nextCursor'):
            self.assertEqual(lean[key], host_page()[key], key)
        for key in ('subagentActivity', 'subagents', 'contextReadout', 'sourceProgress', 'diagnostics', 'incidents', 'liveState',
                    'deltaCursor', 'eventUpdates', 'summaryUpdates', 'targetRef', 'leafRef', 'branches', 'traces'):
            self.assertNotIn(key, lean)

    def test_a_cut_text_keeps_its_end_for_the_preview_and_a_whole_one_has_none(self):
        long = 'Start of the message. ' + 'x' * 3000 + ' The closing words.'
        page = {**host_page(), 'events': [{**host_page()['events'][0], 'text': long},
                                          {**host_page()['events'][0], 'seq': 44, 'text': 'S' * lean_rows.TEXT_CUT},
                                          {**host_page()['events'][0], 'seq': 45, 'text': None}]}
        cut, whole, none = lean_rows.lean_page(page)['events']
        self.assertEqual(cut['text'], long[:lean_rows.TEXT_CUT])
        self.assertEqual(cut['textEnd'], long[-lean_rows.TEXT_END:])
        self.assertTrue(cut['textEnd'].endswith(' The closing words.'))
        self.assertEqual(whole['text'], 'S' * lean_rows.TEXT_CUT)
        self.assertNotIn('textEnd', whole, 'a text that fits is whole: no end piece')
        self.assertNotIn('textEnd', none)

    def test_no_star_is_never_invented(self):
        lean = lean_rows.lean_page(host_page(stars=False))
        self.assertTrue(all('star' not in row for row in lean['events']))
        self.assertEqual(lean['events'][1]['calls'], [{'block': 1, 'id': 'toolu_01', 'name': 'Bash'}])
        none = lean_rows.lean_page({**host_page(), 'events': [{**host_page()['events'][0], 'star': None}]})
        self.assertIsNone(none['events'][0]['star'])

    def test_keeps_stamped_semantics_across_preview_cut_without_changing_lean_shape(self):
        from conversation_rows import limit_row, make_row_record
        from item_keys import claude_session, stamp_refs, stamp_row

        page = host_page(stars=False)
        text = ' ' * 2000 + 'Genuine reply in the middle.' + ' ' * 600
        raw = {**page['events'][1], 'text': text, 'textBytes': len(text.encode()),
               'originKind': 'assistant'}
        stamped = copy.deepcopy(raw)
        stamp_row(stamped, claude_session('11111111-1111-4111-8111-111111111111'), 'msg_01')
        stamp_refs({**page, 'events': [stamped]}, 'claude', [page['sessionRef'], page['scopeRef']])
        stamped.update(make_row_record(stamped, alias='fixture-native-alias'))
        unstamped = {**raw, 'partial': True}
        unstamped.update(make_row_record(unstamped))
        legacy = {**raw, 'partial': True}
        limited = limit_row(stamped, body_bytes=9 * 1024 * 1024, limit_bytes=8 * 1024 * 1024)

        self.assertEqual(stamped['star']['key'], STAR['key'])
        self.assertEqual(stamped['calls'][0]['star']['key'], CALL_STAR['key'])
        self.assertEqual(stamped['prose'], {'availability': 'stored', 'hasProse': True})
        self.assertEqual(limited['prose'], {'availability': 'unavailable', 'hasProse': True})

        pair = ('semanticKind', 'prose')
        old_page = ('schemaVersion', 'backend', 'source', 'role', 'executionId', 'generation', 'sessionRef',
                    'scopeRef', 'fileEpoch', 'status', 'change', 'hasMore', 'rowsAhead', 'nextCursor')
        old_row = ('seq', 'uuid', 'recordRef', 'kind', 'scope', 'status', 'time', 'partial', 'isMeta',
                   'receipt', 'runId', 'star', 'turnEnd', 'textBytes')
        actual_facts = []
        for full in (stamped, unstamped, legacy, limited):
            whole = {**page, 'events': [full]}
            before = copy.deepcopy(whole)
            projected = lean_rows.lean_page(whole)
            self.assertEqual(whole, before, 'lean projection must not alter its input')
            self.assertEqual({key: value for key, value in projected.items() if key != 'events'},
                             {**{key: page[key] for key in old_page}, 'lean': True})
            lean, = projected['events']
            expected = {key: full[key] for key in old_row if key in full}
            expected['text'] = None if full['text'] is None else ' ' * 2000
            if full['text'] is not None:
                expected['textEnd'] = ' ' * 600
            expected['calls'] = [{key: full['calls'][0][key] for key in ('id', 'block', 'name', 'star')
                                  if key in full['calls'][0]}]
            expected['thinking'] = [{key: block[key] for key in ('blockIndex', 'availability', 'streaming', 'textBytes')
                                     if key in block} | {'text': block.get('text', '')[:120]}
                                    for block in full['thinking']]
            self.assertEqual({key: value for key, value in lean.items() if key not in pair}, expected)
            if full is unstamped or full is legacy:
                self.assertNotIn('star', lean)
                self.assertNotIn('star', lean['calls'][0])
            actual_facts.append({key: lean[key] for key in pair if key in lean})

        self.assertEqual(actual_facts, [
            {key: full[key] for key in pair if key in full}
            for full in (stamped, unstamped, legacy, limited)
        ], 'only the supplied C2 pair joins the old lean fields, including prose omitted from both edges')

    def test_odd_rows_stay_safe(self):
        page = {'schemaVersion': 1, 'backend': 'opencode', 'source': 'opencode', 'sessionRef': 'ses_x', 'scopeRef': 'main',
                'events': [{'seq': 0, 'kind': 'synthetic', 'text': None, 'calls': 'not-a-list', 'thinking': None, 'isMeta': True}, 'junk']}
        lean = lean_rows.lean_page(page)
        self.assertEqual(lean['events'], [{'seq': 0, 'kind': 'synthetic', 'isMeta': True, 'text': None}])


class FakeClaudeReader:
    """Not a ClaudeFacade: the pane's native-history path, one page per read."""
    def __init__(self):
        self.calls, self.target = [], True

    def events(self, **args):
        self.calls.append(args)
        page = host_page()
        if not self.target:
            page.pop('targetRef')  # a whole page with a target would also read the native target (not this test's)
        return page

    def _unused(self, **args):
        raise AssertionError('only events is read here')

    sessions = subagents = context = artifact = snapshot = _unused


class FakeOpenCodeReader:
    def __init__(self):
        self.calls = []

    def events(self, **args):
        self.calls.append(args)
        page = host_page()
        return {**page, 'backend': 'opencode', 'source': 'opencode', 'sessionRef': args['id'], 'scopeRef': 'main'}


class LeanRouteTests(unittest.TestCase):
    def setUp(self):
        class QuietHandler(pane.Handler):
            def log_message(self, *args):
                pass
        self.server = ThreadingHTTPServer(('127.0.0.1', 0), QuietHandler)
        self.server.claude_reader = FakeClaudeReader()
        self.server.opencode_conversation = FakeOpenCodeReader()
        thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        self.origin = 'http://127.0.0.1:' + str(self.server.server_address[1])

    def get(self, path):
        req = urllib.request.Request(self.origin + path, headers={'Origin': self.origin})
        try:
            response = urllib.request.urlopen(req, timeout=10)
        except urllib.error.HTTPError as error:
            response = error
        with response:
            return response.code, json.loads(response.read())

    def test_claude_events_lean_is_projected_after_the_read_and_never_reaches_the_reader(self):
        code, page = self.get('/api/claude/events?' + urlencode({'sessionRef': 'sess-1', 'scopeRef': 'scope-1', 'fromSeq': 0, 'lean': 1}))
        self.assertEqual(code, 200, page)
        self.assertEqual(page, json.loads(json.dumps(lean_rows.lean_page(host_page()))))
        self.assertEqual(self.server.claude_reader.calls, [{'sessionRef': 'sess-1', 'scopeRef': 'scope-1', 'fromSeq': 0}])
        self.assertNotIn('targetInfo', page)
        self.server.claude_reader.target = False
        code, full = self.get('/api/claude/events?' + urlencode({'sessionRef': 'sess-1', 'scopeRef': 'scope-1', 'fromSeq': 0}))
        self.assertEqual(code, 200)
        self.assertNotIn('lean', full)
        self.assertEqual(full['events'][1]['calls'][0]['input'], host_page()['events'][1]['calls'][0]['input'], 'without lean the page is whole')

    def test_opencode_events_lean_is_projected_after_the_read(self):
        code, page = self.get('/api/opencode/events?' + urlencode({'id': 'ses_abcdefgh12', 'fromSeq': 100, 'lean': 1}))
        self.assertEqual(code, 200, page)
        self.assertTrue(page['lean'])
        self.assertEqual(page['sessionRef'], 'ses_abcdefgh12')
        self.assertEqual(self.server.opencode_conversation.calls, [{'id': 'ses_abcdefgh12', 'fromSeq': 100}])
        self.assertEqual(page['events'][0]['star'], STAR)

    def test_any_other_lean_value_is_a_schema_error_like_an_unknown_field(self):
        for path in ('/api/claude/events?' + urlencode({'sessionRef': 's', 'scopeRef': 'c', 'lean': 2}),
                     '/api/opencode/events?' + urlencode({'id': 'ses_abcdefgh12', 'lean': 'yes'}),
                     '/api/claude/sessions?' + urlencode({'lean': 1})):
            code, error = self.get(path)
            self.assertEqual((code, error.get('status')), (400, 'schema'), path)
        self.assertEqual(self.server.claude_reader.calls, [])
        self.assertEqual(self.server.opencode_conversation.calls, [])


if __name__ == '__main__':
    unittest.main()
