"""/api/marks/<kind>: the marks layer's one route over the migrated engine store.

round-reads, view-saved and the legacy marks are served from one private, migrated ``engine.sqlite3``
(``_mark_store_fixture``): no Library document, shard or lock file is read or written. Every kind reads that store
itself, per request (``mark_document.read_marks``); ``hub_fixture`` only makes sure that store exists and carries
its cutover stamps.
"""
import sys
import tempfile
import http.client
import json
import threading
import time
from http.server import ThreadingHTTPServer
from pathlib import Path
import unittest
from unittest import mock
from urllib.parse import quote

import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa
from jwt.algorithms import RSAAlgorithm

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _mark_store_fixture import T0, scenario, seed_view, sql_rows  # noqa: E402  (also sets the pane and scripts paths)

import hub_fixture  # noqa: E402  (the private migrated store every reader opens)
import marks  # noqa: E402
import server  # noqa: E402
from mark_document import MarkDocument  # noqa: E402
from round_reads import RoundReads  # noqa: E402

TEAM = 'fixture-team.cloudflareaccess.com'
AUD = 'fixture-aud-0123456789abcdef'
EMAIL = 'dan@example.test'  # fixture only, never Dan's configuration
RSA_KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)
KID = 'fixture-kid-1'


def access_token():
    """One locally signed RS256 Access token for the configured Dan identity, with no network."""
    now = int(time.time())
    payload = {'aud': [AUD], 'iss': 'https://' + TEAM, 'email': EMAIL, 'iat': now, 'nbf': now,
               'exp': now + 600, 'type': 'app', 'sub': 'fixture-user'}
    return jwt.encode(payload, RSA_KEY, algorithm='RS256', headers={'kid': KID})


def verifier():
    """The real Cloudflare verifier over the fixture's own published key, no network."""
    from cloudflare_access import AccessVerifier
    jwks = {'keys': [{**json.loads(RSAAlgorithm.to_jwk(RSA_KEY.public_key())), 'kid': KID,
                      'alg': 'RS256', 'use': 'sig'}]}
    return AccessVerifier(TEAM, AUD, EMAIL, fetch=lambda url: jwks)


def dan_door():
    return {'Cf-Access-Jwt-Assertion': access_token()}


class Clock:
    def __init__(self, now=1000.0):
        self.now = now

    def __call__(self):
        return self.now


ROUTE = '/api/marks/round-reads'
SESSION = 'claude:cc-11111111-2222-4333-8444-555555555555'
OTHER = 'opencode:ses_abcdefgh'
SINCE = 1234.5


def key(message, session=SESSION):
    """The item key a request sends (the full canonical session key)."""
    return f'item:{session}@{message}'


def wire_key(message, session=SESSION):
    """The engine-free item key the store answers with (engine.mark.addresses.to_wire)."""
    return f'item:{session.partition(":")[2]}@{message}'


def of(item, rev=None):
    return ROUTE + '?of=' + quote(item, safe='') + ('&rev=' + quote(rev, safe='') if rev is not None else '')


def body(changes, session=SESSION):
    return {'schemaVersion': 1, 'session': session, 'set': changes}


def document(reply):
    """A reply without its revision.

    The revision is opaque; a round-reads read and its write both answer the store's own counters (this
    conversation's shard and the baseline), so only the document (schema, kind, shard, entries/reads) is compared.
    """
    return {key: value for key, value in reply.items() if key != 'revision'}


class RouteCase(unittest.TestCase):
    """An ephemeral pane server over a private migrated engine store, serving round-reads from self.store."""

    def setUp(self):
        folder = Path('/tmp/opencode')
        folder.mkdir(parents=True, exist_ok=True)
        self._folder = tempfile.TemporaryDirectory(dir=str(folder))
        self.addCleanup(self._folder.cleanup)
        self.tmp = tmp = Path(self._folder.name)
        patch = pytest.MonkeyPatch()
        self.addCleanup(patch.undo)
        self.path, self.settings = scenario(tmp, patch)
        self.seed()
        # The private migrated store is the only preparation: round-reads reads it directly, per request.
        hub_fixture.bind(self.path)
        self.store = RoundReads(clock=lambda: SINCE)
        self.httpd = httpd = ThreadingHTTPServer(('127.0.0.1', 0), server.Handler)
        httpd.marks = marks.Registry({'round-reads': marks.RoundReadsKind(self.store)})
        httpd.access_verifier = verifier()
        thread = threading.Thread(target=httpd.serve_forever, daemon=True)
        thread.start()

        def stop():
            httpd.shutdown()
            httpd.server_close()
            thread.join()
        self.addCleanup(stop)

    def seed(self):
        """The raw fixture rows the next store read answers; a raw seed needs no re-bind."""
        sql_rows(self.path, "INSERT INTO mark_meta VALUES ('round_reads_since',?,?)", (str(SINCE), T0))

    def request(self, route=ROUTE, method='GET', data=None, headers=(), raw=None, door=False):
        payload = raw if raw is not None else json.dumps(data).encode() if data is not None else None
        fields = list(headers)
        if door:
            fields.extend(dan_door().items())
        conn = http.client.HTTPConnection('127.0.0.1', self.httpd.server_address[1], timeout=15)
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
    def round_rows(self, session=SESSION):
        return sql_rows(self.path, "SELECT * FROM mark_marks WHERE kind='read' AND cleared_at IS NULL AND subject LIKE ?",
                        ('turn:' + session.partition(':')[2] + '@%',))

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
                    status, reply = self.request(method='POST', raw=b'x' * (512 * 1024 + 1), door=True)
                self.assertEqual((status, reply['status']), (413, 'body-limit'))

    def test_roundtrip_addressed_by_any_stamped_key(self):
        status, reply = self.request(of(key('msg_a')))
        assert status == 200 and reply == {'schemaVersion': 1, 'kind': 'round-reads', 'session': SESSION,
                                           'since': SINCE, 'revision': reply['revision'], 'reads': {}}
        status, written = self.request(method='POST', data=body({key('msg_a'): True, key('msg_b'): False}), door=True)
        assert status == 200 and written['reads'] == {wire_key('msg_a'): {'read': True, 'at': SINCE},
                                                      wire_key('msg_b'): {'read': False, 'at': SINCE}}
        # A call key and an unrelated message of the same conversation address the same shard.
        for item in (key('msg_zzz'), key('msg_a') + '/toolu_01abc'):
            status, reply = self.request(of(item))
            assert status == 200 and document(reply) == document(written), item
        assert self.request(of(key('msg_a', OTHER)))[1]['reads'] == {}
        status, undone = self.request(method='POST', data=body({key('msg_a'): None}), door=True)
        assert status == 200 and set(undone['reads']) == {wire_key('msg_b')}
        assert RoundReads().read(SESSION)['reads'] == undone['reads']  # What a restarted server would read.
        assert len(self.round_rows()) == 1

    def test_a_conversation_not_on_screen_is_read_by_its_session_key(self):
        # The Programs rows' unread counts (marks.js peek): the same shard and reply as of=, addressed by the session key.
        written = self.request(method='POST', data=body({key('msg_a'): False}), door=True)[1]
        by_session = ROUTE + '?session=' + quote(SESSION, safe='')
        status, current = self.request(by_session)
        assert status == 200 and document(current) == document(written)
        assert self.request(by_session + '&rev=' + quote(current['revision'], safe=''))[1]['unchanged'] is True
        status, other = self.request(ROUTE + '?session=' + quote(OTHER, safe=''))
        assert status == 200 and other['session'] == OTHER and other['reads'] == {}
        assert not [row for row in self.round_rows(OTHER)]  # a read writes nothing
        for route in (ROUTE + '?session=', ROUTE + '?session=claude:cc-nope', ROUTE + '?session=' + quote(key('msg_a'), safe=''),
                      by_session + '&of=' + quote(key('msg_a'), safe=''), by_session + '&session=' + quote(OTHER, safe='')):
            status, reply = self.request(route)
            assert (status, reply['status']) == (400, 'schema'), route

    def test_rev_answers_unchanged(self):
        first = self.request(of(key('msg_a')))[1]
        assert self.request(of(key('msg_a'), first['revision'])) == (200, {
            'schemaVersion': 1, 'kind': 'round-reads', 'session': SESSION, 'revision': first['revision'], 'unchanged': True})
        written = self.request(method='POST', data=body({key('msg_a'): True}), door=True)[1]
        status, reply = self.request(of(key('msg_a'), first['revision']))
        # The write moved this conversation's revision (the store's own shard counter), so the old stamp is stale.
        assert status == 200 and document(reply) == document(written) and reply['revision'] != first['revision']
        assert self.request(of(key('msg_a'), reply['revision']))[1]['unchanged'] is True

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
                                         raw=b'null' if data is None else None, door=True)
            assert (status, reply['status']) == (400, 'schema'), str(data)[:80]
        assert self.request(method='POST', raw=b'{not json', door=True)[0] == 400
        assert self.round_rows() == []

    def test_unknown_kind_method_and_origin(self):
        for route in ('/api/marks/nope', '/api/marks/', '/api/marks/round-reads/x', '/api/marks/Round-Reads',
                      '/api/marks/' + 'a' * 70):
            for method in ('GET', 'POST'):
                status, reply = self.request(route, method, body({key('msg_a'): True}) if method == 'POST' else None, door=method == 'POST')
                assert (status, reply['status']) == (404, 'missing'), (route, method)
        for route, method, headers, code, status in (
                (of(key('msg_a')), 'PUT', (), 405, 'method'),
                (of(key('msg_a')), 'DELETE', (), 405, 'method'),
                (ROUTE + '?of=x', 'POST', (), 403, 'origin'),
                (ROUTE, 'POST', (('Content-Type', 'text/plain'),), 403, 'origin')):
            reply_data = body({key('msg_a'): True}) if method == 'POST' else None
            status_code, reply = self.request(route, method, reply_data, headers, door=True)
            assert status_code == code, (route, method, headers)
            assert reply['schemaVersion'] == 1 and reply['status'] == status
        # Loopback alone cannot write Class C marks; a verified Dan door is required.
        status_code, reply = self.request(method='POST', data=body({key('msg_a'): True}))
        assert (status_code, reply['status']) == (403, 'dan_door_required')
        # Cross-origin preflight is refused by the one handler, never the retired Origin header check.
        status_code, reply = self.request(ROUTE, 'OPTIONS')
        assert status_code == 403 and reply['status'] == 'preflight_not_admitted'
        assert self.round_rows() == []

    def test_the_phone_serve_policy(self):
        # Declared Host/Origin/Tailscale headers are never an identity; loopback reads work and loopback writes need a Dan door.
        origin, login = 'https://pane.example.ts.net', 'dan@example.test'
        headers = [('Host', 'pane.example.ts.net'), ('Origin', origin), ('Tailscale-User-Login', login)]
        assert self.request(of(key('msg_a')), headers=headers)[0] == 200
        status_code, reply = self.request(method='POST', data=body({key('msg_a'): True}), headers=headers)
        assert (status_code, reply['status']) == (403, 'dan_door_required')
        status_code, _ = self.request(method='POST', data=body({key('msg_a'): True}), headers=headers, door=True)
        assert status_code == 200
        assert list(self.request(of(key('msg_a')), headers=headers)[1]['reads']) == [wire_key('msg_a')]

    def test_the_body_limit(self):
        status, reply = self.request(method='POST', raw=json.dumps(body({key('msg_a'): True}) | {'pad': 'x' * (512 * 1024)}).encode(), door=True)
        assert (status, reply['status']) == (413, 'body-limit')
        many = body({key('msg_' + 'm' * 150 + f'{n:04d}'): True for n in range(2000)})
        assert len(json.dumps(many)) < 512 * 1024
        status, reply = self.request(method='POST', data=many, door=True)
        assert status == 200 and len(reply['reads']) == 2000

    def test_the_server_registry_serves_round_reads_from_the_shared_store(self):
        kind = self.httpd.marks.kind('round-reads')
        assert kind.store is self.store and isinstance(kind, marks.RoundReadsKind)
        registry = marks.Registry({'round-reads': marks.RoundReadsKind(self.store),
                                   'view-saved': marks.ViewSavedKind(MarkDocument('view-saved', 'view_saved'))})
        assert set(marks.KINDS) == {'round-reads', 'view-saved', 'model-choices', 'item-tags', 'stars', 'showcase',
                                    'bookmarks', 'session-notes', 'view-roots', 'item-favorites'}
        assert registry.kind('round-reads').store is self.store
        assert isinstance(registry.kind('view-saved'), marks.ViewSavedKind)


SAVED = '/api/marks/view-saved'
VIEW_ID = 'vw_0123456789abcdef'
VIEW = 'view:' + VIEW_ID


def wire(reply):
    return {key: value for key, value in reply.items() if key not in marks.note_saves.RESULT_FIELDS}


def descriptor(ref='[ap:ROOT01]', *, note=None, device=None, title=None, spec=None):
    value = {'root_kind': 'node', 'root_ref': ref, 'renderSpec': spec or {'root': ref}, 'whole': True}
    if note is not None:
        value['note'] = note
    if device is not None:
        value['device'] = device
    if title is not None:
        value['rootTitle'] = title
    return value


def saved(changes):
    return {'schemaVersion': 1, 'set': changes}


class ViewSavedRoute(RouteCase):
    """view-saved through the same route: the typed saved-view document, the same envelopes and codes."""

    def seed(self):
        super().seed()
        seed_view(self.path, ref='[ap:ROOT01]', view_id=VIEW_ID)

    def setUp(self):
        super().setUp()
        self.clock = Clock()
        self.kind = marks.ViewSavedKind(MarkDocument('view-saved', 'view_saved', clock=lambda: self.clock.now))
        self.httpd.marks = marks.Registry({'round-reads': marks.RoundReadsKind(self.store), 'view-saved': self.kind})

    def test_roundtrip_stamps_saved_and_noted_and_null_removes(self):
        status, written = self.request(SAVED, 'POST', saved({VIEW: descriptor(device='phone')}), door=True)
        assert status == 200 and written['entries'][VIEW]['saved'] == 1000.0
        assert written['entries'][VIEW]['root_ref'] == '[ap:ROOT01]'
        status, got = self.request(SAVED)
        assert status == 200 and document(got) == document(wire(written))
        assert self.request(SAVED + '?rev=' + quote(got['revision'], safe=''))[1] == {
            'schemaVersion': 1, 'kind': 'view-saved', 'revision': got['revision'], 'unchanged': True}
        # The note alone changes: saved and device stay (the trail was saved on the phone); noted is stamped.
        self.clock.now = 2000.0
        status, noted = self.request(SAVED, 'POST', saved({VIEW: {'text': '# why', 'base': ''}}), door=True)
        assert noted['entries'][VIEW]['note'] == '# why'
        assert noted['entries'][VIEW]['saved'] == 1000.0 and noted['entries'][VIEW]['device'] == 'phone'
        assert noted['entries'][VIEW]['noted'] == 2000.0
        # A later descriptor save moves 'saved' and keeps the note and its time.
        self.clock.now = 3000.0
        status, moved = self.request(SAVED, 'POST', saved({VIEW: descriptor(device='desktop', title='Renamed')}), door=True)
        assert moved['entries'][VIEW]['saved'] == 3000.0 and moved['entries'][VIEW]['noted'] == 2000.0
        assert moved['entries'][VIEW]['rootTitle'] == 'Renamed'
        # Unsave, then Undo writes the previous value back whole.
        status, gone = self.request(SAVED, 'POST', saved({VIEW: None}), door=True)
        assert status == 200 and gone['entries'] == {}
        status, back = self.request(SAVED, 'POST', saved({VIEW: descriptor(device='desktop', title='Renamed')}), door=True)
        assert set(back['entries']) == {VIEW} and back['entries'][VIEW]['root_ref'] == '[ap:ROOT01]'
        assert marks.ViewSavedKind().read(None, None)['entries'] == back['entries']  # what a restarted server reads
        assert self.round_rows() == []  # round-reads untouched.

    def round_rows(self):
        return sql_rows(self.path, "SELECT * FROM mark_marks WHERE kind='read'")

    def test_query_body_and_key_schemas(self):
        for route in (SAVED + '?of=' + quote(key('msg_a'), safe=''), SAVED + '?x=1', SAVED + '?rev=', SAVED + '?rev=1&rev=2'):
            status, reply = self.request(route)
            assert (status, reply['status']) == (400, 'schema'), route
        view = descriptor()
        for data in (None, [], {}, saved({}), {**saved({VIEW: view}), 'schemaVersion': 2}, {**saved({VIEW: view}), 'extra': 1},
                     {'schemaVersion': 1, 'session': SESSION, 'set': {VIEW: view}},
                     saved({key('msg_a'): view}), saved({'program:K8FSEV': view}), saved({'node:ap:ROOT01': view}),
                     saved({'view:node:ROOT01': view}), saved({f'view:node:ap:R{n:05d}': view for n in range(101)}),
                     saved({VIEW: {**view, 'cursor': 1}}), saved({VIEW: {**view, 'entries': []}}),
                     saved({VIEW: {**view, 'note': 'x' * 16001}}), saved({VIEW: {**view, 'device': 'watch'}}),
                     saved({VIEW: {**view, 'extra': 1}}), saved({VIEW: {'whole': True}}), saved({VIEW: True}),
                     saved({VIEW: {**view, 'root_kind': 'nope'}}), saved({VIEW: {**view, 'whole': False}})):
            status, reply = self.request(SAVED, 'POST', data, raw=b'null' if data is None else None, door=True)
            assert (status, reply['status']) == (400, 'schema'), str(data)[:120]
        assert self.kind.store.read()['entries'][VIEW].get('note') == ''  # nothing malformed was written
        status, reply = self.request(SAVED, 'POST', saved({VIEW: {**view, 'note': 'x' * 16000}}), door=True)
        assert status == 200 and len(reply['entries'][VIEW]['note']) == 16000

    def test_method_origin_and_the_body_limit(self):
        for route, method, headers, code, status in ((SAVED, 'PUT', (), 405, 'method'), (SAVED + '?rev=1', 'POST', (), 403, 'origin'),
                                                     (SAVED, 'POST', (('Content-Type', 'text/plain'),), 403, 'origin')):
            status_code, reply = self.request(route, method, saved({VIEW: descriptor()}) if method == 'POST' else None, headers, door=True)
            assert status_code == code and reply['schemaVersion'] == 1 and reply['status'] == status, (route, method, headers)
        # A GET ignores declared Origin/Sec-Fetch-Site headers; loopback writes need a Dan door.
        assert self.request(SAVED, 'GET', headers=(('Origin', 'http://foreign.invalid'), ('Sec-Fetch-Site', 'cross-site')))[0] == 200
        status_code, reply = self.request(SAVED, 'POST', saved({VIEW: descriptor()}))
        assert (status_code, reply['status']) == (403, 'dan_door_required')
        status_code, reply = self.request(SAVED, 'OPTIONS')
        assert status_code == 403 and reply['status'] == 'preflight_not_admitted'
        status, reply = self.request(SAVED, 'POST', raw=json.dumps(saved({VIEW: descriptor()}) | {'pad': 'x' * (512 * 1024)}).encode(), door=True)
        assert (status, reply['status']) == (413, 'body-limit')


class ItemFavoritesAlias(unittest.TestCase):
    """U18: /api/item-stars and /api/marks/item-favorites are one injected store over the engine store."""

    def setUp(self):
        folder = Path('/tmp/opencode')
        folder.mkdir(parents=True, exist_ok=True)
        self._folder = tempfile.TemporaryDirectory(dir=str(folder))
        self.addCleanup(self._folder.cleanup)
        patch = pytest.MonkeyPatch()
        self.addCleanup(patch.undo)
        self.path, self.settings = scenario(Path(self._folder.name), patch)
        hub_fixture.bind(self.path)
        from item_stars import ItemStars
        self.store = ItemStars(clock=lambda: 50)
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
        self.assertIs(self.httpd.item_stars, self.store)
        wire = 'item:ses_abcdefgh@msg_user1'
        self.assertIn(wire, alias['stars'])
        self.assertIn(wire, kind['entries'])


if __name__ == '__main__':
    unittest.main()
