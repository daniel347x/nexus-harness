"""Neon archives reuse the real History HTTP reader and its existing host-shaped lane."""
import http.client
import json
from urllib.parse import urlencode

from history_fixture import Archive, assistant, user
from test_history_archive import Pane, T0, uid


class NeonHistory(Pane):
    def build_native(self):
        native = uid(73)
        eid = 'agy-' + native
        key = 'antigravity:' + eid
        turns = [user(0, T0, 'Dan has exact explicit native words.'),
                 assistant(1, T0 + 1000, 'The Manager keeps this exact answer.', model='gemini-4-neon'),
                 user(2, T0 + 2000, 'Desk-001 writes: this is automation.', origin='synthetic')]
        for index, turn in enumerate(turns):
            turn['id'] = uid(80 + index)
        record = {'backend': 'antigravity', 'host_uuid': native, 'execution_id': eid, 'id': eid,
                  'role': 'Manager', 'generation': 1, 'state': 'closed', 'owner': 'gone',
                  'created': T0 / 1000, 'recency': (T0 + 2000) / 1000, 'model': 'gemini-4-neon',
                  'effort': 'xhigh', 'labels': {'manager_session': '365', 'title': 'Manager-Session-365'}}
        archive = Archive(self.path)
        archive.add(key, turns=turns, source=record, role='Manager', archive_version=3,
                    chosen_name='Manager-Session-365')
        archive.close()
        return key, eid, turns

    def test_native_program_session_glance_and_events_are_read_only_with_exact_ids(self):
        key, eid, turns = self.build_native()
        page = self.ok('/api/history/programs')
        self.assertEqual(page['units'][0]['unit'], 'session:' + key)
        # The existing host lane already carries Neon live; History keeps that same protocol.
        row = page['claude'][0]
        self.assertEqual((row['backend'], row['executionId'], row['role']), ('antigravity', eid, 'Manager'))
        self.assertIsNone(row['targetRef'])
        self.assertFalse(row['capabilities'].get('send'))
        sessions = self.ok('/api/history/sessions?' + urlencode({'keys': key}))
        self.assertEqual(sessions['claude'][0]['archived']['key'], key)
        self.assertEqual(sessions['missing'], [])
        glance = self.ok('/api/history/glance?' + urlencode({'key': key}))
        self.assertEqual(glance['key'], key)
        events = self.ok('/api/history/events?' + urlencode({'key': key, 'fromSeq': 0}))
        self.assertEqual(events['source'], 'history')
        rows = events['events']
        self.assertEqual(rows[0]['text'], turns[0]['text'])
        self.assertEqual(rows[1]['text'], turns[1]['text'])
        self.assertEqual(rows[0]['aliases'], [turns[0]['id']])
        self.assertEqual(rows[0]['star']['key'], 'item:' + key + '@' + turns[0]['id'])
        self.assertTrue(rows[2]['text'].startswith('Neon · automation\n'))
        self.assertFalse(events['busy'])
        self.assertIsNone(events['deltaCursor'])

    def test_native_history_binding_and_bad_key_use_the_existing_routes(self):
        key, _, _ = self.build_native()
        connection = http.client.HTTPConnection('127.0.0.1', self.httpd.server_address[1], timeout=15)
        connection.request('GET', '/api/conversation/binding?' + urlencode({
            'projection': 'history', 'sessionKey': key}))
        response = connection.getresponse()
        data = json.loads(response.read())
        connection.close()
        self.assertEqual(response.status, 200, data)
        self.assertEqual(data['descriptor']['sessionKey'], key)
        self.assertEqual(data['outcome'], 'ok')
        self.assertTrue(data['binding']['sessionRef'].startswith('h_'))
        status, _ = self.get('/api/history/events?' + urlencode({'key': 'antigravity:agy-invalid'}))
        self.assertEqual(status, 400)
