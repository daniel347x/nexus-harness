"""The App's own sampler (P3 [ap:Y1I5DT] §5 W2.0): every route timed, stacks when the App passes one core.

Every server here is the tests' own: a ThreadingHTTPServer on an ephemeral loopback port running the real
server.Handler, with the one route each test needs replaced by a fake. Never the live App, never a live store.
A request is read to the server's close, so its handler, and the timing in its finally, has finished.
"""
import scratch_settings  # noqa: F401  (a scratch Library before any pane import)
import json
import os
import pathlib
import socket
import sys
import tempfile
import threading
import time
import unittest
from http.server import ThreadingHTTPServer
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
import pane_sampler  # noqa: E402
import server  # noqa: E402


class Clock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now


def records(lines, kind):
    """The JSON records of one line kind, from everything the sampler wrote (a block is several lines)."""
    found = []
    for text in lines:
        for line in text.splitlines():
            name, _, record = line.partition(' ')
            if name == kind:
                found.append(json.loads(record))
    return found


def burn_cpu_like_a_handler(handler, seen, burned, release):
    """A CPU-bound fake route: spins on its own request thread until the test has sampled it. Its loop calls no
    Python function, so whenever it is sampled its own frame is the top one."""
    me = threading.current_thread()
    seen.update(name=me.name, native_id=me.native_id)
    start = time.thread_time()
    while time.thread_time() - start < 0.4:
        pass
    burned.set()
    while not release['now']:
        pass
    handler._json(200, {'ok': True})


def park_like_a_request(stop):
    """A request thread parked on an answer: its top frame is threading's wait, called from here."""
    stop.wait()


class PaneSamplerTests(unittest.TestCase):
    def setUp(self):
        self.lines = []
        self.clock = Clock()

    def sampler(self, **kwargs):
        sampler = pane_sampler.PaneSampler(out=self.lines.append, clock=self.clock, every=3600, **kwargs)
        sampler.start()  # its thread waits an hour between laps: each test steps it by hand
        self.addCleanup(sampler.stop)
        return sampler

    def serve(self, sampler):
        httpd = ThreadingHTTPServer(('127.0.0.1', 0), server.Handler)
        httpd.pane_sampler = sampler
        thread = threading.Thread(target=httpd.serve_forever, daemon=True)
        thread.start()

        def cleanup():
            httpd.shutdown()
            httpd.server_close()
            thread.join(timeout=2)
        self.addCleanup(cleanup)
        self.port = httpd.server_port

    def get(self, path, headers=()):
        """One HTTP/1.0 GET read until the server closes: by then its handler has returned."""
        with socket.create_connection(('127.0.0.1', self.port), timeout=20) as conn:
            head = f'GET {path} HTTP/1.0\r\nHost: 127.0.0.1:{self.port}\r\n'
            head += ''.join(f'{name}: {value}\r\n' for name, value in headers) + '\r\n'
            conn.sendall(head.encode())
            data = b''
            while chunk := conn.recv(65536):
                data += chunk
        status_line, _, body = data.partition(b'\r\n\r\n')
        return int(status_line.split()[1]), body

    def fake_proc(self, ticks):
        """A /proc/self whose process CPU the test sets; its task/ is this process's real one."""
        root = pathlib.Path(tempfile.mkdtemp(prefix='pane-sampler-')) / 'self'
        root.mkdir()
        self.addCleanup(lambda: __import__('shutil').rmtree(root.parent, ignore_errors=True))
        (root / 'task').symlink_to(f'/proc/{os.getpid()}/task')

        def set_ticks(value):
            (root / 'stat').write_text(f'{os.getpid()} (python3) R ' + '0 ' * 10 + f'{int(value)} 0 ' + '0 ' * 30)
        set_ticks(ticks)
        return str(root), set_ticks

    def test_slow_route_gets_its_line(self):
        sampler = self.sampler()
        self.serve(sampler)

        def slow_wall(handler, query):
            time.sleep(0.3)  # waiting, not working: over 250 ms of wall time, little CPU
            handler._json(200, {'usage': 'fixture'})

        def slow_cpu(handler, query):
            start = time.thread_time()
            while time.thread_time() - start < 0.15:  # working: over 100 ms of its thread's CPU
                pass
            handler._json(200, {'tokens': 'fixture'})

        with patch.object(server.Handler, '_usage_route', slow_wall), \
                patch.object(server.Handler, '_tokens_route', slow_cpu):
            self.assertEqual(self.get('/api/usage?view=week', [('X-Pane-Tab', 'tab-7')])[0], 200)
            self.assertEqual(self.get('/api/tokens')[0], 200)
        by_route = {line['route']: line for line in records(self.lines, 'route')}
        self.assertEqual(set(by_route), {'/api/usage', '/api/tokens'}, self.lines)
        usage = by_route['/api/usage']
        self.assertEqual((usage['method'], usage['status'], usage['tab']), ('GET', 200, 'tab-7'))
        self.assertGreaterEqual(usage['wall_ms'], 250)
        self.assertLess(usage['cpu_ms'], 100)
        self.assertEqual(usage['bytes'], len(b'{"usage":"fixture"}'))
        self.assertGreaterEqual(usage['threads'], 2)
        tokens = by_route['/api/tokens']
        self.assertGreaterEqual(tokens['cpu_ms'], 100)
        self.assertNotIn('tab', tokens)  # the request named no tab
        print('route line example: route ' + json.dumps(usage))

    def test_fast_route_only_in_the_minute_line(self):
        sampler = self.sampler()
        self.serve(sampler)
        sampler.step()  # opens the minute
        with patch.object(server.Handler, '_proxy', lambda handler: handler._json(200, {'data': {}})):
            for sid in ('ses_fixtureA', 'ses_fixtureB', 'ses_fixtureC'):
                self.assertEqual(self.get(f'/oc/api/session/{sid}/message')[0], 200)
        self.assertEqual(records(self.lines, 'route'), [], 'a fast request writes no line of its own')
        self.clock.now += 30
        sampler.step()
        self.assertEqual(records(self.lines, 'route-minute'), [], 'the minute is not over')
        self.clock.now += 30
        sampler.step()
        minute = records(self.lines, 'route-minute')
        self.assertEqual(len(minute), 1, self.lines)  # one route: its three ids are one parameter
        row = minute[0]
        self.assertEqual((row['route'], row['count']), ('/oc/api/session/{sessionID}/message', 3))
        self.assertLessEqual(row['wall_max_ms'], row['wall_ms'])
        self.assertLessEqual(row['cpu_max_ms'], row['cpu_ms'])
        self.assertLess(row['wall_max_ms'], 250)
        self.clock.now += 60
        sampler.step()
        self.assertEqual(len(records(self.lines, 'route-minute')), 1, 'a quiet minute writes nothing')
        print('route-minute line example: route-minute ' + json.dumps(row))
        for path, name in (('/api/claude/sessions', '/api/claude/sessions'),
                           ('/src/companion/' + 'a' * 40 + '/app.js', '/src/companion/{commit}/app.js'),
                           ('/src/nexus/' + 'b' * 40 + '/katex/katex.min.js', '/src/nexus/{commit}/katex/katex.min.js'),
                           ('/files/mnt/e/shots/one.png', '/files/{path}'),
                           ('/oc/api/session/ses_1/message/msg_2/part/prt_3', '/oc/api/session/{sessionID}/message/{messageID}/part/{partID}'),
                           ('/oc/api/session/active', '/oc/api/session/active')):
            self.assertEqual(pane_sampler.route_name(path), name)

    def test_over_one_core_writes_one_sampler_block_naming_the_busy_thread(self):
        proc, set_ticks = self.fake_proc(10_000)
        sampler = self.sampler(proc=proc)
        self.serve(sampler)
        sampler.step()  # the baseline, before the busy request exists
        seen, burned, release = {}, threading.Event(), {'now': False}
        fake = lambda handler, query: burn_cpu_like_a_handler(handler, seen, burned, release)  # noqa: E731
        with patch.object(server.Handler, '_usage_route', fake):
            client = threading.Thread(target=self.get, args=('/api/usage',), daemon=True)
            client.start()
            try:
                self.assertTrue(burned.wait(20), 'the fake handler never burned its CPU')
                self.clock.now += 60
                set_ticks(10_000 + 70 * pane_sampler.CLOCK_TICKS)  # 70 CPU-seconds in 60 s: 1.17 cores
                sampler.step()
            finally:
                release['now'] = True
                client.join(20)
        headers = records(self.lines, 'sampler')
        self.assertEqual(len(headers), 1, self.lines)
        self.assertGreater(headers[0]['cores'], 1)
        busiest = records(self.lines, 'sampler-thread')
        self.assertLessEqual(len(busiest), 12)
        top = busiest[0]
        self.assertEqual((top['name'], top['native_id']), (seen['name'], seen['native_id']))
        self.assertGreaterEqual(top['cpu_s'], 0.3)
        self.assertLessEqual(len(top['frames']), 8)
        self.assertIn('burn_cpu_like_a_handler', top['frames'][0])
        self.assertTrue(any(frame.startswith('transcription-pane/server.py:') and frame.endswith(' _route')
                            for frame in top['frames']), top['frames'])  # the App's request funnel
        print('sampler block example:\n' + next(text for text in self.lines if text.startswith('sampler ')))

    def test_at_most_one_block_a_minute(self):
        proc, set_ticks = self.fake_proc(0)
        sampler = self.sampler(proc=proc)
        blocks_at = []
        for second in range(0, 185, 5):  # two cores the whole time, sampled every 5 s
            self.clock.now = 1000.0 + second
            set_ticks(2 * pane_sampler.CLOCK_TICKS * second)
            before = len(records(self.lines, 'sampler'))
            sampler.step()
            if len(records(self.lines, 'sampler')) > before:
                blocks_at.append(second)
        self.assertEqual(blocks_at, [60, 120, 180])  # the first once 60 s are seen, then one a minute

    def test_many_threads_are_counted_by_their_top_frame(self):
        proc, set_ticks = self.fake_proc(0)
        sampler = self.sampler(proc=proc)
        sampler.step()
        stop = threading.Event()
        waiters = [threading.Thread(target=park_like_a_request, args=(stop,), name=f'fixture-waiter-{n}', daemon=True)
                   for n in range(30)]
        for thread in waiters:
            thread.start()
        try:
            self.clock.now += 60
            set_ticks(90 * pane_sampler.CLOCK_TICKS)
            sampler.step()
        finally:
            stop.set()
            for thread in waiters:
                thread.join(5)
        (piles,) = records(self.lines, 'sampler-waiters')
        self.assertGreaterEqual(piles['threads'], 30)
        frame, count = max(((row['frame'], row['count']) for row in piles['top_frames']), key=lambda pair: pair[1])
        self.assertGreaterEqual(count, 30)
        self.assertIn('test_pane_sampler.py:', frame)  # named by where in the App's code they wait

    def test_timing_costs_little_per_request(self):
        """The witness must not slow the request path: what the timing adds to one request, measured."""
        sampler = self.sampler()
        handler = object.__new__(server.Handler)
        handler.path, handler.command, handler.headers = '/api/usage?view=week', 'GET', {'X-Pane-Tab': 'cost'}
        handler._cloudflare_bound = lambda: False
        handler._dispatch = lambda: None

        def per_request(n, owner):
            handler.server = owner
            wall, cpu = time.perf_counter(), time.thread_time()
            for _ in range(n):
                handler._route()
            return (time.perf_counter() - wall) / n, (time.thread_time() - cpu) / n

        def clock_pair(n):  # the two reads _route takes before it knows whether a sampler listens
            wall, cpu = time.perf_counter(), time.thread_time()
            for _ in range(n):
                time.monotonic(), time.thread_time()
            return (time.perf_counter() - wall) / n, (time.thread_time() - cpu) / n

        timed_owner, bare_owner = SimpleNamespace(pane_sampler=sampler), SimpleNamespace()
        per_request(2000, timed_owner)
        per_request(2000, bare_owner)
        n = 20000
        timed, bare, pair = per_request(n, timed_owner), per_request(n, bare_owner), clock_pair(n)
        sampler.step()  # drains what was recorded
        cost_wall_us = (timed[0] - bare[0] + pair[0]) * 1e6
        cost_cpu_us = (timed[1] - bare[1] + pair[1]) * 1e6
        print(f'timing cost per request: wall {cost_wall_us:.1f} µs, CPU {cost_cpu_us:.1f} µs')
        self.assertLess(cost_wall_us, 200)
        self.assertLess(cost_cpu_us, 200)
        self.assertEqual(records(self.lines, 'route'), [])


if __name__ == '__main__':
    unittest.main()
