"""U13 exact binding route: GET /api/conversation/binding on fixture services. No live stores."""
import http.client
import json
import sys
import threading
import unittest
from http.server import ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlencode

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import server  # noqa: E402

UUID = '11111111-1111-1111-1111-111111111111'
SESSION = 'claude:cc-' + UUID
EXECUTION = 'cc-' + UUID
OC = 'opencode:ses_bindingfixture1'
AGENT = 'abc'


class Host:
    """Exact execution lookup only. A sidebar-style list (no execution_ids) is refused."""

    def __init__(self, records, address=None, fail=None):
        self.records = records
        self.address = address
        self.fail = fail
        self.calls = []

    def _inventory_call(self, method, **params):
        self.calls.append((method, params))
        if self.fail:
            raise server.ReaderError(503, 'unavailable', 'host down')
        if method != 'list' or params.get('execution_ids') != [EXECUTION] or params.get('summary') is not True:
            raise AssertionError('binding must be an exact execution lookup, not a sidebar list')
        return [r for r in self.records if r.get('execution_id') == EXECUTION]

    def _ref(self, kind, identity):
        return 'ref-' + kind + '-' + '-'.join(str(part) for part in identity)

    def live_address(self, uuid, agent=None):
        self.calls.append(('live_address', uuid, agent))
        if self.address is None:
            return None
        return list(self.address)


class OpenCode:
    def __init__(self, meta=None, fail=None):
        self.meta = meta
        self.fail = fail
        self.calls = []

    def _metadata(self, sid):
        self.calls.append(sid)
        if self.fail:
            raise server.ReaderError(self.fail[0], self.fail[1], self.fail[2])
        if not self.meta or self.meta.get('id') != sid:
            raise server.ReaderError(404, 'missing', 'no such session')
        return self.meta, 12


class Archive:
    def __init__(self, found=None, fail=None):
        self.found = found
        self.fail = fail
        self.calls = []

    def sessions(self, unit=None, keys=None):
        self.calls.append(keys)
        if self.fail:
            raise server.ReaderError(503, 'unavailable', 'archive unreadable')
        if keys and self.found and self.found.get('key') in keys:
            bucket = 'opencode' if self.found['key'].startswith('opencode:') else 'claude'
            return {'claude': [self.found] if bucket == 'claude' else [],
                    'opencode': [self.found] if bucket == 'opencode' else [], 'missing': []}
        return {'claude': [], 'opencode': [], 'missing': list(keys or [])}


class Binding(unittest.TestCase):
    def setUp(self):
        self.host = Host([{
            'execution_id': EXECUTION, 'native_uuid': UUID, 'role': 'Manager', 'generation': 4,
            'cwd': '/tmp/fixture', 'label': 'Fixture Manager', 'program': '[ap:6MU3WV]',
            'labels': {'program_core': '6MU3WV'},
        }])
        self.opencode = OpenCode({'id': 'ses_bindingfixture1', 'title': 'Fixture OC'})
        self.archive = Archive({'key': SESSION, 'role': 'conductor', 'displayRole': 'Conductor',
                                'roleSource': 'archive', 'program': '6MU3WV', 'title': 'Archived',
                                'sessionRef': 'h_sess', 'scopes': [{'scopeRef': 'h_scope'}],
                                'archived': {'key': SESSION}})
        self.httpd = ThreadingHTTPServer(('127.0.0.1', 0), server.Handler)
        self.httpd.claude_reader = self.host
        self.httpd.opencode_conversation = self.opencode
        self.httpd.history_archive = self.archive
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.thread.start()

    def tearDown(self):
        self.httpd.shutdown()
        self.httpd.server_close()
        self.thread.join(timeout=5)

    def get(self, query, method='GET', headers=None):
        connection = http.client.HTTPConnection('127.0.0.1', self.httpd.server_address[1], timeout=10)
        connection.request(method, '/api/conversation/binding?' + urlencode(query), headers=headers or {})
        response = connection.getresponse()
        raw = response.read()
        connection.close()
        return response.status, json.loads(raw)

    def test_history_keeps_recorded_role_and_program_and_a_missing_key_is_missing(self):
        status, data = self.get({'projection': 'history', 'sessionKey': SESSION})
        self.assertEqual(data['outcome'], 'ok', data)
        self.assertEqual(data['descriptor']['roleFacts']['role'], 'conductor')
        self.assertIs(data['descriptor']['roleFacts']['isManager'], False)
        self.assertEqual(data['descriptor']['program'], '6MU3WV')
        self.assertEqual(data['binding']['sessionRef'], 'h_sess')
        self.assertEqual(self.archive.calls, [[SESSION]])
        self.archive.found = None
        status, missing = self.get({'projection': 'history', 'sessionKey': SESSION})
        self.assertEqual(missing['outcome'], 'missing')

    def test_history_opencode_key_reaches_the_archive_and_keeps_recorded_role(self):
        """An archived OpenCode key must reach HistoryArchive.sessions(keys=), not the early kind guard."""
        self.archive.found = {
            'key': OC, 'role': 'quick-worker', 'displayRole': 'Quick worker', 'roleSource': 'archive',
            'program': '6MU3WV', 'title': 'Archived OpenCode', 'manager': True, 'kind': 'manager',
            'sessionRef': 'h_oc', 'scopes': [{'scopeRef': 'h_oc_main'}], 'fileEpoch': 'h_oc_epoch',
            'archived': {'key': OC},
        }
        status, data = self.get({'projection': 'history', 'sessionKey': OC})
        self.assertEqual(status, 200, data)
        self.assertEqual(data['outcome'], 'ok')
        self.assertEqual(self.archive.calls, [[OC]])
        self.assertEqual(self.opencode.calls, [])
        self.assertEqual(self.host.calls, [])
        self.assertEqual(data['descriptor']['sessionKey'], OC)
        self.assertEqual(data['descriptor']['roleFacts']['role'], 'quick-worker')
        self.assertEqual(data['descriptor']['roleFacts']['provenance'], 'archive')
        self.assertIs(data['descriptor']['roleFacts']['isManager'], False)
        self.assertEqual(data['descriptor']['program'], '6MU3WV')
        self.assertNotIn('manager', data)
        self.assertNotIn('manager', data['descriptor'])
        self.assertNotIn('manager', data['binding'])
        self.assertEqual(data['binding'], {
            'projection': 'history', 'sessionKey': OC, 'sessionRef': 'h_oc',
            'scopeRef': 'h_oc_main', 'fileEpoch': 'h_oc_epoch', 'leaf': None,
        })

    def test_invalid_source_never_cross_addresses(self):
        status, data = self.get({'projection': 'host', 'sessionKey': OC})
        self.assertEqual(status, 400, data)
        self.assertEqual(data['outcome'], 'unavailable')
        self.assertIsNone(data.get('binding'))
        self.assertEqual(self.host.calls, [])
        self.assertEqual(self.opencode.calls, [])
        self.assertEqual(self.archive.calls, [])
        status, crossed = self.get({'projection': 'opencode', 'sessionKey': SESSION})
        self.assertEqual(status, 400, crossed)
        self.assertEqual(crossed['outcome'], 'unavailable')
        self.assertIsNone(crossed.get('binding'))
        self.assertEqual(self.host.calls, [])
        self.assertEqual(self.opencode.calls, [])
        self.assertEqual(self.archive.calls, [])
        status, native = self.get({'projection': 'native', 'sessionKey': OC})
        self.assertEqual(status, 400, native)
        self.assertEqual(native['outcome'], 'unavailable')
        self.assertIsNone(native.get('binding'))
        self.assertEqual(self.host.calls, [])
        self.assertEqual(self.opencode.calls, [])
        self.assertEqual(self.archive.calls, [])

    def test_stale_history_epoch_is_changed_binding_not_another_conversation(self):
        self.archive.found['fileEpoch'] = 'h_body'
        status, data = self.get({'projection': 'history', 'sessionKey': SESSION, 'fileEpoch': 'other-epoch'})
        self.assertEqual(data['outcome'], 'changedBinding', data)
        self.assertIsNone(data['binding'])


if __name__ == '__main__':
    unittest.main()
