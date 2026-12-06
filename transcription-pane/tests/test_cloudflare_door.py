"""The Cloudflare Access door over real ephemeral HTTP: locally signed Access JWTs and a fake certs endpoint."""
import scratch_settings
import contextlib
import http.client
import io
import json
from pathlib import Path
import sys
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest.mock import patch

import jwt
from cryptography.hazmat.primitives.asymmetric import rsa
from jwt.algorithms import RSAAlgorithm

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import server
import cloudflare_access

TS_ORIGIN, TS_AUTHORITY, LOGIN = 'https://pane.example.ts.net', 'pane.example.ts.net', 'dan@example.test'
CF_ORIGIN, CF_AUTHORITY = 'https://mgr.example.test', 'mgr.example.test'
TEAM = 'fixture-team.cloudflareaccess.com'
AUD = 'fixture-aud-0123456789abcdef'
EMAIL = 'dan@example.test'  # Fixture only, never Dan's configuration.
KEYS = [rsa.generate_private_key(public_exponent=65537, key_size=2048) for _ in range(3)]


def jwk(key, kid):
    return {**json.loads(RSAAlgorithm.to_jwk(key.public_key())), 'kid': kid, 'alg': 'RS256', 'use': 'sig'}


def token(key=KEYS[0], kid='kid-1', **claims):
    now = int(time.time())
    payload = {'aud': [AUD], 'iss': 'https://' + TEAM, 'email': EMAIL, 'iat': now, 'nbf': now,
               'exp': now + 600, 'type': 'app', 'sub': 'fixture-user', **claims}
    return jwt.encode({k: v for k, v in payload.items() if v is not None}, key, algorithm='RS256',
                      headers={'kid': kid})


class CloudflareDoorTests(unittest.TestCase):
    COMPANION_COMMIT = 'a' * 40
    NEXUS_COMMIT = 'b' * 40
    STATIC_ASSET = f'/src/companion/{COMPANION_COMMIT}/m.css'

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.config = Path(self.temp.name) / 'pane-remote.json'
        self.certs = {'keys': [jwk(KEYS[0], 'kid-1')]}
        self.certs_status = 200
        self.fetches = []
        test = self

        class FakeCerts(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_GET(self):
                test.fetches.append(self.path)
                body = json.dumps(test.certs).encode()
                self.send_response(test.certs_status)
                self.send_header('Content-Type', 'application/json')
                self.send_header('Content-Length', str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        def start(handler):
            httpd = ThreadingHTTPServer(('127.0.0.1', 0), handler)
            thread = threading.Thread(target=httpd.serve_forever, daemon=True)
            thread.start()

            def cleanup():
                httpd.shutdown()
                httpd.server_close()
                thread.join(timeout=2)

            self.addCleanup(cleanup)
            return httpd

        self.certs_port = start(FakeCerts).server_port
        mock = patch.object(server, '_tools', server.ToolMailbox())
        mock.start()
        self.addCleanup(mock.stop)
        self.httpd = start(server.Handler)
        self.httpd.companion_source = {
            'schema': 1, 'repository': 'opencode-companion',
            'commit': self.COMPANION_COMMIT, 'root': str(Path(__file__).resolve().parents[2]),
        }
        self.httpd.nexus_source = {
            'schema': 1, 'repository': 'workflowy-nexus-mcp-tools',
            'commit': self.NEXUS_COMMIT, 'root': self.temp.name,
        }
        self.port = self.httpd.server_port

    def enable(self, config=None, *, diagnostics=0):
        config = config if config is not None else {'origin': TS_ORIGIN, 'login': LOGIN, 'cloudflare': {
            'origin': CF_ORIGIN, 'team_domain': TEAM, 'aud': AUD, 'email': EMAIL}}
        self.config.write_text(json.dumps(config), encoding='utf-8')
        diagnostic = io.StringIO()
        with contextlib.redirect_stderr(diagnostic):
            policy = server.load_remote_policy(self.config)
        self.assertEqual(len(diagnostic.getvalue().splitlines()), diagnostics, diagnostic.getvalue())
        door = getattr(policy, 'cloudflare', None)
        if door is not None:  # the real fetch, pointed at the fake endpoint; iss stays the team domain
            door.verifier.certs_url = f'http://127.0.0.1:{self.certs_port}/cdn-cgi/access/certs'
        self.httpd.remote_origin_policy = policy
        return policy, diagnostic.getvalue()

    def cf(self, assertion=None, *, host=CF_AUTHORITY, origin=CF_ORIGIN, site='same-origin', extra=()):
        assertion = token() if assertion is None else assertion
        return [(n, v) for n, v in (('Host', host), ('Origin', origin), ('Sec-Fetch-Site', site),
                                    ('Cf-Access-Jwt-Assertion', assertion or None),
                                    ('Cf-Ray', 'fixture-ray'), ('Cf-Connecting-Ip', '203.0.113.9')) if v is not None] + list(extra)

    def ts(self, *, extra=()):
        return [('Host', TS_AUTHORITY), ('Origin', TS_ORIGIN), ('Tailscale-User-Login', LOGIN),
                ('Sec-Fetch-Site', 'same-origin')] + list(extra)

    def request(self, route, headers, method='GET'):
        connection = http.client.HTTPConnection('127.0.0.1', self.port, timeout=15)
        connection.putrequest(method, route, skip_host=True)
        for name, value in headers:  # Duplicates stay separate fields on the wire.
            connection.putheader(name, value)
        connection.endheaders()
        response = connection.getresponse()
        payload = response.read()
        connection.close()
        ctype = response.getheader('Content-Type', '')
        return response.status, json.loads(payload) if 'application/json' in ctype else payload

    ROUTES = ('/m', STATIC_ASSET, '/api/tool-selection')  # a guarded page, a generic static file, a guarded API

    def assert_admitted(self, headers, routes=ROUTES):
        for route in routes:
            with self.subTest(route=route):
                code, body = self.request(route, headers)
                self.assertEqual(code, 200, body)

    def assert_refused(self, headers, routes=ROUTES, method='GET'):
        for route in routes:
            with self.subTest(route=route):
                code, body = self.request(route, headers, method)
                self.assertEqual(code, 403, body)
                self.assertEqual(body['status'], 'origin')

    def test_valid_access_token_admits_every_path_and_keys_are_fetched_once(self):
        self.enable()
        self.assert_admitted(self.cf())
        self.assert_admitted(self.cf(origin=None, site=None))
        self.assert_admitted(self.cf(origin=None, site='none'))
        self.assert_admitted(self.cf(token(email=EMAIL.upper())))  # Access email case is not an identity
        self.assertEqual(self.fetches, ['/cdn-cgi/access/certs'])  # cached: no fetch per request

    def test_tailscale_door_unchanged_beside_cloudflare_and_cloudflare_headers_grant_it_nothing(self):
        self.enable()
        self.assert_admitted(self.ts(), ('/m', '/api/tool-selection'))
        self.assertEqual(self.request(self.STATIC_ASSET, self.ts())[0], 200)
        self.assert_refused(self.ts(extra=[('Cf-Access-Jwt-Assertion', token())]))
        self.assert_refused(self.ts(extra=[('Cf-Ray', 'fixture-ray')]))
        self.assert_refused([(n, v) for n, v in self.ts() if n != 'Tailscale-User-Login'] +
                            [('Cf-Access-Jwt-Assertion', token())], ('/m', '/api/tool-selection'))
        # Loopback is unchanged, but a Cloudflare-forwarded request never inherits it (a Host-rewriting tunnel).
        loopback = [('Host', f'127.0.0.1:{self.port}')]
        self.assert_admitted(loopback)
        self.assert_refused(loopback + [('Cf-Access-Jwt-Assertion', token())])
        self.assert_refused(loopback + [('Cf-Connecting-Ip', '203.0.113.9')])

    def test_tokens_that_do_not_prove_the_configured_identity_are_refused(self):
        self.enable()
        now = int(time.time())
        cases = {
            'wrong aud': token(aud=['another-application']),
            'no aud': token(aud=None),
            'wrong email': token(email='someone-else@example.test'),
            'no email': token(email=None),
            'expired': token(exp=now - 3600),
            'not yet valid': token(nbf=now + 3600),
            'wrong issuer': token(iss='https://another-team.cloudflareaccess.com'),
            'bad signature': token(KEYS[1], 'kid-1'),
            'unknown key': token(KEYS[1], 'kid-unknown'),
            'HS256': jwt.encode({'aud': [AUD], 'iss': 'https://' + TEAM, 'email': EMAIL, 'exp': now + 600},
                                'secret', algorithm='HS256', headers={'kid': 'kid-1'}),
            'unsigned': jwt.encode({'aud': [AUD], 'iss': 'https://' + TEAM, 'email': EMAIL, 'exp': now + 600},
                                   None, algorithm='none', headers={'kid': 'kid-1'}),
            'garbage': 'not.a.jwt',
        }
        for name, assertion in cases.items():
            with self.subTest(case=name):
                self.assert_refused(self.cf(assertion))

    def test_missing_duplicate_or_misplaced_credentials_and_foreign_headers_are_refused(self):
        self.enable()
        cases = {
            'missing token': self.cf(''),
            'email header alone': self.cf('', extra=[('Cf-Access-Authenticated-User-Email', EMAIL)]),
            'duplicate token': self.cf(extra=[('Cf-Access-Jwt-Assertion', token())]),
            'token on a foreign host': self.cf(host='foreign.example.test'),
            'token on the Tailscale host': self.cf(host=TS_AUTHORITY, origin=TS_ORIGIN),
            'Tailscale login on the Cloudflare host': self.cf('', extra=[('Tailscale-User-Login', LOGIN)]),
            'Tailscale login beside a valid token': self.cf(extra=[('Tailscale-User-Login', LOGIN)]),
            'duplicate Host': self.cf(extra=[('Host', CF_AUTHORITY)]),
            'foreign Origin': self.cf(origin='https://foreign.example.test'),
            'Tailscale Origin': self.cf(origin=TS_ORIGIN),
            'cross-site fetch': self.cf(site='cross-site'),
            'same-site fetch': self.cf(site='same-site'),
        }
        for name, headers in cases.items():
            with self.subTest(case=name):
                self.assert_refused(headers)
        self.assert_refused(self.cf(), ('/m', '/api/tool-selection'), method='OPTIONS')

    def test_login_redirect_lands_on_a_page_as_a_cross_site_navigation_only(self):
        self.enable()
        navigation = [('Sec-Fetch-Mode', 'navigate'), ('Sec-Fetch-Dest', 'document')]
        for site in ('cross-site', 'same-site'):
            with self.subTest(site=site):
                self.assert_admitted(self.cf(origin=None, site=site, extra=navigation), ('/m', '/m.html', '/'))
                self.assert_refused(self.cf(origin=None, site=site, extra=navigation), (self.STATIC_ASSET, '/api/tool-selection'))
                self.assert_refused(self.cf('', origin=None, site=site, extra=navigation), ('/m',))
                self.assert_refused(self.cf(origin=None, site=site, extra=[('Sec-Fetch-Mode', 'navigate'),
                                                                          ('Sec-Fetch-Dest', 'iframe')]), ('/m',))
                tailscale = [(n, v) for n, v in self.ts() if n not in ('Origin', 'Sec-Fetch-Site')]
                self.assert_refused(tailscale + [('Sec-Fetch-Site', site)] + navigation, ('/m',))

    def test_rotated_key_is_refetched_once_and_unknown_kids_never_fetch_per_request(self):
        self.enable()
        self.assert_admitted(self.cf(), ('/m',))
        self.certs = {'keys': [jwk(KEYS[0], 'kid-1'), jwk(KEYS[2], 'kid-2')]}
        with patch.object(cloudflare_access, 'REFETCH_GAP_SECONDS', 0):
            self.assert_admitted(self.cf(token(KEYS[2], 'kid-2')), ('/m',))
        self.assertEqual(len(self.fetches), 2)
        for _ in range(3):  # a stream of unknown key ids within the gap costs no fetch
            self.assert_refused(self.cf(token(KEYS[1], 'kid-bogus')), ('/m',))
        self.assertEqual(len(self.fetches), 2)

    def test_unreachable_keys_refuse_with_one_diagnostic_and_tailscale_still_works(self):
        policy, _ = self.enable()
        policy.cloudflare.verifier.certs_url = 'http://127.0.0.1:9/cdn-cgi/access/certs'
        diagnostic = io.StringIO()
        with contextlib.redirect_stderr(diagnostic):
            with patch.object(cloudflare_access, 'REFETCH_GAP_SECONDS', 0):
                self.assert_refused(self.cf(), ('/m', '/api/tool-selection'))
        self.assertEqual(len(diagnostic.getvalue().splitlines()), 1, diagnostic.getvalue())
        self.assertIn('pane Cloudflare Access keys unavailable', diagnostic.getvalue())
        self.assert_admitted(self.ts(), ('/m',))

    def test_configuration_shapes_each_door_independent(self):
        door = {'origin': CF_ORIGIN, 'team_domain': TEAM, 'aud': AUD, 'email': EMAIL}
        policy, _ = self.enable({'cloudflare': door})  # Cloudflare only
        self.assertEqual(policy[:3], (None, None, None))
        self.assertEqual((policy.cloudflare.origin, policy.cloudflare.authority), (CF_ORIGIN, CF_AUTHORITY))
        self.assertEqual(policy.cloudflare.verifier.issuer, 'https://' + TEAM)
        self.assert_admitted(self.cf(), ('/m',))
        self.assert_refused(self.ts(), ('/m',))
        policy, _ = self.enable({'cloudflare': {**door, 'origin': 'HTTPS://MGR.Example.TEST:443/',
                                                'team_domain': 'https://' + TEAM.upper() + '/'}})
        self.assertEqual((policy.cloudflare.origin, policy.cloudflare.verifier.issuer), (CF_ORIGIN, 'https://' + TEAM))
        self.assertEqual(self.enable({'origin': TS_ORIGIN, 'login': LOGIN})[0],
                         server.RemoteOriginPolicy(TS_ORIGIN, TS_AUTHORITY, LOGIN))  # Tailscale only, as before
        self.assert_refused(self.cf(), ('/m',))  # no Cloudflare door: nothing it forwards is served
        for broken in ({**door, 'aud': ''}, {**door, 'email': 3}, {k: v for k, v in door.items() if k != 'team_domain'},
                       {**door, 'origin': 'http://mgr.example.test'}, {**door, 'origin': TS_ORIGIN},
                       {**door, 'team_domain': 'not a host'}, 'not an object'):
            with self.subTest(broken=broken):
                policy, diagnostic = self.enable({'origin': TS_ORIGIN, 'login': LOGIN, 'cloudflare': broken},
                                                 diagnostics=1)
                self.assertIn('pane Cloudflare door OFF:', diagnostic)
                self.assertEqual(policy, server.RemoteOriginPolicy(TS_ORIGIN, TS_AUTHORITY, LOGIN))
                self.assert_admitted(self.ts(), ('/m',))
        policy, diagnostic = self.enable({'origin': TS_ORIGIN, 'cloudflare': door}, diagnostics=1)
        self.assertIn('pane Tailscale door OFF:', diagnostic)
        self.assertEqual(policy[:3], (None, None, None))
        self.assert_admitted(self.cf(), ('/m',))
        self.assertIsNone(self.enable({'cloudflare': {**door, 'aud': ''}}, diagnostics=1)[0])

    def test_main_warms_the_keys_off_the_request_path(self):
        policy, _ = self.enable()

        class FakeNexusSnapshot:
            def to_dict(inner_self):
                return dict(self.httpd.nexus_source)

        class FakeSourceStore:
            def select_published(inner_self, repo, *, refresh=False):
                assert repo == 'workflowy-nexus-mcp-tools' and refresh is False
                return FakeNexusSnapshot()

        with patch.object(server, 'ThreadingHTTPServer') as server_factory, \
                patch.object(server, 'load_remote_policy', return_value=policy), \
                patch.object(server.published_source, 'identity_from_file', return_value=dict(self.httpd.companion_source)), \
                patch.object(server.published_source, 'SourceStore', return_value=FakeSourceStore()), \
                patch.object(server, 'HistorySweep'), patch.object(server, 'SealQueue'), \
                patch.object(server, 'SealScan'), patch.object(server, '_seal_queue', None), \
                patch.object(server, '_seal_scan', None), patch.object(policy.cloudflare.verifier, 'warm') as warm:
            with contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(server.main([]), 0)
        server_factory.assert_called_once_with(('127.0.0.1', 9911), server.Handler)
        for _ in range(50):
            if warm.called:
                break
            time.sleep(0.02)
        warm.assert_called_once_with()


if __name__ == '__main__':
    unittest.main()
