"""Full program names: inert batched daemon, cache clocks and actual inventory HTTP routes."""
import http.client
import json
from pathlib import Path
import sys
import threading
import time
from types import SimpleNamespace
import unittest
from http.server import ThreadingHTTPServer

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / 'scripts'))
from program_titles import ProgramTitles, full_program_title, read_titles
import server


FULL = 'PROGRAM · Millions of events: keep the Claude host and the Manager App fast as the stores grow — every program readable 雪'


def heading(core, title=FULL):
    return f'# [12345678] [ap:{core}] 📦 {title} #prog-root #wfy-ns--local ▸12 · desc:35 · self:2.3KiB · tree:87.4KiB'


def settled(cache):
    end = time.monotonic() + 2
    while cache.running and time.monotonic() < end:
        time.sleep(0.001)
    if cache.running:
        raise AssertionError('inert program-title fill did not settle')


class Titles(unittest.TestCase):
    def test_full_root_heading_only_no_aliases_errors_tags_metrics_or_length_cut(self):
        text = '# 📄 [1] [ap:AAAAAA]\n' + heading('AAAAAA') + '\n# ⚠️ ENTRY FAILED · [ap:BBBBBB]\n' + heading('CCCCCC', 'Not requested')
        self.assertEqual(read_titles(text, {'AAAAAA', 'BBBBBB'}), {'AAAAAA': FULL})
        self.assertGreater(len(FULL), 60)
        self.assertEqual(full_program_title('🧰 PROGRAM: A complete title — and its subtitle #prog-root'), 'A complete title — and its subtitle')
        self.assertEqual(read_titles(None, {'AAAAAA'}), {})

    def test_one_nonblocking_batched_fill_shared_across_inventory_pages_and_backends(self):
        entered, release, calls = threading.Event(), threading.Event(), []
        class Client:
            def __init__(self, **kwargs):
                self.timeout = kwargs['timeout']
            def call(self, family, verb, params):
                calls.append((family, verb, params, self.timeout)); entered.set(); release.wait(2)
                return heading('AAAAAA') + '\n' + heading('BBBBBB', 'PROGRAM · Second full program name')
        cache = ProgramTitles(client_factory=Client)
        cc = {'sessions': [{'lineage': {'program': 'AAAAAA'}, 'title': FULL[:60]}]}
        oc = {'sessions': [{'program': 'BBBBBB', 'title': 'short'}]}
        self.assertEqual(cache.attach(cc)['programTitles'], {})
        self.assertEqual(cache.attach(oc)['programTitles'], {})
        self.assertTrue(entered.wait(1))
        for _ in range(10):
            self.assertEqual(cache.attach(cc)['programTitles'], {})
        release.set(); settled(cache)
        self.assertEqual(len(calls), 1)
        family, verb, params, timeout = calls[0]
        self.assertEqual((family, verb, timeout), ('glimpse', 'estate', 120))
        self.assertEqual(json.loads(params['handle']), [{'node': '[ap:AAAAAA]'}, {'node': '[ap:BBBBBB]'}])
        self.assertTrue(params['headings_only'])
        self.assertEqual(cache.attach(cc)['programTitles'], {'AAAAAA': FULL})
        self.assertEqual(cache.attach(oc)['programTitles'], {'BBBBBB': 'PROGRAM · Second full program name'})
        self.assertNotIn('programTitles', cc, 'never mutate a backend cache or its stored session titles')
        self.assertEqual(cc['sessions'][0]['title'], FULL[:60])
        self.assertEqual(len(calls), 1, 'cached inventories never make per-render/per-program reads')

    def test_ttl_refresh_and_per_entry_failure_keep_last_good_without_holding_inventory(self):
        now, response, calls = [100], [heading('AAAAAA')], []
        class Client:
            def __init__(self, **_): pass
            def call(self, *args):
                calls.append(args)
                if isinstance(response[0], Exception): raise response[0]
                return response[0]
        cache = ProgramTitles(client_factory=Client, clock=lambda: now[0], ttl=900, retry=60)
        answer = {'sessions': [{'program': 'AAAAAA'}, {'lineage': {'program': 'BBBBBB'}}]}
        cache.attach(answer); settled(cache)
        self.assertEqual(cache.attach(answer)['programTitles'], {'AAAAAA': FULL})
        self.assertEqual(len(calls), 1)
        now[0] += 59;cache.attach(answer);self.assertEqual(len(calls), 1)
        now[0] += 1;response[0] = RuntimeError('daemon unavailable')
        cache.attach(answer);settled(cache)
        self.assertEqual(cache.attach(answer)['programTitles'], {'AAAAAA': FULL})
        self.assertEqual(len(calls), 2)
        self.assertEqual(json.loads(calls[-1][2]['handle']), [{'node': '[ap:BBBBBB]'}], 'only the failed entry retries')
        now[0] += 840;response[0] = heading('AAAAAA', FULL + ' renamed') + '\n' + heading('BBBBBB', 'Newly readable')
        self.assertEqual(cache.attach(answer)['programTitles']['AAAAAA'], FULL, 'stale-while-refresh retains the full name')
        settled(cache)
        self.assertEqual(cache.attach(answer)['programTitles'], {'AAAAAA': FULL + ' renamed', 'BBBBBB': 'Newly readable'})

    def test_manager_only_and_unavailable_inventories_schedule_no_daemon_read(self):
        def forbidden(**_): raise AssertionError('no program, no Workflowy read')
        cache = ProgramTitles(client_factory=forbidden)
        for answer in ({'sessions': []}, {'sessions': [{'title': 'Manager-Session-226'}]}, {'status': 'unavailable'}):
            self.assertIs(cache.attach(answer), answer)
        self.assertFalse(cache.running)


class Routes(unittest.TestCase):
    def test_both_existing_inventory_routes_carry_the_same_cached_full_name_without_rewriting_session_titles(self):
        class Client:
            def __init__(self, **_): pass
            def call(self, *args): return heading('AAAAAA')
        cache = ProgramTitles(client_factory=Client)
        cc = {'schemaVersion': 1, 'backend': 'claude', 'sessions': [{'source': 'host', 'title': FULL[:60], 'lineage': {'program': 'AAAAAA'}}]}
        oc = {'schemaVersion': 1, 'backend': 'opencode', 'status': 'complete', 'sessions': [{'program': 'AAAAAA', 'title': FULL[:60]}]}
        empty = lambda **_: {}
        reader = SimpleNamespace(sessions=lambda **_: cc, events=empty, subagents=empty, context=empty, artifact=empty, snapshot=empty)
        httpd = ThreadingHTTPServer(('127.0.0.1', 0), server.Handler)
        httpd.program_titles, httpd.claude_reader = cache, reader
        httpd.opencode_programs = SimpleNamespace(programs=lambda **_: oc)
        worker = threading.Thread(target=httpd.serve_forever, daemon=True);worker.start()
        def get(route):
            conn = http.client.HTTPConnection('127.0.0.1', httpd.server_address[1], timeout=3)
            conn.request('GET', route);resp = conn.getresponse();body = json.loads(resp.read());conn.close()
            self.assertEqual(resp.status, 200, body)
            return body
        try:
            get('/api/claude/sessions?details=0');settled(cache)
            for route in ('/api/claude/sessions?details=0', '/api/opencode/programs?view=week'):
                body = get(route)
                self.assertEqual(body['programTitles'], {'AAAAAA': FULL})
                self.assertEqual(body['sessions'][0]['title'], FULL[:60])
        finally:
            httpd.shutdown();httpd.server_close();worker.join();settled(cache)


if __name__ == '__main__':
    unittest.main()
