"""Desktop gates over real ephemeral HTTP, with an authenticated inert OpenCode upstream."""
import scratch_settings
import http.client
import json
from pathlib import Path
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import server
from test_tool_inspector import MESSAGE_PATH, SESSION_PATH, records, selection

ORIGIN = 'https://pane.example.ts.net'
AUTHORITY = 'pane.example.ts.net'
LOGIN = 'dan@example.test'
AUTH = 'Basic offline-desktop-fixture-only'


class DesktopRemoteTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.config = Path(self.temp.name) / 'pane-remote.json'
        self.received = []
        self.session, self.message = records()
        received, session, message = self.received, self.session, self.message

        class OfflineOpenCode(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def reply(self, data):
                body = json.dumps({'data': data}, ensure_ascii=False).encode('utf-8')
                self.send_response(200)
                self.send_header('Content-Type', 'application/json')
                self.send_header('Content-Length', str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_GET(self):
                received.append(('GET', self.path, None, self.headers.get('Authorization')))
                self.reply({'/api/session?limit=100': [session], '/api/session/active': {},
                            SESSION_PATH: session, MESSAGE_PATH: message}[self.path])

            def do_POST(self):
                raw = self.rfile.read(int(self.headers['Content-Length']))
                received.append(('POST', self.path, raw, self.headers.get('Authorization')))
                self.reply({'id': 'offline-prompt'})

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

        upstream = start(OfflineOpenCode)
        for name, value in (('OPENCODE_BASE', f'http://127.0.0.1:{upstream.server_port}'),
                            ('auth_header', lambda: AUTH), ('_tools', server.ToolMailbox())):
            mock = patch.object(server, name, value)
            mock.start()
            self.addCleanup(mock.stop)
        self.httpd = start(server.Handler)
        self.port = self.httpd.server_port

    def enable(self):
        self.config.write_text(json.dumps({'origin': ORIGIN, 'login': LOGIN}), encoding='utf-8')
        self.httpd.remote_origin_policy = server.load_remote_policy(self.config)
        self.assertIsNotNone(self.httpd.remote_origin_policy)

    def headers(self, *, host=AUTHORITY, origin=ORIGIN, login=LOGIN, site='same-origin'):
        return [(name, value) for name, value in (('Host', host), ('Origin', origin),
                ('Tailscale-User-Login', login), ('Sec-Fetch-Site', site)) if value is not None]

    def request(self, route, headers, method='GET', data=None, ctype='application/json'):
        raw = json.dumps(data, ensure_ascii=False).encode('utf-8') if data is not None else None
        connection = http.client.HTTPConnection('127.0.0.1', self.port, timeout=5)
        self.addCleanup(connection.close)
        connection.putrequest(method, route, skip_host=True)
        for name, value in headers:  # Duplicates stay separate fields on the wire.
            connection.putheader(name, value)
        if raw is not None:
            connection.putheader('Content-Type', ctype)
            connection.putheader('Content-Length', str(len(raw)))
        connection.endheaders(raw)
        response = connection.getresponse()
        result = response.status, dict(response.getheaders()), response.read()
        connection.close()
        return result

    def operations(self):
        mail = server._tools.snapshot()
        return [('/oc/api/session?limit=100', 'GET', None),
                ('/oc/api/session/active', 'GET', None),
                ('/oc' + SESSION_PATH + '/prompt', 'POST', {'text': '  proxy 雪\n\nwhole tail  '}),
                ('/api/send', 'POST', {'sessionId': 'ses_fixture', 'targetMode': 'manual', 'text': 'send 雪\n\nwhole tail'}),
                ('/api/tool-selection', 'GET', None),
                (f'/api/tool-record?epoch={mail["epoch"]}&revision={mail["revision"]}', 'GET', None),
                ('/api/tool-selection/clear', 'POST', {'epoch': mail['epoch'], 'revision': mail['revision']})]

    def exercise_allowed(self, headers):
        # The non-Claude mailbox gate must work both with a held call and once empty.
        server._tools = server.ToolMailbox()
        server._tools.accept(selection())
        for route, method, data in self.operations():
            with self.subTest(route=route):
                code, response_headers, raw = self.request(route, headers, method, data)
                self.assertEqual(code, 200, raw)
                self.assertNotIn('Access-Control-Allow-Origin', response_headers)
                self.assertNotIn(AUTH.encode(), raw, 'service authentication reached the browser')
                body = json.loads(raw)
                if route == '/oc/api/session?limit=100':
                    self.assertEqual(body, {'data': [self.session]})
                elif route == '/oc/api/session/active':
                    self.assertEqual(body, {'data': {}})
                elif route.startswith('/oc/') and method == 'POST':
                    self.assertEqual(json.loads(self.received[-1][2]), data)
                    self.assertEqual(self.received[-1][2], json.dumps(data, ensure_ascii=False).encode('utf-8'))
                elif route == '/api/send':
                    self.assertEqual(body['data'], {'id': 'offline-prompt'})
                    self.assertEqual(json.loads(self.received[-1][2]), {'text': data['text']})
                elif route.startswith('/api/tool-record?'):
                    self.assertEqual(body['part'], self.message['content'][1])
                elif route == '/api/tool-selection/clear':
                    self.assertIsNone(body['selection'])
        code, _, raw = self.request('/api/tool-selection', headers)
        self.assertEqual(code, 200)
        self.assertIsNone(json.loads(raw)['selection'])
        self.assertTrue(self.received)
        self.assertTrue(all(row[3] == AUTH for row in self.received))

    def assert_refused(self, headers):
        before_requests = list(self.received)
        before_mail = server._tools.snapshot()
        for route, method, data in self.operations():
            with self.subTest(route=route):
                code, response_headers, raw = self.request(route, headers, method, data)
                self.assertEqual(code, 403, raw)
                self.assertNotIn('Access-Control-Allow-Origin', response_headers)
        self.assertEqual(self.received, before_requests, 'refusal reached OpenCode')
        self.assertEqual(server._tools.snapshot(), before_mail, 'refusal changed the inspector')

    def test_configured_serve_origin_passes_every_desktop_gate_without_browser_auth(self):
        self.enable()
        for origin in (None, ORIGIN):
            for site in (None, 'same-origin', 'none'):
                with self.subTest(origin=origin, site=site):
                    self.exercise_allowed(self.headers(origin=origin, site=site))
        for route, _, _ in self.operations():
            code, headers, _ = self.request(route, self.headers(), 'OPTIONS')
            self.assertEqual(code, 403)
            self.assertNotIn('Access-Control-Allow-Origin', headers)

    def test_wrong_missing_duplicate_and_cross_site_headers_stop_before_upstream(self):
        self.enable()
        server._tools.accept(selection())
        cases = [self.headers(login='wrong@example.test'), self.headers(login=None),
                 self.headers() + [('Tailscale-User-Login', LOGIN)],
                 self.headers(host='wrong.example.ts.net'), self.headers(host=None),
                 self.headers() + [('Host', AUTHORITY)],
                 [('Host', f'localhost:{self.port}')] + self.headers(),
                 self.headers(origin='https://foreign.invalid'),
                 self.headers() + [('Origin', ORIGIN)],
                 self.headers(site='cross-site'), self.headers(site='same-site'),
                 self.headers(origin=None, site='cross-site')]
        for fields in cases:
            with self.subTest(headers=fields):
                self.assert_refused(fields)

    def test_absent_and_off_policy_refuse_tailnet_but_loopback_still_works(self):
        self.assertFalse(hasattr(self.httpd, 'remote_origin_policy'))
        self.assert_refused(self.headers())
        self.assertIsNone(server.load_remote_policy(self.config))  # Absent file.
        self.config.write_text('{}', encoding='utf-8')
        self.httpd.remote_origin_policy = server.load_remote_policy(self.config)
        self.assertIsNone(self.httpd.remote_origin_policy)
        self.assert_refused(self.headers())
        self.exercise_allowed(self.headers(host=f'127.0.0.1:{self.port}', origin=None, login=None, site=None))

    def test_loopback_spellings_keep_same_payloads_and_need_no_tailnet_identity(self):
        self.enable()
        for hostname in ('127.0.0.1', 'localhost'):
            host = f'{hostname}:{self.port}'
            for origin in (None, 'http://' + host):
                for site in (None, 'same-origin', 'none'):
                    with self.subTest(host=host, origin=origin, site=site):
                        fields = self.headers(host=host, origin=origin, login='foreign', site=site)
                        self.exercise_allowed(fields + [('Tailscale-User-Login', 'also foreign')])

    def test_remote_policy_does_not_authorize_codenomad_watcher_posts(self):
        self.enable()
        before = server._tools.snapshot()
        for route in ('/api/tool-selection', '/api/active-session',
                      '/api/focus-request/claim', '/api/focus-request/report'):
            code, headers, _ = self.request(route, self.headers(), 'POST', {})
            self.assertEqual(code, 403)
            self.assertNotIn('Access-Control-Allow-Origin', headers)
        self.assertEqual(server._tools.snapshot(), before)
        for origin in server.CODENOMAD_ORIGINS:
            server._tools = server.ToolMailbox()
            fields = [('Host', f'127.0.0.1:{self.port}'), ('Origin', origin)]
            code, headers, _ = self.request('/api/tool-selection', fields, 'POST', selection(origin=origin), 'text/plain')
            self.assertEqual(code, 200)
            self.assertEqual(headers.get('Access-Control-Allow-Origin'), origin)


if __name__ == '__main__':
    unittest.main()
