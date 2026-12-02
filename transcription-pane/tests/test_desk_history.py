"""⚖️ The Desk's decisions (desk_history.py) and its route (GET /api/desk/history).

No real oc.sh, CLI, nexus-data or Workflowy read ever runs: a runner stands in for each `oc.sh desk history` child.
"""
import scratch_settings  # noqa: F401  (a scratch Library before any pane import)
import http.client
import json
import pathlib
import sys
import threading
from http.server import ThreadingHTTPServer

import pytest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
import server  # noqa: E402
import desk_history  # noqa: E402
import standing_agents  # noqa: E402

FIXTURE = json.loads((pathlib.Path(__file__).resolve().parent / 'fixtures' / 'desk' / 'history.json').read_text(encoding='utf-8'))


def cli_rulings():
    """The rulings as `oc.sh desk history --json` prints them: each record whole, its steer printout included."""
    rulings = json.loads(json.dumps(FIXTURE['rulings']))
    for r in rulings:
        r['sent'].pop('receiptChars', None)
        if r['sent']['state'] != 'none':
            r['sent']['receipt'] = 'STEER → ' + str(r['sent']['to']) + ' · delivered\n' * 3
    return rulings


class Runner:
    """Stands in for run_child: answers every history child, records each argv, cwd and timeout."""

    def __init__(self, answer=None, gate=None):
        self.answer, self.gate = answer, gate
        self.calls, self.lock = [], threading.Lock()

    def __call__(self, argv, cwd, timeout):
        with self.lock:
            self.calls.append((list(argv), str(cwd), timeout))
        if self.gate is not None:
            self.gate.wait(5)
        if callable(self.answer):
            return self.answer(argv)
        if self.answer is not None:
            return self.answer
        return 0, json.dumps({'schemaVersion': 1, 'since': argv[-1], 'count': 7, 'rulings': cli_rulings(), 'unreadable': []}), ''


def owner(runner=None, now=None, **kw):
    clock = (lambda: now[0]) if now is not None else (lambda: 1800000000.0)
    return desk_history.DeskHistory(runner=runner or Runner(), clock=clock, **kw)


def test_fixed_argv_and_cwd_one_child_per_window():
    runner = Runner()
    desk = owner(runner)
    for since in ('1h', '6h', '24h', '7d', 'all'):
        assert desk.history(since)[0] == 200
    assert [c[0] for c in runner.calls] == [['bash', str(standing_agents.OC_SH), 'desk', 'history', '--json', '--since', s]
                                            for s in ('1h', '6h', '24h', '7d', '0')]
    assert {c[1] for c in runner.calls} == {str(standing_agents.REPO)} and {c[2] for c in runner.calls} == {90.0}


def test_rulings_come_back_as_parsed_every_outcome_with_only_the_steer_printout_left_out():
    code, payload = owner().history('all')
    assert code == 200 and payload['ok'] is True and payload['since'] == 'all' and payload['count'] == 7
    assert payload['readAt'] == 1800000000000 and payload['servedAt'] == 1800000000000 and payload['cacheHit'] is False
    assert [r['outcome'] for r in payload['rulings']] == ['settled', 'parked', 'to-dan', 'parked', 'going-ahead', 'returned', 'settled']
    for got, sent in zip(payload['rulings'], cli_rulings()):
        assert 'receipt' not in got['sent']
        assert got['sent'].get('receiptChars', 0) == len(sent['sent'].get('receipt') or '')
        assert ('receiptChars' in got['sent']) == ('receipt' in sent['sent']), 'a record with no receipt gains no count'
        assert {k: v for k, v in got.items() if k != 'sent'} == {k: v for k, v in sent.items() if k != 'sent'}
    assert payload['rulings'][0]['rests_on'] == FIXTURE['rulings'][0]['rests_on']


def test_a_window_answers_again_for_15_s_each_window_on_its_own_and_refresh_reads_again():
    now, runner = [1800000000.0], Runner()
    desk = owner(runner, now)
    assert desk.history('24h')[1]['cacheHit'] is False
    now[0] += 14
    assert desk.history('24h')[1]['cacheHit'] is True and len(runner.calls) == 1
    assert desk.history('7d')[1]['cacheHit'] is False and len(runner.calls) == 2
    assert desk.history('24h', refresh=True)[1]['cacheHit'] is False and len(runner.calls) == 3
    now[0] += 16
    assert desk.history('24h')[1]['cacheHit'] is False and len(runner.calls) == 4


@pytest.mark.parametrize('answer,needle', [
    ((1, '', 'FAILED: nexus-data Git read failed'), 'no output (exit 1): FAILED: nexus-data Git read failed'),
    ((0, 'not json', ''), 'output that is not its history JSON (exit 0)'),
    ((0, json.dumps([]), ''), 'output that is not its history JSON (exit 0)'),
    ((None, '', ' (no answer within 90 s: stopped)'), 'no output (no exit: stopped)'),
])
def test_an_unusable_child_is_a_502_with_a_plain_error_never_kept(answer, needle):
    runner = Runner(answer)
    desk = owner(runner)
    code, payload = desk.history('24h')
    assert code == 502 and payload['ok'] is False and needle in payload['error'], payload
    desk.history('24h')
    assert len(runner.calls) == 2, 'a failed reading is never reused'


@pytest.mark.parametrize('since', ['', '2h', '0', '30d', 'ALL', None])
def test_any_other_window_is_refused_before_any_child(since):
    runner = Runner()
    with pytest.raises(desk_history.DeskHistoryError) as caught:
        owner(runner).history(since)
    assert caught.value.code == 400 and runner.calls == []


def test_identical_reads_in_flight_share_one_child_and_a_gone_page_stops_waiting():
    gate = threading.Event()
    runner = Runner(gate=gate)
    desk = owner(runner)
    results = []
    threads = [threading.Thread(target=lambda: results.append(desk.history('6h', wait=0.01))) for _ in range(3)]
    for t in threads:
        t.start()
    assert desk.history('6h', gone=lambda: True, wait=0.01) is None
    gate.set()
    for t in threads:
        t.join(5)
    assert len(runner.calls) == 1 and [r[0] for r in results] == [200, 200, 200]


def test_a_failing_runner_is_answered_and_never_kept():
    def boom(argv):
        raise OSError('no bash')
    desk = owner(Runner(boom))
    code, payload = desk.history('1h')
    assert code == 502 and 'could not run oc.sh: no bash' in payload['error'] and desk.kept == {}


# ---------------------------------------------------------------------------------------------- the route

@pytest.fixture
def pane():
    httpd = ThreadingHTTPServer(('127.0.0.1', 0), server.Handler)
    httpd.desk_history = owner(Runner())
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    yield httpd
    httpd.shutdown()
    httpd.server_close()
    thread.join()


def request(httpd, path='/api/desk/history', method='GET', headers=()):
    connection = http.client.HTTPConnection('127.0.0.1', httpd.server_port, timeout=10)
    connection.putrequest(method, path, skip_host=True, skip_accept_encoding=True)
    if 'Host' not in dict(headers):
        connection.putheader('Host', f'127.0.0.1:{httpd.server_port}')
    for key, value in headers:
        connection.putheader(key, value)
    connection.endheaders()
    response = connection.getresponse()
    raw = response.read()
    code, reply_headers = response.status, dict(response.getheaders())
    connection.close()
    try:
        return code, reply_headers, json.loads(raw)
    except ValueError:
        return code, reply_headers, raw


def test_route_answers_each_window_and_refresh(pane):
    code, headers, payload = request(pane, '/api/desk/history?since=7d')
    assert code == 200 and headers['Cache-Control'] == 'no-store' and 'Access-Control-Allow-Origin' not in headers
    assert payload['since'] == '7d' and payload['count'] == 7 and payload['cacheHit'] is False
    assert request(pane)[2]['since'] == '24h'
    assert request(pane, '/api/desk/history?since=7d')[2]['cacheHit'] is True
    assert request(pane, '/api/desk/history?since=all&refresh=1')[2]['cacheHit'] is False
    assert [c[0][-1] for c in pane.desk_history.runner.calls] == ['7d', '24h', '0']


def test_route_refuses_bad_methods_queries_and_preflight(pane):
    for path, method, want in (('/api/desk/history', 'POST', 405), ('/api/desk/history', 'DELETE', 405),
                               ('/api/desk/history?since=1y', 'GET', 400), ('/api/desk/history?since', 'GET', 400),
                               ('/api/desk/history?refresh=0', 'GET', 400), ('/api/desk/history?since=1h&since=6h', 'GET', 400),
                               ('/api/desk/history?id=DR-20270115-004', 'GET', 400), ('/api/desk/history', 'OPTIONS', 403)):
        code, _, payload = request(pane, path, method)
        assert code == want, (path, method, code, payload)
        assert payload['ok'] is False and payload['error'], payload
    assert pane.desk_history.runner.calls == []


def test_route_keeps_the_loopback_and_configured_serve_origin_policy(pane, tmp_path):
    for extra in ([('Origin', 'http://foreign.invalid')], [('Sec-Fetch-Site', 'cross-site')], [('Host', 'evil.example')]):
        assert request(pane, headers=extra)[0] == 403, extra
    assert pane.desk_history.runner.calls == []
    assert request(pane, headers=[('Origin', f'http://127.0.0.1:{pane.server_port}'), ('Sec-Fetch-Site', 'same-origin')])[0] == 200
    origin, login = 'https://pane.example.ts.net', 'dan@example.test'
    serve = [('Host', 'pane.example.ts.net'), ('Origin', origin), ('Tailscale-User-Login', login)]
    assert request(pane, headers=serve)[0] == 403  # no remote policy configured: refused
    config = tmp_path / 'pane-remote.json'
    config.write_text(json.dumps({'origin': origin, 'login': login}))
    pane.remote_origin_policy = server.load_remote_policy(config)
    assert request(pane, '/api/desk/history?since=1h', headers=serve)[0] == 200


def test_route_502_carries_a_plain_error(pane):
    pane.desk_history = owner(Runner((2, '', 'BAD INPUT: --since must be a duration')))
    code, _, payload = request(pane, '/api/desk/history?since=24h')
    assert code == 502 and payload['ok'] is False and 'BAD INPUT' in payload['error'] and payload['cacheHit'] is False


def test_the_production_owner_reaches_the_dispatch_with_the_real_child_runner():
    assert isinstance(server._desk, desk_history.DeskHistory)
    assert server._desk.runner is standing_agents.run_child and server._desk.oc_sh == standing_agents.OC_SH
    assert server._desk.cwd == standing_agents.REPO and (standing_agents.REPO / 'scripts' / 'oc.sh').is_file()
    assert (standing_agents.REPO / 'scripts' / 'oc_desk.py').is_file()
