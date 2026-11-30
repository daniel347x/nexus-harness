"""/api/marks/<kind>: the marks layer's one route, served for round-reads (sharded) and view-saved (the first single-document
kind), with a scratch Library and WSL lock home only."""
import scratch_settings  # Must precede every project import (including server's lazy stores).
import http.client
import json
import os
from pathlib import Path
import sys
import tempfile
import threading
from http.server import ThreadingHTTPServer
import unittest
from unittest import mock
from urllib.parse import quote

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / 'scripts'))
import marks
import server
from oc_history_settings import load
from mark_document import MarkDocument
from round_reads import RoundReads

class Clock:
    def __init__(self, now=1000.0):
        self.now = now

    def __call__(self):
        return self.now


ROUTE = '/api/marks/round-reads'
SESSION = 'claude:cc-11111111-2222-4333-8444-555555555555'
OTHER = 'opencode:ses_abcdefgh'


def key(message, session=SESSION):
    return f'item:{session}@{message}'


def of(item, rev=None):
    return ROUTE + '?of=' + quote(item, safe='') + ('&rev=' + quote(rev, safe='') if rev is not None else '')


def body(changes, session=SESSION):
    return {'schemaVersion': 1, 'session': session, 'set': changes}


class RouteCase(unittest.TestCase):
    """An ephemeral pane server over a scratch Library, serving round-reads from self.store."""

    def setUp(self):
        folder = tempfile.TemporaryDirectory(dir='/tmp/opencode')
        self.addCleanup(folder.cleanup)
        self.tmp = tmp = Path(folder.name)
        config = tmp / 'history.json'
        config.write_text(json.dumps({name: str(tmp / value) for name, value in (
            ('library_dir', 'library'), ('lock_dir', 'locks'),
            ('archive_path', 'archive.sqlite3'), ('export_dir', 'exports'))}))
        patch = mock.patch.dict(os.environ, {'OC_SESSION_HISTORY_CONFIG': str(config)})
        patch.start()
        self.addCleanup(patch.stop)
        self.settings = load()
        self.store = RoundReads(clock=lambda: 1234.5)
        self.httpd = httpd = ThreadingHTTPServer(('127.0.0.1', 0), server.Handler)
        httpd.marks = marks.Registry({'round-reads': marks.RoundReadsKind(self.store)})
        thread = threading.Thread(target=httpd.serve_forever, daemon=True)
        thread.start()

        def stop():
            httpd.shutdown()
            httpd.server_close()
            thread.join()
        self.addCleanup(stop)

    def request(self, route=ROUTE, method='GET', data=None, headers=(), raw=None):
        payload = raw if raw is not None else json.dumps(data).encode() if data is not None else None
        conn = http.client.HTTPConnection('127.0.0.1', self.httpd.server_address[1], timeout=15)
        fields = list(headers)
        conn.putrequest(method, route, skip_host=any(k.lower() == 'host' for k, _ in fields))
        for name, value in fields:
            conn.putheader(name, value)
        if payload is not None:
            if not any(k.lower() == 'content-type' for k, _ in fields):
                conn.putheader('Content-Type', 'application/json')
            conn.putheader('Content-Length', str(len(payload)))
        send_error = None
        try:
            conn.endheaders(payload)
        except (BrokenPipeError, ConnectionResetError) as error:
            # _bounded_json may answer 413 and close before this upload finishes. Observe
            # that real reply; never reinterpret an unrelated transport failure as a pass.
            send_error = error
        reply = conn.getresponse()
        if send_error is not None and reply.status != 413:
            conn.close()
            raise send_error
        read = reply.read()
        assert reply.getheader('Access-Control-Allow-Origin') is None
        conn.close()
        return reply.status, json.loads(read) if read else None


class MarksRoute(RouteCase):
    def test_oversized_upload_reads_the_real_413_after_peer_closed_during_send(self):
        original = http.client.HTTPConnection.endheaders
        for failure in (BrokenPipeError, ConnectionResetError):
            with self.subTest(error=failure.__name__):
                def closed_during_body(connection, message_body=None, **kwargs):
                    # Send the real oversized Content-Length, then model the peer close
                    # at the client's body-send boundary. The real Handler supplies 413.
                    original(connection, **kwargs)
                    raise failure('fixture peer closed during oversized upload')
                with mock.patch.object(http.client.HTTPConnection, 'endheaders', closed_during_body):
                    status, reply = self.request(method='POST', raw=b'x' * (512 * 1024 + 1))
                self.assertEqual((status, reply['status']), (413, 'body-limit'))

    def test_roundtrip_addressed_by_any_stamped_key(self):
        status, reply = self.request(of(key('msg_a')))
        assert status == 200 and reply == {'schemaVersion': 1, 'kind': 'round-reads', 'session': SESSION,
                                           'since': 1234.5, 'revision': reply['revision'], 'reads': {}}
        status, written = self.request(method='POST', data=body({key('msg_a'): True, key('msg_b'): False}))
        assert status == 200 and written['reads'] == {key('msg_a'): {'read': True, 'at': 1234.5},
                                                      key('msg_b'): {'read': False, 'at': 1234.5}}
        # A call key and an unrelated message of the same conversation address the same shard.
        for item in (key('msg_zzz'), key('msg_a') + '/toolu_01abc'):
            assert self.request(of(item)) == (200, written)
        assert self.request(of(key('msg_a', OTHER)))[1]['reads'] == {}
        status, undone = self.request(method='POST', data=body({key('msg_a'): None}))
        assert status == 200 and set(undone['reads']) == {key('msg_b')}
        assert RoundReads().read(SESSION)['reads'] == undone['reads']  # What a restarted server would read.
        assert self.store.path(SESSION).parent == Path(self.settings.app_marks_dir) / 'round-reads'

    def test_a_conversation_not_on_screen_is_read_by_its_session_key(self):
        # The Programs rows' unread counts (marks.js peek): the same shard and reply as of=, addressed by the session key.
        written = self.request(method='POST', data=body({key('msg_a'): False}))[1]
        by_session = ROUTE + '?session=' + quote(SESSION, safe='')
        assert self.request(by_session) == (200, written)
        assert self.request(by_session + '&rev=' + quote(written['revision'], safe=''))[1]['unchanged'] is True
        status, other = self.request(ROUTE + '?session=' + quote(OTHER, safe=''))
        assert status == 200 and other['session'] == OTHER and other['reads'] == {}
        assert not self.store.path(OTHER).exists()  # a read writes nothing
        for route in (ROUTE + '?session=', ROUTE + '?session=claude:cc-nope', ROUTE + '?session=' + quote(key('msg_a'), safe=''),
                      by_session + '&of=' + quote(key('msg_a'), safe=''), by_session + '&session=' + quote(OTHER, safe='')):
            status, reply = self.request(route)
            assert (status, reply['status']) == (400, 'schema'), route

    def test_rev_answers_unchanged(self):
        first = self.request(of(key('msg_a')))[1]
        assert self.request(of(key('msg_a'), first['revision'])) == (200, {
            'schemaVersion': 1, 'kind': 'round-reads', 'session': SESSION, 'revision': first['revision'], 'unchanged': True})
        written = self.request(method='POST', data=body({key('msg_a'): True}))[1]
        status, reply = self.request(of(key('msg_a'), first['revision']))
        assert status == 200 and reply == written
        assert self.request(of(key('msg_a'), written['revision']))[1]['unchanged'] is True

    def test_query_and_body_schemas(self):
        for route in (ROUTE, ROUTE + '?of=', ROUTE + '?of=item:nope', ROUTE + '?rev=1',
                      of(key('msg_a')) + '&of=' + quote(key('msg_b'), safe=''), of(key('msg_a')) + '&x=1',
                      ROUTE + '?of', of(key('msg_a')) + '&rev=', ROUTE + '?of=' + 'x' * 5000):
            status, reply = self.request(route)
            assert (status, reply['status'], reply['schemaVersion']) == (400, 'schema', 1), route
        good = body({key('msg_a'): True})
        for data in (None, [], {}, {**good, 'schemaVersion': 2}, {**good, 'schemaVersion': True},
                     {**good, 'extra': 1}, {k: v for k, v in good.items() if k != 'session'},
                     {**good, 'session': 'claude:cc-nope'}, {**good, 'session': key('msg_a')}, {**good, 'set': []},
                     body({}), body({key('msg_a', OTHER): True}), body({'item:nope': True}), body({key('msg_a'): 1}),
                     body({key(f'msg_{n}'): True for n in range(2001)}), {'schemaVersion': 1, 'of': key('msg_a')}):
            status, reply = self.request(method='POST', data=data if data is not None else None,
                                         raw=b'null' if data is None else None)
            assert (status, reply['status']) == (400, 'schema'), str(data)[:80]
        assert self.request(method='POST', raw=b'{not json')[0] == 400
        assert not self.store.path(SESSION).exists()

    def test_unknown_kind_method_and_origin(self):
        for route in ('/api/marks/nope', '/api/marks/', '/api/marks/round-reads/x', '/api/marks/Round-Reads',
                      '/api/marks/' + 'a' * 70):
            for method in ('GET', 'POST'):
                status, reply = self.request(route, method, body({key('msg_a'): True}) if method == 'POST' else None)
                assert (status, reply['status']) == (404, 'missing'), (route, method)
        for route, method, headers, code in (
                (of(key('msg_a')), 'PUT', (), 405), (of(key('msg_a')), 'DELETE', (), 405),
                (ROUTE + '?of=x', 'POST', (), 403),
                (ROUTE, 'POST', (('Content-Type', 'text/plain'),), 403),
                (of(key('msg_a')), 'GET', (('Origin', 'http://foreign.invalid'),), 403),
                (ROUTE, 'POST', (('Origin', 'http://foreign.invalid'),), 403),
                (of(key('msg_a')), 'GET', (('Sec-Fetch-Site', 'cross-site'),), 403),
                (ROUTE, 'OPTIONS', (), 403)):
            status, reply = self.request(route, method, body({key('msg_a'): True}) if method == 'POST' else None, headers)
            assert status == code, (route, method, headers)
            assert reply['schemaVersion'] == 1
        assert not self.store.path(SESSION).exists()

    def test_the_phone_serve_policy(self):
        origin, login = 'https://pane.example.ts.net', 'dan@example.test'
        headers = [('Host', 'pane.example.ts.net'), ('Origin', origin), ('Tailscale-User-Login', login)]
        assert self.request(of(key('msg_a')), headers=headers)[0] == 403
        config = self.tmp / 'pane-remote.json'
        config.write_text(json.dumps({'origin': origin, 'login': login}))
        self.httpd.remote_origin_policy = server.load_remote_policy(config)
        assert self.request(method='POST', data=body({key('msg_a'): True}), headers=headers)[0] == 200
        assert list(self.request(of(key('msg_a')), headers=headers)[1]['reads']) == [key('msg_a')]

    def test_the_body_limit(self):
        status, reply = self.request(method='POST', raw=json.dumps(body({key('msg_a'): True}) | {'pad': 'x' * (512 * 1024)}).encode())
        assert (status, reply['status']) == (413, 'body-limit')
        many = body({key('msg_' + 'm' * 150 + f'{n:04d}'): True for n in range(2000)})
        assert len(json.dumps(many)) < 512 * 1024
        status, reply = self.request(method='POST', data=many)
        assert status == 200 and len(reply['reads']) == 2000

    def test_read_failures_answer_the_502_envelope(self):
        self.request(method='POST', data=body({key('msg_a'): True}))
        path = self.store.path(SESSION)
        path.write_text('{broken')
        status, reply = self.request(of(key('msg_a')))
        assert (status, reply) == (502, {'schemaVersion': 1, 'status': 'read-failure', 'error': reply['error']})
        assert path.read_text() == '{broken'  # A GET never copies aside or rewrites.

        def unreadable(target):
            if Path(target) == path:
                return 'unreadable', None, PermissionError(13, 'Permission denied', str(path))
            return real(target)
        real = server.marks.round_reads.mark_files.read_document
        with mock.patch.object(server.marks.round_reads.mark_files, 'read_document', unreadable):
            assert self.request(of(key('msg_a')))[0] == 502
            status, reply = self.request(method='POST', data=body({key('msg_b'): True}))
            assert (status, reply['status']) == (502, 'read-failure')
        assert path.read_text() == '{broken'  # Unreadable: the bytes unchanged.
        status, reply = self.request(method='POST', data=body({key('msg_b'): True}))
        assert status == 200 and list(reply['reads']) == [key('msg_b')]  # Unparseable: copied aside, then empty.
        assert [p.read_text() for p in path.parent.glob(path.name + '.unreadable-*')] == ['{broken']

    def test_the_server_registry_serves_round_reads_from_the_loader(self):
        registry = marks.Registry()
        kind = registry.kind('round-reads')
        assert kind is registry.kind('round-reads') and isinstance(kind, marks.RoundReadsKind)
        assert kind.store.folder == Path(self.settings.mark_path('round_reads'))
        assert kind.store.lock_dir == Path(self.settings.mark_lock('round_reads'))
        assert set(marks.KINDS) == {'round-reads', 'view-saved', 'model-choices', 'item-tags', 'stars', 'showcase', 'bookmarks', 'session-notes', 'view-roots', 'item-favorites'}
        saved = registry.kind('view-saved')
        assert isinstance(saved, marks.ViewSavedKind) and isinstance(saved.store, MarkDocument)
        assert saved.store.path == Path(self.settings.mark_path('view_saved'))
        assert saved.store.lock_path == Path(self.settings.mark_lock('view_saved'))


SAVED = '/api/marks/view-saved'
VIEW = 'view:node:ap:ROOT01'


def root(handle='[ap:ROOT01]', **extra):
    return {'id': 1, 'root': True, 'kind': 'node', 'handle': handle, 'how': 'node', 'name': 'Root one', 'from': 'outside', **extra}


def trail(*handles):
    return [root()] + [{'id': i + 2, 'handle': h, 'how': 'node', 'name': h} for i, h in enumerate(handles)]


def saved(changes):
    return {'schemaVersion': 1, 'set': changes}


class ViewSavedRoute(RouteCase):
    """view-saved through the same route: one document, valued entries, the same envelopes and codes."""

    def setUp(self):
        super().setUp()
        self.clock = Clock()
        self.kind = marks.ViewSavedKind(MarkDocument('view-saved', 'view_saved', clock=self.clock))
        self.httpd.marks = marks.Registry({'round-reads': marks.RoundReadsKind(self.store), 'view-saved': self.kind})

    def test_roundtrip_stamps_saved_and_noted_and_null_removes(self):
        assert self.request(SAVED) == (200, {'schemaVersion': 1, 'kind': 'view-saved', 'revision': '0', 'entries': {}})
        view = {'entries': trail('[ap:LINKA1]', '[ap:LINKB2]'), 'cursor': 1, 'note': '', 'device': 'phone'}
        status, written = self.request(SAVED, 'POST', saved({VIEW: view}))
        assert status == 200 and written['entries'] == {VIEW: {**view, 'saved': 1000.0}}
        assert self.request(SAVED) == (200, {k: v for k, v in written.items() if k not in marks.note_saves.RESULT_FIELDS})
        assert self.request(SAVED + '?rev=' + quote(written['revision'], safe=''))[1] == {
            'schemaVersion': 1, 'kind': 'view-saved', 'revision': written['revision'], 'unchanged': True}
        # The note alone changes: saved and device stay (the trail was saved on the phone); noted is stamped.
        self.clock.now = 2000.0
        status, noted = self.request(SAVED, 'POST', saved({VIEW: {**written['entries'][VIEW], 'note': '# why', 'device': 'desktop'}}))
        assert noted['entries'][VIEW] == {**view, 'note': '# why', 'saved': 1000.0, 'noted': 2000.0}
        # Save again from further down the trail: saved moves, the note and its time stay.
        self.clock.now = 3000.0
        again = {'entries': trail('[ap:LINKA1]', '[ap:LINKC3]'), 'cursor': 2, 'note': '# why', 'device': 'desktop'}
        status, moved = self.request(SAVED, 'POST', saved({VIEW: again}))
        assert moved['entries'][VIEW] == {**again, 'saved': 3000.0, 'noted': 2000.0}
        # Unstar, then Undo writes the previous value back whole.
        status, gone = self.request(SAVED, 'POST', saved({VIEW: None}))
        assert status == 200 and gone['entries'] == {}
        status, back = self.request(SAVED, 'POST', saved({VIEW: moved['entries'][VIEW]}))
        assert back['entries'] == moved['entries']
        assert marks.ViewSavedKind().read(None, None)['entries'] == back['entries']  # What a restarted server reads.
        assert not self.store.path(SESSION).exists()  # round-reads untouched.

    def test_query_body_and_key_schemas(self):
        for route in (SAVED + '?of=' + quote(key('msg_a'), safe=''), SAVED + '?x=1', SAVED + '?rev=', SAVED + '?rev=1&rev=2'):
            status, reply = self.request(route)
            assert (status, reply['status']) == (400, 'schema'), route
        view = {'entries': trail(), 'cursor': 0, 'note': ''}
        for data in (None, [], {}, saved({}), {**saved({VIEW: view}), 'schemaVersion': 2}, {**saved({VIEW: view}), 'extra': 1},
                     {'schemaVersion': 1, 'session': SESSION, 'set': {VIEW: view}},
                     saved({key('msg_a'): view}), saved({'program:K8FSEV': view}), saved({'node:ap:ROOT01': view}),
                     saved({'view:node:ROOT01': view}), saved({f'view:node:ap:R{n:05d}': view for n in range(101)}),
                     saved({VIEW: {**view, 'cursor': 1}}), saved({VIEW: {**view, 'entries': []}}),
                     saved({VIEW: {**view, 'note': 'x' * 16001}}), saved({VIEW: {**view, 'device': 'watch'}}),
                     saved({VIEW: {**view, 'extra': 1}}), saved({VIEW: {'cursor': 0}}), saved({VIEW: True}),
                     saved({VIEW: {**view, 'entries': [root()] + [{'id': 2}]}})):
            status, reply = self.request(SAVED, 'POST', data, raw=b'null' if data is None else None)
            assert (status, reply['status']) == (400, 'schema'), str(data)[:120]
        assert not self.kind.store.path.exists()
        status, reply = self.request(SAVED, 'POST', saved({VIEW: {**view, 'note': 'x' * 16000}}))
        assert status == 200 and len(reply['entries'][VIEW]['note']) == 16000

    def test_method_origin_and_the_body_limit(self):
        for route, method, headers, code in ((SAVED, 'PUT', (), 405), (SAVED + '?rev=1', 'POST', (), 403),
                                             (SAVED, 'POST', (('Content-Type', 'text/plain'),), 403),
                                             (SAVED, 'GET', (('Origin', 'http://foreign.invalid'),), 403),
                                             (SAVED, 'OPTIONS', (), 403)):
            status, reply = self.request(route, method, saved({VIEW: {'entries': trail(), 'cursor': 0}}) if method == 'POST' else None, headers)
            assert (status, reply['schemaVersion']) == (code, 1), (route, method, headers)
        status, reply = self.request(SAVED, 'POST', raw=json.dumps(saved({VIEW: {'entries': trail(), 'cursor': 0}}) | {'pad': 'x' * (512 * 1024)}).encode())
        assert (status, reply['status']) == (413, 'body-limit')
        assert not self.kind.store.path.exists()

    def test_read_failures_answer_the_502_envelope(self):
        self.request(SAVED, 'POST', saved({VIEW: {'entries': trail(), 'cursor': 0}}))
        path = self.kind.store.path
        path.write_text('{broken')
        status, reply = self.request(SAVED)
        assert (status, reply) == (502, {'schemaVersion': 1, 'status': 'read-failure', 'error': reply['error']})
        assert path.read_text() == '{broken'
        status, reply = self.request(SAVED, 'POST', saved({VIEW: {'entries': trail(), 'cursor': 0}}))
        assert status == 200 and list(reply['entries']) == [VIEW]
        assert [p.read_text() for p in path.parent.glob(path.name + '.unreadable-*')] == ['{broken']

    def test_uncached_sees_a_same_stamp_restore_and_a_rev_poll_stays_unchanged(self):
        view = {'entries': trail(), 'cursor': 0, 'note': 'old-note!', 'device': 'phone'}
        status, written = self.request(SAVED, 'POST', saved({VIEW: view}))
        assert status == 200
        rev = written['revision']
        path = self.kind.store.path
        stat = path.stat()
        raw = path.read_bytes()
        restored = raw.replace(b'old-note!', b'new-note!', 1)
        assert restored != raw and len(restored) == len(raw)
        path.write_bytes(restored)
        os.utime(path, ns=(stat.st_mtime_ns, stat.st_mtime_ns))
        assert self.request(SAVED + '?rev=' + quote(rev, safe=''))[1]['unchanged'] is True
        status, fresh = self.request(SAVED + '?uncached=1&rev=' + quote(rev, safe=''))
        assert status == 200 and fresh['entries'][VIEW]['note'] == 'new-note!'


class RoundReadsUncached(RouteCase):
    def test_uncached_sees_a_same_stamp_restore(self):
        status, written = self.request(method='POST', data=body({key('msg_a'): True}))
        assert status == 200
        rev = written['revision']
        path = self.store.path(SESSION)
        stat = path.stat()
        raw = path.read_bytes()
        restored = raw.replace(b'1234.5', b'1234.6', 1)
        assert restored != raw and len(restored) == len(raw)
        path.write_bytes(restored)
        os.utime(path, ns=(stat.st_mtime_ns, stat.st_mtime_ns))
        assert self.request(of(key('msg_a'), rev))[1]['unchanged'] is True
        status, fresh = self.request(of(key('msg_a')) + '&uncached=1')
        assert status == 200 and fresh['reads'][key('msg_a')]['at'] == 1234.6


class ItemFavoritesAlias(unittest.TestCase):
    """U18: /api/item-stars and /api/marks/item-favorites are one injected store.

    Fails before the kind exists (the marks URL is 404) and before a damaged index
    stops reading as an empty list.
    """

    def setUp(self):
        folder = tempfile.TemporaryDirectory(dir='/tmp/opencode')
        self.addCleanup(folder.cleanup)
        tmp = Path(folder.name)
        config = tmp / 'history.json'
        config.write_text(json.dumps({name: str(tmp / value) for name, value in (
            ('library_dir', 'library'), ('lock_dir', 'locks'),
            ('archive_path', 'archive.sqlite3'), ('export_dir', 'exports'))}))
        patch = mock.patch.dict(os.environ, {'OC_SESSION_HISTORY_CONFIG': str(config)})
        patch.start()
        self.addCleanup(patch.stop)
        from item_stars import ItemStars
        self.store = ItemStars(tmp / 'library' / 'item-favorites', tmp / 'locks' / 'items.lock', clock=lambda: 50)
        self.httpd = httpd = ThreadingHTTPServer(('127.0.0.1', 0), server.Handler)
        httpd.item_stars = self.store
        thread = threading.Thread(target=httpd.serve_forever, daemon=True)
        thread.start()

        def stop():
            httpd.shutdown()
            httpd.server_close()
            thread.join()
        self.addCleanup(stop)
        self.key = 'item:opencode:ses_abcdefgh@msg_user1'

    def request(self, route, method='GET', data=None):
        conn = http.client.HTTPConnection('127.0.0.1', self.httpd.server_address[1], timeout=15)
        body = json.dumps(data).encode() if data is not None else None
        headers = {'Content-Type': 'application/json'} if body else {}
        conn.request(method, route, body=body, headers=headers)
        response = conn.getresponse()
        raw = response.read()
        conn.close()
        return response.status, json.loads(raw) if raw else None

    def test_u18_alias_and_kind_share_the_injected_store(self):
        self.store.star(self.key, lambda: (
            {'kind': 'message', 'role': 'user', 'excerpt': 'hi', 'availability': 'full', 'session': 'opencode:ses_abcdefgh'},
            {'schemaVersion': 1, 'key': self.key, 'kind': 'message', 'text': 'hi'}))
        alias_status, alias = self.request('/api/item-stars')
        kind_status, kind = self.request('/api/marks/item-favorites')
        self.assertEqual(alias_status, 200, alias)
        self.assertEqual(kind_status, 200, kind)
        self.assertEqual(kind.get('kind'), 'item-favorites')
        self.assertIn(self.key, alias['stars'])
        self.assertIn(self.key, kind['entries'])
        self.assertIs(self.httpd.item_stars, self.store)

    def test_u18_malformed_index_get_is_unavailable(self):
        self.store.star(self.key, lambda: (
            {'kind': 'message', 'role': 'user', 'excerpt': 'hi', 'availability': 'full', 'session': 'opencode:ses_abcdefgh'},
            {'schemaVersion': 1, 'key': self.key, 'kind': 'message', 'text': 'hi'}))
        self.store.index_path.write_text('not-json', encoding='utf-8')
        self.store._stamp = None
        status, payload = self.request('/api/item-stars')
        self.assertEqual(status, 502, payload)
        self.assertEqual(payload.get('status'), 'read-failure')
        self.assertNotEqual(payload.get('stars'), {})
        kind_status, kind = self.request('/api/marks/item-favorites')
        self.assertEqual(kind_status, 502, kind)
        self.assertEqual(kind.get('status'), 'read-failure')


if __name__ == '__main__':
    unittest.main()
