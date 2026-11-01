"""/api/marks/<kind>: the marks layer's one route, served for round-reads, with a scratch Library and WSL lock home only."""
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
from round_reads import RoundReads

ROUTE = '/api/marks/round-reads'
SESSION = 'claude:cc-11111111-2222-4333-8444-555555555555'
OTHER = 'opencode:ses_abcdefgh'


def key(message, session=SESSION):
    return f'item:{session}@{message}'


def of(item, rev=None):
    return ROUTE + '?of=' + quote(item, safe='') + ('&rev=' + quote(rev, safe='') if rev is not None else '')


def body(changes, session=SESSION):
    return {'schemaVersion': 1, 'session': session, 'set': changes}


class MarksRoute(unittest.TestCase):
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
        conn.endheaders(payload)
        reply = conn.getresponse()
        read = reply.read()
        assert reply.getheader('Access-Control-Allow-Origin') is None
        conn.close()
        return reply.status, json.loads(read) if read else None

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
        assert set(marks.KINDS) == {'round-reads'}


if __name__ == '__main__':
    unittest.main()
