"""U1.1: a slow Claude host (Monday's ~0.26 s per call) never decides whether Dan can select a Manager.

Every host call charges a deterministic fake clock patched into claude_live; nothing sleeps in real time
and no production socket or process is touched."""
import json
import time
import unittest
from http.server import ThreadingHTTPServer
import threading
import http.client
from unittest.mock import patch

from test_claude_live import EX
from test_claude_rows_pane import RowsHost, CheckedClient
import claude_live as live
import server
from claude_reader import ClaudeReader, ReaderError

MONDAY = 0.26  # seconds per host call while the host loop was pinned (2026-10-26)


class SlowClock:
    def __init__(self, now=1000.0):
        self.now = now

    def monotonic(self):
        return self.now

    def time(self):
        return self.now

    def __getattr__(self, name):
        return getattr(time, name)


class SlowHost(RowsHost):
    """RowsHost whose every call costs `per_call` seconds of the fake clock, like a pinned host loop."""

    def __init__(self, clock, per_call=MONDAY):
        super().__init__()
        self.clock, self.per_call = clock, per_call
        self.record['initialized'] = True  # a ready, initialized registered Manager

    def call(self, method, **params):
        self.clock.now += self.per_call
        return super().call(method, **params)


def seeded(clock, rows=100):
    host = SlowHost(clock)
    host.user('Dan')
    for n in range(rows - 1):
        host.frame('assistant', [{'type': 'text', 'text': 'answer ' + str(n)}], 'a' + str(n))
    host.build()
    return host


class SlowHostSelectionTests(unittest.TestCase):
    def setUp(self):
        self.clock = SlowClock()
        self.host = seeded(self.clock)
        self.reader = live.ClaudeFacade(ClaudeReader([]), CheckedClient(self.host))
        self.row = self.reader.sessions()['sessions'][0]

    def timed(self, fn, **kwargs):
        self.host.calls.clear()
        start = self.clock.now
        with patch.object(live, 'time', self.clock):
            result = fn(**kwargs)
        return result, self.clock.now - start, [method for method, _ in self.host.calls]

    def test_selection_is_one_exact_state_read_within_a_second_on_monday_host(self):
        result, elapsed, calls = self.timed(self.reader.target_authority, targetRef=self.row['targetRef'])
        self.assertEqual(calls, ['state'])
        self.assertLess(elapsed, 1)
        info = result['targetInfo']
        self.assertEqual((result['status'], info['status'], result['targetRef']), ('authority', 'authority', self.row['targetRef']))
        self.assertEqual((info['executionId'], info['generation'], info['role'], info['source']), (EX, 1, 'Manager', 'host'))
        self.assertEqual((info['capabilities']['nativeInput'], info['capabilities']['controls'], info['lifecycle']), (True, True, 'live'))
        self.assertEqual([info[k] for k in ('leafRef', 'fileEpoch', 'leafUuid', 'contextIdentity')], [None] * 4)
        self.assertEqual((info['sessionRef'], info['scopeRef']), (self.row['sessionRef'], self.row['scopes'][0]['scopeRef']))
        # The same authority a history read's target carries, field for field (its history fields aside).
        page = self.reader.events(targetRef=self.row['targetRef'])
        history = {'leafRef', 'fileEpoch', 'leafUuid', 'contextIdentity', 'status', 'liveState'}
        self.assertEqual({k: v for k, v in info.items() if k not in history},
                         {k: v for k, v in page['targetInfo'].items() if k not in history})

    def test_the_history_read_it_replaces_cannot_finish_inside_the_12s_budget_on_that_host(self):
        _, elapsed, calls = self.timed(self.reader.events, targetRef=self.row['targetRef'])
        self.assertGreater(elapsed, 12)  # the browser's 12 s selection budget was spent on history
        self.assertGreater(calls.count('raw'), 30)

    def test_session_form_mints_the_authority_kind_fresh_state_proves(self):
        scope = self.row['scopes'][0]['scopeRef']
        result, elapsed, calls = self.timed(self.reader.target_authority, sessionRef=self.row['sessionRef'], scopeRef=scope)
        self.assertEqual((calls, result['targetRef']), (['state'], self.row['targetRef']))
        self.host.record.update(state='collected', owner='gone', close_reason='collected')
        ended, _, _ = self.timed(self.reader.target_authority, sessionRef=self.row['sessionRef'], scopeRef=scope)
        self.assertNotEqual(ended['targetRef'], self.row['targetRef'])
        self.assertEqual((ended['targetInfo']['archived'], ended['targetInfo']['authority']), (True, 'archived'))
        # The live ref of an ended session refuses exactly as its history read does.
        with self.assertRaises(ReaderError) as refused:
            self.reader.target_authority(targetRef=self.row['targetRef'])
        self.assertEqual((refused.exception.code, refused.exception.status), (409, 'exit'))

    def test_generation_and_addressing_stay_exact(self):
        self.host.record['generation'] = 2
        with self.assertRaises(ReaderError) as stale:
            self.reader.target_authority(targetRef=self.row['targetRef'])
        self.assertEqual(stale.exception.status, 'stale-generation')
        for kwargs, status in (({}, 'schema'), ({'targetRef': self.row['targetRef'], 'sessionRef': self.row['sessionRef']}, 'schema'),
                               ({'sessionRef': self.row['sessionRef']}, 'schema'), ({'targetRef': 'x' * 32}, 'history-target')):
            with self.subTest(kwargs=sorted(kwargs)), self.assertRaises(ReaderError) as error:
                self.reader.target_authority(**kwargs)
            self.assertEqual(error.exception.status, status)


class LivePollTests(unittest.TestCase):
    def test_live_poll_asks_the_host_for_live_records_and_still_filters_terminal_ones(self):
        host = seeded(SlowClock(), rows=2)
        reader = live.ClaudeFacade(ClaudeReader([]), CheckedClient(host))
        for flag, sent in ((True, {'summary': True, 'live': True}), (False, {'summary': True})):
            host.calls.clear()
            reader.sessions(live=flag)
            self.assertEqual([p for m, p in host.calls if m == 'list'], [sent])
        # A host that ignores `live` (today's) answers its ended records too: the pane's rule still drops them.
        host.record.update(state='exited', owner='gone', exit_code=0)
        self.assertEqual(reader.sessions(live=True)['sessions'], [])
        self.assertEqual(len(reader.sessions()['sessions']), 1)


class TargetRouteTests(unittest.TestCase):
    def setUp(self):
        self.host = seeded(SlowClock(), rows=3)
        self.reader = live.ClaudeFacade(ClaudeReader([]), CheckedClient(self.host))
        self.httpd = ThreadingHTTPServer(('127.0.0.1', 0), server.Handler)
        self.httpd.claude_reader = self.reader
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.thread.start()

    def tearDown(self):
        self.httpd.shutdown(); self.httpd.server_close(); self.thread.join()

    def get(self, route):
        connection = http.client.HTTPConnection('127.0.0.1', self.httpd.server_address[1], timeout=15)
        connection.request('GET', route)
        response = connection.getresponse()
        body = json.loads(response.read())
        connection.close()
        return response.status, body

    def test_route_answers_authority_and_hands_native_handles_back_to_their_history_read(self):
        row = self.reader.sessions()['sessions'][0]
        code, body = self.get('/api/claude/target?targetRef=' + row['targetRef'])
        self.assertEqual((code, body['status'], body['targetInfo']['executionId']), (200, 'authority', EX))
        self.host.calls.clear()
        code, body = self.get('/api/claude/target?sessionRef=' + row['sessionRef'] + '&scopeRef=' + row['scopes'][0]['scopeRef'])
        self.assertEqual((code, body['targetRef'], [m for m, _ in self.host.calls]), (200, row['targetRef'], ['state']))
        code, body = self.get('/api/claude/target?targetRef=' + 'n' * 32)
        self.assertEqual((code, body['status']), (409, 'history-target'))
        code, body = self.get('/api/claude/target?leafRef=' + 'n' * 32)
        self.assertEqual((code, body['status']), (400, 'schema'))


if __name__ == '__main__':
    unittest.main()
