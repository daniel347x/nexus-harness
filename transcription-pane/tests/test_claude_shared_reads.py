"""U4.4 shared viewer reads/disconnects: ephemeral HTTP and inert host fixtures only."""
import scratch_settings
import http.client
import json
import socket
import threading
import time
import unittest
from http.server import ThreadingHTTPServer
from contextlib import nullcontext
from unittest.mock import patch
from urllib.parse import urlencode

from test_claude_live import EX
from test_claude_slow_host import SlowClock, seeded
from test_claude_rows_pane import CheckedClient
from test_claude_manager import ManagerHost
import claude_live as live
from claude_reader import ClaudeReader, ReaderError
import server


def seed_marks():
    """A private migrated engine mark store for this test (W5-A): ItemStars now answers from it,
    never from a Library JSON file. Standalone runs get their own folder, never the live one."""
    import os, tempfile
    from engine.mark import MarkStore, schema
    from engine.store import Store
    if not os.environ.get('OC_ENGINE_DIR'):
        os.environ['OC_ENGINE_DIR'] = tempfile.mkdtemp(prefix='mark-store-')
    with Store.open() as store:
        schema.ensure(store)
        MarkStore(store).mark_migrated_for_test(ts=0)


class SharedReadTests(unittest.TestCase):
    def setUp(self):
        seed_marks()

    def facade(self):
        host = seeded(SlowClock(), rows=4, per_call=0, batching=True)
        host.record['pending_escalations'] = []
        reader = live.ClaudeFacade(ClaudeReader([]), CheckedClient(host))
        row = reader.sessions()['sessions'][0]
        host.calls.clear()
        return host, reader, row

    def concurrent(self, *, different=False, fail=False):
        host, reader, row = self.facade()
        entered, release, second_started = threading.Event(), threading.Event(), threading.Event()
        original = host.call
        answers, errors = [], []

        def call(method, **params):
            if method == 'rows' and not entered.is_set():
                entered.set()
                if not release.wait(3):
                    raise AssertionError('test did not release its own host read')
                if fail:
                    raise ReaderError(409, 'stale-epoch', 'inert page failure')
            if fail and method == 'replay':
                raise ReaderError(409, 'stale-epoch', 'inert page failure')
            return original(method, **params)

        host.call = call

        def read(second=False):
            if second:
                second_started.set()
            try:
                args = {'targetRef': row['targetRef']}
                if second:
                    args['cursor'] = None  # an explicit default is the same addressed page
                if second and different:
                    args = {'sessionRef': row['sessionRef'], 'scopeRef': row['scopes'][0]['scopeRef'], 'fromSeq': 0}
                answers.append(reader.events(**args))
            except BaseException as error:
                errors.append(error)

        one, two = threading.Thread(target=read), threading.Thread(target=read, args=(True,))
        with patch.object(reader, '_publish_rows', wraps=reader._publish_rows) as publish:
            one.start()
            try:
                self.assertTrue(entered.wait(1))
                two.start()
                self.assertTrue(second_started.wait(1))
                # Observe the real coalescer's waiter when present. On the old tree,
                # allow the second thread to reach the history-lock queue instead.
                until = time.monotonic() + .2
                while time.monotonic() < until:
                    with getattr(reader, 'maps_lock', threading.RLock()):
                        entries = list(getattr(reader, '__dict__', {}).get('_shared_reads', {}).values())
                        joined = any(len(entry.checks) > 1 for entry in entries)
                    if joined or different:
                        break
                    time.sleep(.001)
            finally:
                release.set()
                one.join(4)
                if two.ident is not None:
                    two.join(4)
            self.assertFalse(one.is_alive() or two.is_alive())
            count = publish.call_count
        return host, reader, answers, errors, count

    def test_identical_concurrent_pages_share_one_sequence_and_each_answer_is_independent(self):
        host, reader, answers, errors, publishes = self.concurrent()
        self.assertEqual(errors, [])
        self.assertEqual(len(answers), 2)
        self.assertEqual(publishes, 1, 'each coalesced waiter reran/published the history page')
        self.assertEqual(sum(method == 'health' for method, _ in host.calls), 1)
        self.assertEqual(sum(method == 'rows' for method, _ in host.calls), 1)
        self.assertEqual(sum(method == 'raw_frames' for method, _ in host.calls), 1)
        self.assertEqual(answers[0], answers[1])
        answers[0]['targetInfo']['title'] = 'handler-local metadata'
        answers[0]['events'][0]['text'] = 'handler-local body'
        self.assertNotEqual(answers[0], answers[1])
        host.calls.clear()
        reader.events(targetRef=answers[1]['targetRef'])
        self.assertTrue(host.calls, 'coalescing must not become a persistent answer cache or TTL')

    def test_different_page_address_does_not_coalesce(self):
        host, reader, answers, errors, publishes = self.concurrent(different=True)
        self.assertEqual(errors, [])
        self.assertEqual((len(answers), publishes), (2, 2))
        self.assertEqual(sum(method == 'health' for method, _ in host.calls), 2)

    def test_a_failed_leader_delivers_the_same_error_not_an_empty_page(self):
        host, reader, answers, errors, publishes = self.concurrent(fail=True)
        self.assertEqual(answers, [])
        self.assertEqual(len(errors), 2)
        self.assertTrue(all(isinstance(error, ReaderError) for error in errors))
        self.assertEqual([(error.code, error.status, str(error)) for error in errors],
                         [(409, 'stale-epoch', 'inert page failure')] * 2)
        self.assertEqual(sum(method == 'health' for method, _ in host.calls), 1)
        self.assertEqual(publishes, 0)

    def test_a_departed_queued_leader_does_not_discard_its_live_waiters_page(self):
        host, reader, row = self.facade()
        answers, errors = [], []

        def read(connected):
            try:
                scope = reader.history_request(lambda: connected) if hasattr(reader, 'history_request') else nullcontext()
                with scope:
                    answers.append(reader.events(targetRef=row['targetRef']))
            except BaseException as error:
                errors.append(error)

        threads = [threading.Thread(target=read, args=(connected,)) for connected in (False, True)]
        reader.history.lock.acquire()
        try:
            for number, thread in enumerate(threads, 1):
                thread.start()
                until = time.monotonic() + 1
                joined = False
                while time.monotonic() < until:
                    with getattr(reader, 'maps_lock', threading.RLock()):
                        joined = any(len(entry.checks) >= number for entry in reader.__dict__.get('_shared_reads', {}).values())
                    if joined:
                        break
                    time.sleep(.001)
                self.assertTrue(joined, 'the queued observer never joined its shared page')
        finally:
            reader.history.lock.release()
            for thread in threads:
                if thread.ident is not None:
                    thread.join(3)
        self.assertEqual(errors, [])
        self.assertEqual(len(answers), 2)
        self.assertTrue(all(answer['events'] for answer in answers))
        self.assertEqual(sum(method == 'health' for method, _ in host.calls), 1)


class QueuedLock:
    """The same RLock, with evidence that the HTTP reader reached its queued start."""
    def __init__(self, lock):
        self.lock, self.first = lock, None
        self.queued = threading.Event()

    def acquire(self, *args, **kwargs):
        ident = threading.get_ident()
        if self.first is None:
            self.first = ident
        elif ident != self.first:
            self.queued.set()
        return self.lock.acquire(*args, **kwargs)

    def release(self):
        self.lock.release()

    def __enter__(self):
        self.acquire()
        return self

    def __exit__(self, *args):
        self.release()


class DisconnectedHistoryTests(unittest.TestCase):
    def setUp(self):
        seed_marks()

    def queued_disconnected(self, route):
        host = seeded(SlowClock(), rows=4, per_call=0, batching=True)
        reader = live.ClaudeFacade(ClaudeReader([]), CheckedClient(host))
        row = reader.sessions()['sessions'][0]
        queued = QueuedLock(reader.history.lock)
        reader.history_lock = queued
        reader.lock = queued  # same start witness on the baseline's formerly shared lane
        entered, release, served = threading.Event(), threading.Event(), threading.Event()
        original, failures = host.call, []

        def call(method, **params):
            if method == 'rows' and not entered.is_set():
                entered.set()
                if not release.wait(3):
                    raise AssertionError('test did not release its own host read')
            return original(method, **params)

        class Handler(server.Handler):
            def _claude_route(self, path, query):
                try:
                    return super()._claude_route(path, query)
                finally:
                    served.set()

            def _read_aloud_route(self, path, query):
                try:
                    return super()._read_aloud_route(path, query)
                finally:
                    served.set()

            def log_message(self, *args):
                pass

        def first():
            try:
                reader.events(targetRef=row['targetRef'])
            except BaseException as error:
                failures.append(error)

        host.call = call
        host.calls.clear()
        httpd = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        httpd.claude_reader = reader
        serving = threading.Thread(target=httpd.serve_forever, daemon=True)
        history = threading.Thread(target=first)
        serving.start()
        history.start()
        client = None
        try:
            self.assertTrue(entered.wait(1))
            query = (urlencode({'sessionRef': row['sessionRef'], 'scopeRef': row['scopes'][0]['scopeRef'], 'fromSeq': 0})
                     if route == '/api/claude/events' else
                     urlencode({'backend': 'claude', 'targetRef': row['targetRef'], 'before': 'a0'}))
            client = socket.create_connection(httpd.server_address, timeout=2)
            client.sendall(('GET ' + route + '?' + query + ' HTTP/1.1\r\nHost: 127.0.0.1:' +
                str(httpd.server_address[1]) + '\r\nConnection: close\r\n\r\n').encode())
            self.assertTrue(queued.queued.wait(1), 'the test request never reached the history queue')
            client.shutdown(socket.SHUT_RDWR)
            client.close()
            client = None
            release.set()
            history.join(4)
            self.assertTrue(served.wait(2))
            self.assertEqual(failures, [])
            self.assertFalse(history.is_alive())
            self.assertEqual(sum(method == 'health' for method, _ in host.calls), 1,
                             'an already disconnected queued viewer still read host history')
            self.assertEqual(sum(method == 'raw_frames' for method, _ in host.calls), 1)
        finally:
            release.set()
            if client is not None:
                client.close()
            history.join(4)
            httpd.shutdown()
            httpd.server_close()
            serving.join(2)

    def test_an_abandoned_queued_history_request_never_starts_a_second_host_sequence(self):
        self.queued_disconnected('/api/claude/events')

    def test_an_abandoned_read_aloud_context_never_starts_a_second_host_sequence(self):
        self.queued_disconnected('/api/read-aloud/context')

    def test_disconnect_observation_never_applies_to_manager_send_or_selection(self):
        host = ManagerHost()
        reader = live.ClaudeFacade(ClaudeReader([]), host)
        row = reader.sessions()['sessions'][0]
        httpd = ThreadingHTTPServer(('127.0.0.1', 0), server.Handler)
        httpd.claude_reader = reader
        serving = threading.Thread(target=httpd.serve_forever, daemon=True)
        serving.start()
        try:
            with patch.object(server.Handler, '_history_connected', return_value=False, create=True):
                connection = http.client.HTTPConnection(*httpd.server_address, timeout=2)
                connection.request('GET', '/api/claude/target?' + urlencode({'targetRef': row['targetRef']}))
                answer = connection.getresponse()
                self.assertEqual(answer.status, 200)
                answer.read()
                connection.close()
                body = {'schemaVersion': 1, 'backend': 'claude', 'targetRef': row['targetRef'],
                    'executionId': EX, 'generation': 1, 'messageUuid': 'bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb',
                    'original': 'Dan can still Send', 'submitted': 'Dan can still Send'}
                connection = http.client.HTTPConnection(*httpd.server_address, timeout=2)
                connection.request('POST', '/api/claude/send', json.dumps(body), {'Content-Type': 'application/json'})
                answer = connection.getresponse()
                self.assertEqual(answer.status, 200)
                self.assertEqual(json.loads(answer.read())['status'], 'accepted')
                connection.close()
        finally:
            httpd.shutdown()
            httpd.server_close()
            serving.join(2)


class OpenCodeDepartureTests(unittest.TestCase):
    """Queued OpenCode observation skips a departed viewer; Manager Send does not wait on that lock."""

    def test_g_departed_queued_opencode_viewer_makes_no_upstream_request(self):
        from test_opencode_conversation import SID, Wire, message
        import opencode_conversation as oc

        wire = Wire([message(i) for i in range(6)])
        reader = oc.OpenCodeConversation(wire.request)
        queued = QueuedLock(reader.lock)
        reader.lock = queued
        entered = threading.Event()

        class Handler(server.Handler):
            def log_message(self, *args):
                pass

            def _opencode_route(self, path, query):
                try:
                    return super()._opencode_route(path, query)
                finally:
                    entered.set()

        httpd = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        httpd.opencode_conversation = reader
        serving = threading.Thread(target=httpd.serve_forever, daemon=True)
        serving.start()
        reader.lock.acquire()
        before = len(wire.calls)
        client = None
        try:
            client = socket.create_connection(httpd.server_address, timeout=2)
            client.sendall(('GET /api/opencode/events?' + urlencode({'id': SID, 'fromSeq': 0}) +
                            ' HTTP/1.1\r\nHost: 127.0.0.1:' + str(httpd.server_address[1]) +
                            '\r\nConnection: close\r\n\r\n').encode())
            self.assertTrue(queued.queued.wait(2), 'the OpenCode request never reached the reader queue')
            client.shutdown(socket.SHUT_RDWR)
            client.close()
            client = None
            reader.lock.release()
            self.assertTrue(entered.wait(2))
            self.assertEqual(wire.calls[before:], [], 'a departed queued OpenCode viewer still read upstream')
        finally:
            try:
                reader.lock.release()
            except RuntimeError:
                pass
            if client is not None:
                client.close()
            httpd.shutdown()
            httpd.server_close()
            serving.join(2)

    def test_i_manager_send_is_not_blocked_by_an_observation(self):
        from test_opencode_conversation import SID, Wire, message
        import opencode_conversation as oc

        wire = Wire([message(0)])
        reader = oc.OpenCodeConversation(wire.request)
        held, release = threading.Event(), threading.Event()

        class Managers:
            def __init__(self):
                self.calls = []

            def defaults(self):
                self.calls.append('defaults')
                return {'schemaVersion': 1, 'backend': 'opencode', 'ok': True}

            def receipt(self, operationId):
                self.calls.append(('receipt', operationId))
                return {'schemaVersion': 1, 'backend': 'opencode', 'operationId': operationId}

            def execute(self, operationId, kind):
                self.calls.append(('execute', kind, operationId))
                return {'schemaVersion': 1, 'backend': 'opencode', 'ok': True, 'operationId': operationId}

            def prepare(self, args):
                self.calls.append('prepare')
                return {'schemaVersion': 1, 'backend': 'opencode'}

        managers = Managers()

        class Handler(server.Handler):
            def log_message(self, *args):
                pass

        httpd = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        httpd.opencode_conversation = reader
        httpd.opencode_managers = managers
        serving = threading.Thread(target=httpd.serve_forever, daemon=True)
        serving.start()

        def hold():
            with reader.lock:
                held.set()
                release.wait(3)

        holder = threading.Thread(target=hold)
        holder.start()
        self.assertTrue(held.wait(1))
        try:
            started = time.monotonic()
            connection = http.client.HTTPConnection(*httpd.server_address, timeout=1)
            connection.request('GET', '/api/opencode/launch-defaults')
            answer = connection.getresponse()
            self.assertEqual(answer.status, 200)
            answer.read()
            connection.close()
            body = json.dumps({'schemaVersion': 1, 'backend': 'opencode', 'operationId': 'op_fixture'})
            connection = http.client.HTTPConnection(*httpd.server_address, timeout=1)
            connection.request('POST', '/api/opencode/send', body, {'Content-Type': 'application/json'})
            answer = connection.getresponse()
            self.assertEqual(answer.status, 200)
            answer.read()
            connection.close()
            connection = http.client.HTTPConnection(*httpd.server_address, timeout=1)
            connection.request('GET', '/api/opencode/receipt?' + urlencode({'operationId': 'op_fixture'}))
            answer = connection.getresponse()
            self.assertEqual(answer.status, 200)
            answer.read()
            connection.close()
            self.assertLess(time.monotonic() - started, 0.8, 'Manager Send/receipt waited behind the observation lock')
            self.assertEqual(managers.calls, ['defaults', ('execute', 'send', 'op_fixture'), ('receipt', 'op_fixture')])
        finally:
            release.set()
            holder.join(2)
            httpd.shutdown()
            httpd.server_close()
            serving.join(2)


class DepartedItemCommandTests(unittest.TestCase):
    """CV-150: a star, a note-context read and a Show locate are commands. A departed viewer does not drop them."""

    def setUp(self):
        import tempfile
        from pathlib import Path
        seed_marks()
        self.root = Path(tempfile.mkdtemp(prefix='cv150-'))
        self.addCleanup(lambda: __import__('shutil').rmtree(self.root, True))
        from item_stars import ItemStars
        self.store = ItemStars()
        self.reads = []

        class Departed(server.Handler):
            def log_message(self, *args):
                pass

            def _history_connected(self):
                return False

        self.Handler = Departed

    def serve(self, **readers):
        httpd = ThreadingHTTPServer(('127.0.0.1', 0), self.Handler)
        httpd.item_stars = self.store
        for name, reader in readers.items():
            setattr(httpd, name, reader)
        threading.Thread(target=httpd.serve_forever, daemon=True).start()
        self.addCleanup(httpd.shutdown)
        self.addCleanup(httpd.server_close)
        return httpd

    def post_star(self, httpd, key, ref):
        connection = http.client.HTTPConnection('127.0.0.1', httpd.server_address[1], timeout=10)
        body = json.dumps({'schemaVersion': 1, 'key': key, 'ref': ref, 'starred': True})
        connection.request('POST', '/api/item-stars', body, {'Content-Type': 'application/json'})
        response = connection.getresponse()
        data = response.read()
        connection.close()
        return response.status, json.loads(data) if data else None

    def page(self, key, backend):
        def events(**params):
            self.reads.append((backend, params))
            return {'events': [{'seq': 0, 'kind': 'assistant', 'text': 'kept-' + backend, 'star': {'key': key},
                                'calls': []}],
                    'hasMore': False, 'rowsAhead': False, 'fileEpoch': 'e', 'status': 'complete'}
        return events

    def test_departed_first_time_capture_still_saves_for_every_backend(self):
        import item_keys
        uuid = '11111111-2222-4333-8444-555555555555'
        history_key = 'item:opencode:ses_cv150hist01@msg_one'
        history = type('Archive', (), {})()
        history.route = lambda path, query, key=history_key: self.page(key, 'history')()
        def reader_for(key, backend):
            reader = type('R', (), {})()
            reader.events = (lambda key, backend: lambda **params: self.page(key, backend)(**params))(key, backend)
            reader.live_address = lambda *args: None
            return reader
        cases = (
            ('opencode', 'item:opencode:ses_cv150depart@msg_one', item_keys.make_ref('opencode', ['ses_cv150depart'], 0),
             'opencode_conversation', reader_for('item:opencode:ses_cv150depart@msg_one', 'opencode')),
            ('claude', 'item:claude:cc-' + uuid + '@msg_one', item_keys.make_ref('claude', ['sess', 'main'], 0),
             'claude_reader', reader_for('item:claude:cc-' + uuid + '@msg_one', 'claude')),
            ('history', history_key, item_keys.make_ref('history', ['opencode:ses_cv150hist01'], 0),
             'history_archive', history),
        )
        for backend, key, ref, attr, reader in cases:
            with self.subTest(backend=backend):
                self.reads.clear()
                self.store = __import__('item_stars', fromlist=['ItemStars']).ItemStars()
                httpd = self.serve(**{attr: reader})
                code, data = self.post_star(httpd, key, ref)
                self.assertEqual(code, 200, data)
                self.assertIn(key, self.store.all())
                self.assertTrue(self.reads, 'a departed capture made no read')
                httpd.shutdown()

    def test_departed_first_time_live_claude_call_star_saves_the_whole_call(self):
        """U14-A1 (the CV-150 residual): a call's snapshot is part of the command, so a live Claude call History has not
        captured keeps its delivered first-time star, input and output whole, after its page has gone."""
        import item_keys
        from claude_live import HistoryRequestGone
        key = 'item:claude:cc-11111111-2222-4333-8444-555555555555@msg_one/toolu_one'
        reads = self.reads

        class LiveClaude:
            def __init__(self):
                self._operation = threading.local()

            def _start(self):
                # What reader_operation does at a read's start: a bound viewer check skips a departed viewer's read.
                check = getattr(self._operation, 'start_check', None)
                if check is not None and not check():
                    raise HistoryRequestGone()

            def events(self, **params):
                self._start()
                reads.append(('events', params))
                return {'events': [{'seq': 0, 'kind': 'assistant', 'text': '', 'calls': [{
                    'id': 'toolu_one', 'callRef': 'call-one', 'name': 'shell', 'status': 'stored', 'inputFinal': True,
                    'star': {'key': key}}]}], 'hasMore': False, 'rowsAhead': False, 'fileEpoch': 'e', 'status': 'complete'}

            def snapshot(self, callRef, fileEpoch):
                self._start()
                reads.append(('snapshot', callRef, fileEpoch))
                return {'input': 'Exact input', 'output': 'Exact output', 'status': 'stored', 'inputFinal': True}

            def live_address(self, *args):
                return ['sess', 'main']

        class NotArchived:
            def route(self, path, query):
                reads.append(('history', path))
                raise ReaderError(404, 'missing', 'History has not captured this call yet')

        httpd = self.serve(claude_reader=LiveClaude(), history_archive=NotArchived())
        code, data = self.post_star(httpd, key, item_keys.make_ref('claude', ['sess', 'main'], 0))
        self.assertEqual(code, 200, data)
        self.assertIn(key, self.store.all(), 'the delivered first-time star was dropped')
        self.assertIn(('snapshot', 'call-one', 'e'), reads, 'the departed command skipped the call snapshot')
        body = self.store.body(key)
        self.assertEqual((body['input'], body['output'], body['completeness']), ('Exact input', 'Exact output', 'full'))

    def test_departed_locate_answers_without_a_traceback(self):
        import item_keys
        from claude_live import HistoryRequestGone
        key = 'item:opencode:ses_cv150depart@msg_one'

        class Gone:
            def events(self, **params):
                raise HistoryRequestGone()

            def _metadata(self, sid):
                raise ReaderError(404, 'missing', 'gone')

        httpd = self.serve(opencode_conversation=Gone())
        connection = http.client.HTTPConnection('127.0.0.1', httpd.server_address[1], timeout=10)
        query = urlencode({'key': key, 'reader': json.dumps({'backend': 'opencode', 'address': ['ses_cv150depart']})})
        connection.request('GET', '/api/item-stars/resolve?' + query)
        response = connection.getresponse()
        raw = response.read()
        connection.close()
        self.assertEqual(response.status, 200, raw)
        self.assertNotIn(b'Traceback', raw)
        data = json.loads(raw)
        self.assertEqual(data.get('status'), 'stale')
        self.assertIs(data.get('available'), False)


if __name__ == '__main__':
    unittest.main()
