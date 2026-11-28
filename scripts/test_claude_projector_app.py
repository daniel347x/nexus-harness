"""Line R1 (contract [ap:8QQOSQ] R1.9 item 2; clarification [ap:BQKQDF] 71): the Manager App's own reader, ClaudeFacade
through the pane's HTTP routes, over a file-mode scratch host's four row verbs. During a burst, polls alternate between
host rows (complete but trailing), the replay fallback (the set answered queued) and host rows again, with each delta
cursor minted on one path and presented on the next: no row is lost or doubled. Nothing under transcription-pane/ is
edited; its test fixtures are imported (the pane's InertHost answers everything but the four row verbs)."""
from pathlib import Path
import sys

PANE = Path(__file__).resolve().parents[1] / 'transcription-pane'
for path in (PANE, PANE / 'tests'):
    if str(path) not in sys.path:
        sys.path.insert(0, str(path))

import scratch_settings  # noqa: E402,F401  (first: the pane's tests never read live settings)
import json  # noqa: E402
import tempfile  # noqa: E402
import threading  # noqa: E402
import time  # noqa: E402
import unittest  # noqa: E402
from http.server import ThreadingHTTPServer  # noqa: E402
from unittest.mock import patch  # noqa: E402

import claude_live as live  # noqa: E402
import server  # noqa: E402
import test_claude_live as fixtures  # noqa: E402
from claude_reader import ClaudeReader  # noqa: E402
from test_claude_rows_pane import CheckedClient, RowsHost  # noqa: E402

from claude_headless import projector  # noqa: E402
from claude_headless.store import private_dir  # noqa: E402
from test_claude_projector_identity import SID, close, host_in, project  # noqa: E402

FAMILY = ('rows', 'rows_changed', 'row_witnesses', 'row_diagnostics')
assert fixtures.UUID == SID


class FileRowsHost(RowsHost):
    """The pane's fake host, whose four row verbs are a real file-mode scratch host's, fed the same events."""

    def __init__(self, real):
        super().__init__()
        self.real, self.fed, self.enabled = real, 0, True

    def sync(self):
        store = self.real.store
        for mid, receipt in self.receipts.items():
            store.put('receipts', SID, receipt, mid)
        for event in self.events[self.fed:]:
            raw = self.raw.get(event['cursor'])
            with store.batch():
                offset = None
                if raw is not None:
                    private_dir(store.path(SID, event['generation'], 'stdout').parent)
                    offset = store.append_bytes(SID, event['generation'], 'stdout', raw)
                cursor = store.event(SID, event['generation'], event['kind'], event['detail'], event['stream'], offset,
                                     len(raw) if raw is not None else None, time.time(), _frame=raw)
            assert cursor == event['cursor']
            self.fed += 1

    def call(self, method, **params):
        if method in FAMILY:
            self.calls.append((method, params))
            return json.loads(json.dumps(getattr(self.real, method)(**params)))
        return super().call(method, **params)


class AlternatingPathTests(unittest.TestCase):
    request, page, address = fixtures.LiveTests.request, fixtures.LiveTests.page, fixtures.LiveTests.address

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.real = host_in(Path(self.temp.name) / 'host', 'file')
        self.host = FileRowsHost(self.real)
        self.reader = live.ClaudeFacade(ClaudeReader([{'id': 'fixture', 'root': self.temp.name}]),
                                        CheckedClient(self.host, True))
        self.httpd = ThreadingHTTPServer(('127.0.0.1', 0), server.Handler)
        self.httpd.claude_reader = self.reader
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.thread.start()
        self.port = self.httpd.server_address[1]

    def tearDown(self):
        self.httpd.shutdown()
        self.httpd.server_close()
        self.thread.join()
        close(self.real)
        self.temp.cleanup()

    def burst(self, start, count):
        for n in range(start, start + count):
            self.host.frame('assistant', [{'type': 'text', 'text': f'answer {n}'}], f'a{n}')
        self.host.sync()

    def poll(self, address, cursor, screen, log):
        """One poll as the viewer makes it, followed through its continuations. A 409 stale-epoch (a cursor minted on
        the other path, claude_live.events' cross-mode rule) is the viewer's resync: it reloads from fromSeq 0 and
        replaces what it shows. Otherwise each new row lands once: a row already on screen is never added again."""
        from urllib.parse import urlencode
        code, _, page = self.request('/api/claude/events?' + urlencode({**address, 'cursor': cursor}))
        if code == 409:
            self.assertEqual(page.get('status'), 'stale-epoch', page)
            log.append('resync')
            page = self.page({**address, 'fromSeq': 0})
            screen.clear()
        else:
            self.assertEqual(code, 200, page)
        log.append(page['rowSource'])
        while True:
            for event in page['events']:
                self.assertNotIn(event['seq'], screen, 'a row was delivered twice')
                screen[event['seq']] = event.get('text')
            for event in page.get('eventUpdates') or []:
                self.assertIn(event['seq'], screen, 'an update named a row never delivered')
                screen[event['seq']] = event.get('text')
            if not page.get('hasMore'):
                return page['deltaCursor']
            page = self.page({**address, 'cursor': page['deltaCursor']})

    def test_polls_alternate_between_host_rows_and_replay_without_losing_or_doubling_a_row(self):
        self.host.user('Dan')
        self.burst(0, 30)
        project(self.real)
        address = self.address()
        first = self.page({**address, 'fromSeq': 0})
        self.assertEqual(first['rowSource'], 'host')
        screen, sources = {event['seq']: event.get('text') for event in first['events']}, ['host']
        cursor, written = first['deltaCursor'], 30
        for _ in range(3):
            self.burst(written, 12)  # within the bounds: complete, but trailing; as_of stays at its watermark
            written += 12
            cursor = self.poll(address, cursor, screen, sources)
            self.burst(written, 9)
            written += 9
            with patch.object(projector, 'TRAIL_SECONDS', -1.0):  # past the bounds: queued, so the App reads replay
                self.assertEqual(self.real.rows('cc-' + SID, limit=1)['status'], 'queued')
                cursor = self.poll(address, cursor, screen, sources)
            project(self.real)  # caught up: host rows again, presented the cursor the replay path minted
            self.burst(written, 5)
            written += 5
            project(self.real)
            cursor = self.poll(address, cursor, screen, sources)
        self.assertIn('host', sources[1:])
        self.assertIn('fallback', sources)
        fresh = live.ClaudeFacade(ClaudeReader([{'id': 'fixture', 'root': self.temp.name}]),
                                  CheckedClient(self.host, False))  # the replay path alone, from scratch
        other = fresh.sessions()['sessions'][0]
        everything = fresh.events(sessionRef=other['sessionRef'], scopeRef=other['scopes'][0]['scopeRef'], fromSeq=0)
        expected = {event['seq']: event.get('text') for event in everything['events']}
        while everything.get('hasMore'):
            everything = fresh.events(sessionRef=other['sessionRef'], scopeRef=other['scopes'][0]['scopeRef'],
                                      cursor=everything['deltaCursor'])
            expected.update({event['seq']: event.get('text') for event in everything['events']})
        self.assertEqual(screen, expected, 'the viewer shows exactly the replay path\'s rows: none lost, none doubled')
        self.assertEqual(len(expected), 1 + written)
        print('sources', sources)
