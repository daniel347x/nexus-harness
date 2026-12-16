"""Remote-door & phone policy through 9h server.Handler (Cloudflare Access + Dan door + loopback)."""
import scratch_settings
import contextlib
import http.client
from http.server import ThreadingHTTPServer
import io
import json
from pathlib import Path
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

import jwt
from cryptography.hazmat.primitives.asymmetric import rsa
from jwt.algorithms import RSAAlgorithm

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / 'scripts'))
import server
from cloudflare_access import AccessVerifier
from claude_live import ClaudeFacade
from claude_reader import ClaudeReader
from test_claude_live import EX, InertHost, _InertRoom, host_room

TEAM = 'fixture-team.cloudflareaccess.com'
AUD = 'fixture-aud-0123456789abcdef'
EMAIL = 'dan@example.test'  # Fixture only, never Dan's configuration.
RSA_KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)
OTHER_KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)
KID = 'fixture-kid-1'


def make_jwt(*, key=RSA_KEY, email=EMAIL, aud=AUD, iss='https://' + TEAM, exp_offset=600):
    now = int(time.time())
    payload = {'aud': [aud], 'iss': iss, 'email': email, 'iat': now, 'nbf': now,
               'exp': now + exp_offset, 'type': 'app', 'sub': 'fixture-user'}
    return jwt.encode(payload, key, algorithm='RS256', headers={'kid': KID})


def make_verifier():
    jwks = {'keys': [{**json.loads(RSAAlgorithm.to_jwk(RSA_KEY.public_key())), 'kid': KID,
                      'alg': 'RS256', 'use': 'sig'}]}
    return AccessVerifier(TEAM, AUD, EMAIL, fetch=lambda url: jwks)


class PhoneRemoteTests(unittest.TestCase):
    COMPANION_COMMIT = 'a' * 40
    NEXUS_COMMIT = 'b' * 40

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.config = Path(self.temp.name) / 'pane-remote.json'
        self.host = InertHost()
        self.host.attach(self.temp.name)
        self.reader = ClaudeFacade(ClaudeReader(), self.host, room=host_room(self.host))
        self.httpd = ThreadingHTTPServer(('127.0.0.1', 0), server.Handler)
        self.httpd.claude_reader = self.reader
        self.httpd.room = _InertRoom(self.host)
        self.httpd.companion_source = {'schema': 1, 'repository': 'opencode-companion',
                                       'commit': self.COMPANION_COMMIT, 'root': self.temp.name}
        self.httpd.nexus_source = {'schema': 1, 'repository': 'workflowy-nexus-mcp-tools',
                                   'commit': self.NEXUS_COMMIT, 'root': self.temp.name}
        self.port = self.httpd.server_address[1]
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.thread.start()

    def tearDown(self):
        self.httpd.shutdown()
        self.httpd.server_close()
        self.thread.join()
        self.temp.cleanup()

    def enable(self):
        verifier = make_verifier()
        self.httpd.access_verifier = verifier
        return verifier

    def dan_headers(self, *, token=None):
        return [('Host', f'127.0.0.1:{self.port}'),
                ('Cf-Access-Jwt-Assertion', make_jwt() if token is None else token)]

    def loopback_headers(self):
        return [('Host', f'127.0.0.1:{self.port}')]

    def request(self, route, headers=None, method='GET', data=None):
        raw = json.dumps(data).encode() if data is not None else None
        connection = http.client.HTTPConnection('127.0.0.1', self.port, timeout=15)
        connection.putrequest(method, route, skip_host=True)
        for name, value in (headers if headers is not None else self.loopback_headers()):
            connection.putheader(name, value)
        if raw is not None:
            connection.putheader('Content-Type', 'application/json')
            connection.putheader('Content-Length', str(len(raw)))
        connection.endheaders(raw)
        response = connection.getresponse()
        payload = response.read()
        result = (response.status, dict(response.getheaders()),
                  json.loads(payload) if 'application/json' in response.getheader('Content-Type', '') else payload)
        connection.close()
        return result

    def test_phone_page_and_trailing_slash_stamp_published_assets_and_reject_unversioned(self):
        self.enable()
        for route in ('/m', '/m/', '/m.html'):
            for headers in (self.loopback_headers(), self.dan_headers()):
                with self.subTest(route=route, dan=len(headers) > 1):
                    code, resp_headers, html = self.request(route, headers)
                    self.assertEqual(code, 200)
                    self.assertIn(b'id="m-actions"', html)
                    self.assertIn(b'id="m-programs-host"', html)
                    self.assertIn(f'src="/src/companion/{self.COMPANION_COMMIT}/m.js"'.encode(), html)
                    self.assertIn(f'src="/src/companion/{self.COMPANION_COMMIT}/v2/v2-programs-pane.js"'.encode(), html)
                    self.assertIn(f'href="/src/companion/{self.COMPANION_COMMIT}/m.webmanifest"'.encode(), html)
                    self.assertNotIn(b'src="/m.js"', html)
                    self.assertNotIn('Access-Control-Allow-Origin', resp_headers)
        self.assertEqual(self.request('/m.js', self.dan_headers())[0], 404, 'unversioned companion assets are gone')
        self.assertEqual(self.request('/m.webmanifest', self.dan_headers())[0], 404, 'unversioned manifests are gone')
        self.assertEqual(self.request('/m', self.dan_headers(token=make_jwt(key=OTHER_KEY)))[0], 403)
        self.assertEqual(self.request('/m', self.dan_headers(), 'OPTIONS')[0], 403)

    def test_navigation_and_shared_activity_route_pass_and_refuse_bad_jwt(self):
        self.enable()
        for headers in (self.loopback_headers(), self.dan_headers()):
            code, _, html = self.request('/sessions', headers)
            self.assertEqual(code, 200)
            self.assertIn(b'<html', html)
            self.assertEqual(self.request('/api/claude/sessions', headers)[0], 200)
            self.assertEqual(self.request('/api/pane-quiet', headers)[0], 200)
        for bad in (make_jwt(key=OTHER_KEY), make_jwt(email='wrong@example.test'),
                    make_jwt(aud='wrong-aud'), make_jwt(exp_offset=-60), 'not-a-jwt'):
            with self.subTest(bad=bad[:16]):
                code, resp_headers, body = self.request('/api/claude/sessions', self.dan_headers(token=bad))
                self.assertEqual(code, 403, body)
                self.assertNotIn('Access-Control-Allow-Origin', resp_headers)

    def test_glimpse_routes_files_and_reserved_pages_enforce_dan_door_and_verifier(self):
        from test_glimpse_routes import FakeClient
        client = FakeClient()
        self.httpd.glimpse_client_factory = lambda: client
        assets = Path(self.temp.name) / 'workflowy-glimpse-cache'
        assets.mkdir()
        (assets / 'marked.min.js').write_bytes(b'/*! marked v15.0.12 */')
        pages = Path(self.temp.name) / 'static'
        pages.mkdir()
        for name in server.GLIMPSE_PAGES:
            (pages / name).write_bytes(b'B3 placeholder fixture, not a production page')
        routes = [('/api/glimpse/render', 'POST', {'kind': 'parcel', 'value': {'node': 'abcd1234'}}),
                  ('/api/glimpse/catalog', 'GET', None),
                  ('/api/glimpse/cache-refresh', 'POST', {}),
                  (f'/src/nexus/{self.NEXUS_COMMIT}/marked.min.js', 'GET', None),
                  *[('/' + name, 'GET', None) for name in server.GLIMPSE_PAGES]]
        with patch.object(server, 'STATIC', pages):
            # With verifier OFF, any Cf-Access-Jwt-Assertion is refused before touching Glimpse.
            for route, method, data in routes:
                before = len(client.calls)
                self.assertEqual(self.request(route, self.dan_headers(), method, data)[0], 403)
                self.assertEqual(len(client.calls), before)
            # Class A cache-refresh requires a Dan door (refused on bare loopback).
            self.assertEqual(self.request('/api/glimpse/cache-refresh', self.loopback_headers(), 'POST', {})[0], 403)
            self.enable()
            for route, method, data in routes:
                with self.subTest(route=route):
                    self.httpd.glimpse_refresh_attempt = None
                    code, resp_headers, _ = self.request(route, self.dan_headers(), method, data)
                    self.assertEqual(code, 200)
                    self.assertNotIn('Access-Control-Allow-Origin', resp_headers)
                    before = len(client.calls)
                    self.assertEqual(self.request(route, self.dan_headers(token=make_jwt(key=OTHER_KEY)), method, data)[0], 403)
                    self.assertEqual(len(client.calls), before)
                    self.assertEqual(self.request(route, self.dan_headers(), 'OPTIONS')[0], 403)

    def test_phone_opencode_programs_route_and_verifier_enforcement(self):
        calls = []

        class SidebarReads:
            def programs(self):
                calls.append('programs')
                return {'schemaVersion': 1, 'backend': 'opencode', 'status': 'complete', 'sessions': []}

        self.httpd.opencode_programs = SidebarReads()
        route = '/api/opencode/programs'
        self.assertEqual(self.request(route, self.dan_headers())[0], 403)  # verifier OFF
        self.assertEqual(calls, [])
        self.enable()
        code, resp_headers, data = self.request(route, self.dan_headers())
        self.assertEqual((code, data['backend']), (200, 'opencode'))
        self.assertNotIn('Access-Control-Allow-Origin', resp_headers)
        self.assertEqual(self.request(route, self.dan_headers(), 'POST')[0], 404)
        self.assertEqual(self.request(route, self.dan_headers(), 'OPTIONS')[0], 403)
        self.assertEqual(self.request(route, self.dan_headers(token=make_jwt(email='wrong@example.test')))[0], 403)
        self.assertEqual(calls, ['programs'])

    def test_phone_usage_and_telemetry_routes_enforce_door_and_strict_query(self):
        usage_calls = []
        self.httpd.usage_reader = lambda args: (usage_calls.append(dict(args)) or {'schemaVersion': 1, 'ok': True})
        telemetry_calls = []

        class Telemetry:
            def program(self, core):
                telemetry_calls.append(('program', core))
                return {'schemaVersion': 1, 'backend': 'telemetry', 'status': 'complete', 'program': f'[ap:{core}]', 'sessions': {}}

            def sessions(self, sids):
                telemetry_calls.append(('sessions', tuple(sids)))
                return {'schemaVersion': 1, 'backend': 'telemetry', 'status': 'complete', 'program': None, 'sessions': {}}

        self.httpd.telemetry = Telemetry()
        self.assertEqual(self.request('/api/usage', self.dan_headers())[0], 403)
        self.assertEqual(self.request('/api/telemetry?program=Z362II', self.dan_headers())[0], 403)
        self.assertEqual((usage_calls, telemetry_calls), ([], []))
        self.enable()
        code, resp_headers, data = self.request('/api/usage', self.dan_headers())
        self.assertEqual((code, data['ok']), (200, True))
        self.assertNotIn('Access-Control-Allow-Origin', resp_headers)
        self.assertEqual(self.request('/api/usage', self.dan_headers(), 'OPTIONS')[0], 403)
        code, _, data = self.request('/api/telemetry?program=Z362II', self.dan_headers())
        self.assertEqual((code, data['program']), (200, '[ap:Z362II]'))
        cc = 'cc-0ebf3fde-a626-4829-a2e7-e7bd1029fb19'
        self.assertEqual(self.request('/api/telemetry?sid=ses_eac38000affeSFv3D0cwcrXZ0Y&sid=' + cc, self.dan_headers())[0], 200)
        for bad in ('', '?program=Z362II&program=ABCDEF', '?program=Z362II&sid=' + cc, '?x=1'):
            with self.subTest(query=bad):
                self.assertEqual(self.request('/api/telemetry' + bad, self.dan_headers())[0], 400)
        self.assertEqual(len(telemetry_calls), 2, 'refused query never reaches telemetry owner')

    def test_history_routes_enforce_door_and_method(self):
        calls = []

        class Archive:
            def route(self, path, query):
                calls.append((path, query))
                return {'schemaVersion': 1, 'backend': 'history', 'status': 'empty', 'units': []}

        self.httpd.history_archive = Archive()
        routes = ('/api/history/programs', '/api/history/sessions?unit=program:Z362II',
                  '/api/history/glance?key=claude:cc-0ebf3fde-a626-4829-a2e7-e7bd1029fb19',
                  '/api/history/events?key=opencode:ses_fixture123')
        for route in routes:
            self.assertEqual(self.request(route, self.dan_headers())[0], 403)  # verifier OFF
        self.assertEqual(calls, [])
        self.enable()
        for route in routes:
            code, resp_headers, data = self.request(route, self.dan_headers())
            self.assertEqual((code, data['backend']), (200, 'history'), data)
            self.assertNotIn('Access-Control-Allow-Origin', resp_headers)
            self.assertEqual(self.request(route, self.dan_headers(), 'POST', {})[0], 405)
            self.assertEqual(self.request(route, self.dan_headers(), 'OPTIONS')[0], 403)
            self.assertEqual(self.request(route, self.dan_headers(token=make_jwt(key=OTHER_KEY)))[0], 403)
        self.assertEqual(len(calls), 4)

    def test_phone_preview_serves_the_exact_commit_asset_with_the_same_remote_policy(self):
        route = f'/src/companion/{self.COMPANION_COMMIT}/tool-preview-core.js'
        core = Path(__file__).resolve().parents[2] / 'transcription-pane/static/tool-preview-core.js'
        # Held untouched per [ap:HQV0B3] #2a: server.py:3458-3466 (_companion_asset_file) still resolves under
        # retired chrome-extension/codenomad-session-watcher/ (named Unit 9 production finding).
        watcher = Path(self.temp.name) / 'chrome-extension/codenomad-session-watcher'
        watcher.mkdir(parents=True)
        (watcher / 'tool-preview-core.js').write_bytes(core.read_bytes())
        self.assertEqual(self.request(route, self.dan_headers())[0], 403)  # verifier OFF
        self.assertEqual(self.request(route, self.loopback_headers())[2], core.read_bytes())
        self.enable()
        code, resp_headers, script = self.request(route, self.dan_headers())
        self.assertEqual(code, 200)
        self.assertEqual(script, core.read_bytes())
        self.assertEqual(resp_headers['Cache-Control'], 'public, max-age=31536000, immutable')
        self.assertNotIn('Access-Control-Allow-Origin', resp_headers)
        for bad_token in (make_jwt(key=OTHER_KEY), make_jwt(email='wrong@example.test'), 'bad-token'):
            self.assertEqual(self.request(route, self.dan_headers(token=bad_token))[0], 403)
        self.assertEqual(self.request(route, self.dan_headers(), 'POST')[0], 404)
        self.assertEqual(self.request(route, self.dan_headers(), 'OPTIONS')[0], 403)

    def test_load_remote_policy_parses_cloudflare_config_strictly(self):
        with patch.object(Path, 'home', return_value=Path(self.temp.name)):
            self.assertIsNone(server.load_remote_policy())  # absent default location
        for text in ('{}', '{"cloudflare": null}'):
            self.config.write_text(text, encoding='utf-8')
            self.assertIsNone(server.load_remote_policy(self.config))
        for invalid in ('not json', '[]', 'null', '{"cloudflare": {}}',
                        '{"cloudflare": {"team_domain": "t", "aud": "a"}}',
                        '{"cloudflare": {"team_domain": "", "aud": "a", "email": "e"}}'):
            with self.subTest(config=invalid):
                self.config.write_text(invalid, encoding='utf-8')
                with self.assertRaises(ValueError):
                    server.load_remote_policy(self.config)
        self.config.write_text(json.dumps({
            'cloudflare': {'team_domain': 'https://' + TEAM + '/', 'aud': AUD, 'email': EMAIL}
        }), encoding='utf-8')
        loaded = server.load_remote_policy(self.config)
        self.assertIsInstance(loaded, AccessVerifier)
        self.assertEqual((loaded.issuer, loaded.aud, loaded.email), ('https://' + TEAM, AUD, EMAIL))

    def test_main_attaches_access_verifier_once_without_changing_loopback_bind(self):
        verifier = self.enable()
        companion_source = {'schema': 1, 'repository': 'opencode-companion',
                            'commit': self.COMPANION_COMMIT, 'root': self.temp.name}
        nexus_source = {'schema': 1, 'repository': 'workflowy-nexus-mcp-tools',
                        'commit': self.NEXUS_COMMIT, 'root': self.temp.name}

        class Store:
            def select_published(self, repository, refresh=False):
                self.asked = (repository, refresh)
                return self

            def to_dict(self):
                return nexus_source

        store = Store()
        with patch.object(server, 'ThreadingHTTPServer') as server_factory, \
                patch.object(server.published_source, 'identity_from_file', return_value=companion_source), \
                patch.object(server.published_source, 'SourceStore', return_value=store):
            with patch.object(server, 'load_remote_policy', return_value=verifier) as load:
                with contextlib.redirect_stdout(io.StringIO()):
                    self.assertEqual(server.main([]), 0)
                load.assert_called_once_with()
            server_factory.assert_called_once_with(('127.0.0.1', 9911), server.Handler)
            self.assertIs(server_factory.return_value.access_verifier, verifier)
            self.assertIs(server_factory.return_value.companion_source, companion_source)
            self.assertIs(server_factory.return_value.nexus_source, nexus_source)
            self.assertIs(server_factory.return_value.source_store, store)
            server_factory.return_value.serve_forever.assert_called_once_with()
        self.assertEqual(store.asked, ('workflowy-nexus-mcp-tools', False))


if __name__ == '__main__':
    unittest.main()
