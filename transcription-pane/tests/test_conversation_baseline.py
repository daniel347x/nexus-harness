"""C13 baseline observations over ONE real pane Handler and an isolated filesystem Library.

The original U01 receipts remain baseline observations, not no-loss passes. U04 now asserts exact
versions through the production query for each of these nine real legacy-consumer schedules; totals alone
are not a regression assertion. Other original browser/native baseline reds are not waived here.
"""
import scratch_settings
from concurrent.futures import ThreadPoolExecutor
import hashlib
import http.client
from http.server import ThreadingHTTPServer
import json
import os
from pathlib import Path
import tempfile
import threading
import sys
import unittest
from unittest.mock import patch
from urllib.parse import urlencode

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / 'scripts'))
import marks
import server
from item_stars import ItemStars


TRACES = json.loads((Path(__file__).parent / 'fixtures/conversation/backend-traces.json').read_text())
SESSION = 'opencode:ses_fixturebaseline'
VIEW = 'view:node:ap:ROOT01'


def contains_exact_words(value, text):
    if isinstance(value, str):
        return value == text
    if isinstance(value, dict):
        return any(contains_exact_words(part, text) for part in value.values())
    if isinstance(value, list):
        return any(contains_exact_words(part, text) for part in value)
    return False


# @beacon[
#   id=opc-pane-tests@ConversationBackendBaseline,
#   slice_labels=opc-pane,opc-conversation,
#   kind=ast,
#   comment=The nine original held-reply item session and saved-view schedules now assert each exact retained version through the production query and each captured ACK. Legacy saved-note payloads carry their actual cached stamps; original U01 receipts and unrelated baseline reds remain historical evidence.,
# ]
class ConversationBackendBaseline(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory(prefix='conversation-baseline-', dir='/tmp/opencode')
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        config = self.root / 'history.json'
        config.write_text(json.dumps({key: str(self.root / value) for key, value in (
            ('library_dir', 'library'), ('lock_dir', 'locks'),
            ('archive_path', 'archive.sqlite3'), ('export_dir', 'exports'))}))
        env = patch.dict(os.environ, {'OC_SESSION_HISTORY_CONFIG': str(config)})
        env.start()
        self.addCleanup(env.stop)
        self.store = ItemStars(self.root / 'library/item-favorites', self.root / 'locks/items.lock')
        test = self

        class HeldReply(server.Handler):
            def log_message(self, *args):
                pass

            def _json(self, code, value, *args, **kwargs):
                if self.command == 'POST' and self.headers.get('X-Fixture-Actor') == 'A':
                    test.held_reply = {'status': code, 'body': value}
                    test.schedule.append('A-published-reply-held')
                    test.published.set()
                    if not test.release.wait(10):
                        raise AssertionError('fixture did not release A reply')
                return super()._json(code, value, *args, **kwargs)

        self.httpd = ThreadingHTTPServer(('127.0.0.1', 0), HeldReply)
        self.httpd.item_stars = self.store
        self.httpd.marks = marks.Registry()
        self.httpd.remote_origin_policy = None
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.thread.start()

        def stop():
            self.release.set()
            self.httpd.shutdown()
            self.httpd.server_close()
            self.thread.join()
        self.release = threading.Event()
        self.addCleanup(stop)

    def request(self, path, data=None, actor='read'):
        connection = http.client.HTTPConnection('127.0.0.1', self.httpd.server_port, timeout=10)
        connection.request('POST' if data is not None else 'GET', path,
                           body=json.dumps(data) if data is not None else None,
                           headers={'Content-Type': 'application/json', 'X-Fixture-Actor': actor})
        reply = connection.getresponse()
        body = json.loads(reply.read())
        connection.close()
        return reply.status, body

    def test_two_clients_record_exact_note_versions_and_held_ack_baseline(self):
        probes = []
        trail = [{'id': 1, 'root': True, 'kind': 'node', 'handle': '[ap:ROOT01]', 'how': 'node', 'name': 'Fixture root', 'from': 'outside'}]
        for kind in TRACES['noteKinds']:
            for scenario in TRACES['scenarios']:
                identity = kind + '-' + scenario
                key = ('item:' + SESSION + '@msg_' + scenario if kind == 'item' else
                       'session:' + SESSION if kind == 'session' else VIEW)
                base = 'First base line ' + identity + '\nSecond base line ' + identity
                a = 'A exact first line ' + identity + '\nSecond base line ' + identity
                b = ('First base line ' + identity + '\nB exact second line ' + identity if scenario == 'disjoint' else
                     'B exact overlapping line ' + identity if scenario == 'overlap' else '')
                if kind == 'item':
                    self.store.star(key, lambda: ({'kind': 'message', 'role': 'assistant', 'session': SESSION, 'availability': 'full'},
                        {'schemaVersion': 1, 'key': key, 'kind': 'message', 'text': 'Exact first evidence ' + identity}))
                    route = '/api/item-stars'
                    payload = lambda text: {'schemaVersion': 1, 'key': key, 'note': text}
                    current = lambda: self.store.get(key)[0].get('note', '')
                elif kind == 'session':
                    route = '/api/marks/session-notes'
                    payload = lambda text: {'schemaVersion': 1, 'set': {key: {'note': text}}}
                    current = lambda: self.request(route)[1]['entries'].get(key, {}).get('note', '')
                else:
                    route = '/api/marks/view-saved'
                    payload = lambda text: {'schemaVersion': 1, 'set': {key: {'entries': trail, 'cursor': 0, 'note': text, 'device': 'phone'}}}
                    current = lambda: self.request(route)[1]['entries'].get(key, {}).get('note', '')
                self.assertEqual(self.request(route, payload(base))[0], 200)
                # Both real HTTP clients obtained the same pre-edit words before either edit.
                read_a, read_b = self.request(route, actor='A-read'), self.request(route, actor='B-read')
                for status, document in (read_a, read_b):
                    self.assertEqual(status, 200)
                    entries = document['stars'] if kind == 'item' else document['entries']
                    self.assertEqual(entries[key].get('note', ''), base)
                if kind == 'saved-view':
                    cached = read_a[1]['entries'][key]
                    payload = lambda text: {'schemaVersion': 1, 'set': {key: {**cached, 'note': text}}}
                self.published, self.release = threading.Event(), threading.Event()
                self.schedule = ['both-clients-read-base']
                with ThreadPoolExecutor(max_workers=1) as executor:
                    pending = executor.submit(self.request, route, payload(a), 'A')
                    try:
                        self.assertTrue(self.published.wait(5), 'A reached its real post-publication reply boundary')
                        self.assertEqual(current(), a)
                        self.schedule.append('B-post-start')
                        reply_b = self.request(route, payload(b), 'B')
                        self.schedule.append('B-ack')
                    finally:
                        self.release.set()
                    reply_a = pending.result()
                    self.schedule.append('A-ack')
                self.assertEqual((reply_a[0], reply_b[0]), (200, 200))
                self.assertEqual(self.schedule, ['both-clients-read-base', 'A-published-reply-held', 'B-post-start', 'B-ack', 'A-ack'])
                files = {str(path.relative_to(self.root / 'library')): path.read_bytes()
                         for path in (self.root / 'library').rglob('*') if path.is_file()}
                durable = []
                for data in files.values():
                    try:
                        durable.append(json.loads(data))
                    except (ValueError, UnicodeError):
                        durable.append(data.decode('utf-8', errors='replace'))
                retained_a = contains_exact_words(durable, a)
                status, versions = self.request(route + '?' + urlencode({'key': key, 'versions': '1'}))
                with self.subTest(identity=identity):
                    self.assertTrue(retained_a, identity)  # Also discriminates the original valid legacy routes.
                    self.assertEqual(status, 200)
                    self.assertEqual(versions['entityKey'], key)
                    self.assertTrue({a, b} <= {v['text'] for v in versions['versions']}, identity)
                    self.assertEqual(reply_a[1]['current'], a)
                    self.assertEqual(reply_b[1]['current'], b)
                    self.assertNotEqual(reply_a[1]['snapshotRevision'], reply_b[1]['snapshotRevision'])
                probes.append({'id': 'MN5-' + identity, 'source': 'real Handler + production stores',
                    'schedule': self.schedule, 'base': base, 'A': a, 'B': b, 'replyA': reply_a, 'replyB': reply_b,
                    'current': current(), 'A_exact_version_durable': retained_a,
                    'future_no_loss': 'met' if retained_a else 'KNOWN-FAILING',
                    'file_sha256': {name: hashlib.sha256(data).hexdigest() for name, data in files.items()}})
        evidence = {'schemaVersion': 1, 'probes': probes, 'production_fixes': ['U04 C8 note recovery'],
                    'scope': 'one ephemeral pane server, two clients, one isolated filesystem Library; no live input'}
        destination = os.environ.get('CONVERSATION_BASELINE_DIR')
        if destination:
            path = Path(destination) / 'backend-probes.json'
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps(evidence, indent=2) + '\n')
        print('C13_BASELINE ' + json.dumps(evidence))
        self.assertEqual(len(probes), 9, 'schedule coverage; every no-loss assertion above is per probe')

    def test_version_observer_distinguishes_exact_kept_words_from_only_current(self):
        a, b = 'A exact\nwords 🌱', 'B exact replacement'
        self.assertTrue(contains_exact_words(json.loads(json.dumps({'kept': [{'submitted': a}], 'current': b})), a))
        self.assertFalse(contains_exact_words({'current': b}, a))
