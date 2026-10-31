"""The visual-only 📌 showcase route and its store: own file, never the ★ pins.

Every test points the settings loader at a scratch config and injects its own
Showcase/SessionPins under a scratch parent, so the real star store and the real
showcase file are never read or written. No live host, Workflowy, cards or pane
process is involved.
"""
import scratch_settings
from dataclasses import replace
import http.client
import json
import os
from pathlib import Path
import shutil
import stat
import sys
import tempfile
import threading
import unittest
from http.server import ThreadingHTTPServer

_SCRATCH = tempfile.mkdtemp(prefix='showcase-routes-')
_PREVIOUS_CONFIG = os.environ.get('OC_SESSION_HISTORY_CONFIG')
# server builds its ONE UniverseEvidence and its showcase singleton at import: hand it a
# scratch settings file naming scratch output homes, then put the environment back so no
# other module inherits this test's file.
_CONFIG = Path(_SCRATCH) / 'history.json'
_CONFIG.write_text(json.dumps({'library_dir': str(Path(_SCRATCH) / 'library'),
                               'lock_dir': str(Path(_SCRATCH) / 'locks'),
                               'archive_path': str(Path(_SCRATCH) / 'archive.sqlite3'),
                               'export_dir': str(Path(_SCRATCH) / 'exports')}), encoding='utf-8')
os.environ['OC_SESSION_HISTORY_CONFIG'] = str(_CONFIG)
try:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
    import server  # noqa: E402
    from oc_pins import SessionPins  # noqa: E402
    from showcase import Showcase  # noqa: E402
    from oc_history_settings import MARK_FILES, load  # noqa: E402
finally:
    if _PREVIOUS_CONFIG is None:
        os.environ.pop('OC_SESSION_HISTORY_CONFIG', None)
    else:
        os.environ['OC_SESSION_HISTORY_CONFIG'] = _PREVIOUS_CONFIG


def tearDownModule():
    shutil.rmtree(_SCRATCH, ignore_errors=True)


ORIGIN = 'https://pane.example.ts.net'
SHOWCASE_FILE = MARK_FILES['showcase']
AUTHORITY = 'pane.example.ts.net'
LOGIN = 'dan@example.test'  # Fixture only, never Dan's configuration.


class Routes(unittest.TestCase):
    SESSION = 'session:claude:cc-11111111-2222-4333-8444-555555555555'
    SUBAGENT = 'session:claude:cc-11111111-2222-4333-8444-555555555555/agent-a1bc_2-x'
    OPENCODE = 'session:opencode:ses_abcdef123456'
    PROGRAM = 'program:SHOW01'

    def setUp(self):
        self.home = tempfile.mkdtemp(prefix='showcase-store-')
        self.addCleanup(shutil.rmtree, self.home, True)   # LIFO: servers close first
        self.settings = replace(load(), library_dir=str(Path(self.home) / 'library'), lock_dir=str(Path(self.home) / 'locks'))
        self.star_path = Path(self.settings.mark_path('stars'))
        self.showcase_path = Path(self.settings.mark_path('showcase'))
        self.pins = SessionPins(self.star_path, self.settings.mark_lock('stars'))
        self.store = Showcase(self.showcase_path, self.settings.mark_lock('showcase'))
        self.httpd = self.server(session_pins=self.pins, showcase=self.store)

    def server(self, **attrs):
        httpd = ThreadingHTTPServer(('127.0.0.1', 0), server.Handler)
        for name, value in attrs.items():
            setattr(httpd, name, value)
        thread = threading.Thread(target=httpd.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(self.close, httpd, thread)
        return httpd

    @staticmethod
    def close(httpd, thread):
        httpd.shutdown()
        httpd.server_close()
        thread.join()

    def request(self, route='/api/showcase', method='GET', data=None, headers=None, raw=None, httpd=None):
        target = httpd or self.httpd
        body = raw if raw is not None else json.dumps(data).encode() if data is not None else None
        fields = {'Content-Type': 'application/json'} if body is not None else {}
        fields.update(headers or {})
        connection = http.client.HTTPConnection('127.0.0.1', target.server_address[1], timeout=15)
        connection.request(method, route, body=body, headers=fields)
        response = connection.getresponse()
        payload = response.read()
        self.assertIsNone(response.getheader('Access-Control-Allow-Origin'))
        connection.close()
        return response.status, json.loads(payload) if payload else None

    def post(self, payload, headers=None, route='/api/showcase', httpd=None):
        raw = payload if isinstance(payload, bytes) else None
        return self.request(route, 'POST', headers=headers, raw=raw,
                            data=None if raw is not None else payload, httpd=httpd)

    def phone_headers(self, *, origin=ORIGIN, host=AUTHORITY, login=LOGIN, site=None):
        return ([('Host', host)] if host is not None else []) + (
            [('Origin', origin)] if origin is not None else []) + (
            [('Tailscale-User-Login', login)] if login is not None else []) + (
            [('Sec-Fetch-Site', site)] if site is not None else [])

    def phone_request(self, fields, method='GET', data=None):
        # No header dict: duplicate Host/Origin/login fields must arrive as separate fields.
        raw = json.dumps(data).encode() if data is not None else None
        connection = http.client.HTTPConnection('127.0.0.1', self.httpd.server_address[1], timeout=15)
        connection.putrequest(method, '/api/showcase', skip_host=True)
        for name, value in fields:
            connection.putheader(name, value)
        if raw is not None:
            connection.putheader('Content-Type', 'application/json')
            connection.putheader('Content-Length', str(len(raw)))
        connection.endheaders(raw)
        response = connection.getresponse()
        payload = response.read()
        connection.close()
        return response.status, json.loads(payload) if payload else None


class ShowcaseStore(Routes):
    def test_the_default_path_and_lock_come_from_settings(self):
        settings, store = load(), Showcase()
        self.assertEqual(store.path, Path(settings.mark_path('showcase')))
        self.assertEqual(store.lock_path, Path(settings.mark_lock('showcase')))
        self.assertEqual(store.path.name, 'sidebar-showcase.json')
        self.assertNotEqual(store.path, Path(settings.mark_path('stars')))

    def test_a_missing_store_answers_an_empty_showcase_and_creates_nothing(self):
        self.assertEqual(self.request(), (200, {'schemaVersion': 1, 'showcase': {}}))
        self.assertFalse(self.showcase_path.exists())    # a read never creates the store
        self.assertFalse(self.star_path.exists())

    def test_the_store_is_its_own_file_beside_the_star_store(self):
        self.assertEqual(self.showcase_path, Path(self.settings.mark_path('showcase')))
        self.assertEqual(self.store.path, self.showcase_path)
        self.assertNotEqual(self.store.path, self.star_path)
        self.assertEqual(self.post({'schemaVersion': 1, 'key': self.PROGRAM, 'pinned': True})[0], 200)
        self.assertFalse(self.star_path.exists())        # a showcase write never creates the ★ store
        self.assertTrue(self.showcase_path.is_file())  # no E: mode assertion
        self.assertFalse(list(Path(self.settings.library_dir).rglob('*.lock')))
        payload = json.loads(self.showcase_path.read_text(encoding='utf-8'))
        self.assertEqual(set(payload), {'schemaVersion', 'showcase'})
        self.assertEqual(payload['schemaVersion'], 1)
        self.assertEqual(list(payload['showcase']), [self.PROGRAM])
        self.assertIs(type(payload['showcase'][self.PROGRAM]['pinned_at']), float)

    def test_set_clear_roundtrip_for_every_canonical_key(self):
        keys = (self.SESSION, self.SUBAGENT, self.OPENCODE, self.PROGRAM)
        for key in keys:
            code, reply = self.post({'schemaVersion': 1, 'key': key, 'pinned': True})
            self.assertEqual(code, 200, key)
            self.assertEqual(set(reply), {'schemaVersion', 'showcase'})
            self.assertEqual(reply['schemaVersion'], 1)
            self.assertIn(key, reply['showcase'])
            self.assertIs(type(reply['showcase'][key]['pinned_at']), float)
            self.assertEqual(reply['showcase'][key], self.store.get(key))
        status, reply = self.request()
        self.assertEqual((status, sorted(reply['showcase'])), (200, sorted(keys)))
        first = self.store.get(self.PROGRAM)['pinned_at']
        code, reply = self.post({'schemaVersion': 1, 'key': self.PROGRAM, 'pinned': True})
        self.assertEqual((code, reply['showcase'][self.PROGRAM]), (200, {'pinned_at': first}))  # idempotent
        for key in keys:
            code, reply = self.post({'schemaVersion': 1, 'key': key, 'pinned': False})
            self.assertEqual(code, 200, key)
            self.assertNotIn(key, reply['showcase'])
        self.assertEqual(self.store.all(), {})

    def test_program_unpin_still_deletes_outright_without_retained_metadata(self):
        self.store.clock = lambda: 1
        self.store.set(self.PROGRAM)
        self.store.set(self.PROGRAM, False)
        self.assertEqual(json.loads(self.showcase_path.read_text()), {'schemaVersion': 1, 'showcase': {}})
        fresh = Showcase(self.showcase_path, clock=lambda: 99)
        fresh.set(self.PROGRAM)
        self.assertEqual(fresh.get(self.PROGRAM), {'pinned_at': 99})
        self.assertEqual(json.loads(self.showcase_path.read_text()),
                         {'schemaVersion': 1, 'showcase': {self.PROGRAM: {'pinned_at': 99}}})
        self.assertFalse(self.star_path.exists())

    def test_no_cap_and_no_confirmation(self):
        keys = ['program:S%05d' % index for index in range(25)]
        for key in keys:
            self.assertEqual(self.post({'schemaVersion': 1, 'key': key, 'pinned': True})[0], 200, key)
        self.assertEqual(sorted(self.request()[1]['showcase']), sorted(keys))

    def test_showcase_pins_never_reach_the_star_store(self):
        self.pins.set('program:STAR01')
        star_bytes = self.star_path.read_bytes()
        star_entry = self.pins.get('program:STAR01')
        self.assertEqual(self.post({'schemaVersion': 1, 'key': self.PROGRAM, 'pinned': True})[0], 200)
        self.assertEqual(self.pins.all(), {'program:STAR01': star_entry})
        self.assertEqual(self.star_path.read_bytes(), star_bytes)   # byte-identical ★ store
        self.assertEqual(list(self.store.all()), [self.PROGRAM])
        self.assertNotIn('STAR01', self.showcase_path.read_text(encoding='utf-8'))
        code, reply = self.request('/api/pins')
        self.assertEqual((code, list(reply['pins'])), (200, ['program:STAR01']))
        self.assertNotIn('program:STAR01', self.store.all())        # a ★ pin is never a showcase pin

    def test_a_star_shaped_file_is_not_read_as_showcase_pins(self):
        self.showcase_path.parent.mkdir(parents=True, exist_ok=True)
        self.showcase_path.write_text(json.dumps({'schemaVersion': 1,
            'pins': {'program:STAR01': {'pinned_at': 1.0}}}), encoding='utf-8')
        self.assertEqual(self.request(), (200, {'schemaVersion': 1, 'showcase': {}}))

    def test_an_unknown_schema_version_and_extra_fields_stay_readable(self):
        self.showcase_path.parent.mkdir(parents=True, exist_ok=True)
        self.showcase_path.write_text(json.dumps({'schemaVersion': 9,
            'showcase': {self.PROGRAM: {'pinned_at': 12.5, 'extra': 1}}}), encoding='utf-8')
        self.assertEqual(self.request()[1]['showcase'], {self.PROGRAM: {'pinned_at': 12.5}})

    def test_a_broken_or_missing_payload_is_empty(self):
        for body in ('not json', '[]', '{"showcase": []}', '{"showcase": {"program:SHOW01": {}}}'):
            self.showcase_path.parent.mkdir(parents=True, exist_ok=True)
            self.showcase_path.write_text(body, encoding='utf-8')
            self.assertEqual(self.request(), (200, {'schemaVersion': 1, 'showcase': {}}), body)

    def test_a_pin_survives_a_new_store_and_a_new_server(self):
        code, reply = self.post({'schemaVersion': 1, 'key': self.PROGRAM, 'pinned': True})
        self.assertEqual(code, 200)
        pinned_at = reply['showcase'][self.PROGRAM]['pinned_at']
        again = Showcase(self.showcase_path)
        self.assertEqual(again.all(), {self.PROGRAM: {'pinned_at': pinned_at}})
        restarted = self.server(showcase=Showcase(self.showcase_path))
        status, reply = self.request(httpd=restarted)
        self.assertEqual((status, reply['showcase']), (200, {self.PROGRAM: {'pinned_at': pinned_at}}))

    def test_the_route_falls_back_to_the_one_server_store_when_none_is_injected(self):
        del self.httpd.showcase
        scratch = Showcase(Path(self.home) / 'fallback' / SHOWCASE_FILE)
        original = server._showcase
        server._showcase = scratch
        try:
            status, reply = self.post({'schemaVersion': 1, 'key': self.PROGRAM, 'pinned': True})
            self.assertEqual((status, list(reply['showcase'])), (200, [self.PROGRAM]))
            self.assertEqual(list(scratch.all()), [self.PROGRAM])
        finally:
            server._showcase = original


class ShowcaseContract(Routes):
    def test_a_malformed_key_is_a_400_and_writes_nothing(self):
        for key in ('', 'SHOW01', 'program:SHOW0', 'program:show01', 'session:claude:cc-NOT-A-UUID',
                    'session:opencode:ses_', 'session:claude:cc-11111111-2222-4333-8444-555555555555/agent-'):
            status, reply = self.post({'schemaVersion': 1, 'key': key, 'pinned': True})
            self.assertEqual((status, reply['status']), (400, 'schema'), key)
        self.assertEqual(self.store.all(), {})
        self.assertFalse(self.store.path.exists())

    def test_a_malformed_write_schema_is_a_400(self):
        payloads = ({'schemaVersion': 2, 'key': self.PROGRAM, 'pinned': True},
                    {'schemaVersion': True, 'key': self.PROGRAM, 'pinned': True},   # bool is not the int 1
                    {'schemaVersion': 1, 'key': self.PROGRAM},                      # no pinned
                    {'schemaVersion': 1, 'key': self.PROGRAM, 'pinned': 'true'},
                    {'schemaVersion': 1, 'key': self.PROGRAM, 'pinned': 1},
                    {'schemaVersion': 1, 'key': self.PROGRAM, 'pinned': True, 'extra': 1},
                    {'schemaVersion': 1, 'key': self.PROGRAM, 'pinned': True, 'mark': 'keep'},
                    {'schemaVersion': 1, 'key': 7, 'pinned': True},
                    {'key': self.PROGRAM, 'pinned': True},
                    ['schemaVersion', 1, self.PROGRAM, True])
        for payload in payloads:
            status, reply = self.post(payload)
            self.assertEqual((status, reply['status']), (400, 'schema'), payload)
        self.assertEqual(self.store.all(), {})
        status, _ = self.post(b'not json')
        self.assertEqual(status, 400)

    def test_only_a_same_origin_json_post_without_query_writes(self):
        payload = {'schemaVersion': 1, 'key': self.PROGRAM, 'pinned': True}
        for route, method, headers, code in (
                ('/api/showcase', 'GET', {'Origin': 'http://evil.example'}, 403),
                ('/api/showcase', 'POST', {'Origin': 'http://evil.example', 'Content-Type': 'application/json'}, 403),
                ('/api/showcase?x=1', 'POST', {'Content-Type': 'application/json'}, 403),
                ('/api/showcase', 'POST', {'Content-Type': 'text/plain'}, 403),
                ('/api/showcase', 'POST', {'Content-Type': 'text/html'}, 403),
                ('/api/showcase?x=1', 'GET', {}, 400),
                ('/api/showcase', 'PUT', {'Content-Type': 'application/json'}, 405),
                ('/api/showcase', 'OPTIONS', {'Content-Type': 'application/json'}, 403),
                ('/api/showcas', 'GET', {}, 404)):
            status, _ = self.request(route, method, headers=headers,
                                     data=payload if method in ('POST', 'PUT') else None)
            self.assertEqual(status, code, (route, method, headers))
        self.assertEqual(self.store.all(), {})
        port = self.httpd.server_address[1]
        status, reply = self.post(payload, {'Origin': f'http://127.0.0.1:{port}', 'Sec-Fetch-Site': 'same-origin'})
        self.assertEqual((status, list(reply['showcase'])), (200, [self.PROGRAM]))

    def test_the_existing_64_kib_body_bound_still_refuses_an_oversized_write(self):
        body = json.dumps({'schemaVersion': 1, 'key': self.PROGRAM, 'pinned': True,
                           'pad': 'x' * (64 * 1024)}).encode()
        status, reply = self.post(body)
        self.assertEqual((status, reply['status']), (413, 'body-limit'))
        self.assertEqual(self.store.all(), {})

    def test_the_phone_serve_policy_stays_the_shared_guard(self):
        payload = {'schemaVersion': 1, 'key': self.PROGRAM, 'pinned': True}
        self.assertEqual(self.phone_request(self.phone_headers())[0], 403)   # closed until configured
        config = Path(self.home) / 'pane-remote.json'
        config.write_text(json.dumps({'origin': ORIGIN, 'login': LOGIN}), encoding='utf-8')
        policy = server.load_remote_policy(config)
        self.assertIsNotNone(policy)
        self.httpd.remote_origin_policy = policy
        self.assertEqual(self.phone_request(self.phone_headers())[0], 200)
        port = self.httpd.server_address[1]
        self.assertEqual(self.phone_request([('Host', f'127.0.0.1:{port}')])[0], 200)  # desktop unchanged
        status, reply = self.phone_request(self.phone_headers(), 'POST', payload)
        self.assertEqual((status, list(reply['showcase'])), (200, [self.PROGRAM]))
        refused = (self.phone_headers(login=None), self.phone_headers(login='someone@else'),
                   self.phone_headers(site='cross-site'), self.phone_headers(site='same-site'),
                   self.phone_headers(origin='https://foreign.invalid'),
                   self.phone_headers() + [('Origin', ORIGIN)],
                   self.phone_headers() + [('Host', AUTHORITY)],
                   self.phone_headers() + [('Tailscale-User-Login', LOGIN)])
        for fields in refused:
            for method, data in (('GET', None), ('POST', payload)):
                status, _ = self.phone_request(fields, method, data)
                self.assertEqual(status, 403, fields)
        self.assertEqual(list(self.store.all()), [self.PROGRAM])   # only the accepted pin landed


if __name__ == '__main__':
    unittest.main()
