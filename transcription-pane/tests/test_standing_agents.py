"""🎛️ 📥 Standing agents (standing_agents.py) and their routes (GET /api/standing-agents, /api/standing-agents/inbox-log).

No real oc.sh, CLI, host, OpenCode or Workflowy read ever runs: a runner stands in for each child, except the cleanup
case, which runs a tiny bash script under the real run_child to prove a silent child is stopped with its whole group.
"""
import scratch_settings  # noqa: F401  (a scratch Library before any pane import)
import http.client
import json
import os
import pathlib
import sys
import tempfile
import threading
import time
from http.server import ThreadingHTTPServer

import pytest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
import server  # noqa: E402
import standing_agents  # noqa: E402

OC_SH = str(standing_agents.OC_SH)
REPO = standing_agents.REPO
ALLOCATOR = {"status": "covering", "session": "cc-24c06f08-958c-4225-ae2b-9bc83632d943", "page": "[ap:R7RI2Z]",
             "title": "Allocator-004", "last_wake_at": "2026-11-19 07:16 UTC", "next_wake_at": "2026-11-19 08:06 UTC",
             "wakes": 4, "host": "alive (ready)", "reason": "last wake 2026-11-19 07:16 UTC; next 2026-11-19 08:06 UTC"}
INBOX = {"status": "stopped", "session": None, "page": None, "title": None, "agent": None, "last_wake_at": None,
         "next_wake_at": None, "wakes": 0, "host": None, "reason": "no inbox agent has registered", "open": 0,
         "unhandled": 0, "due_at": None, "out": None}
EVENTS = [{"at": 1795590000.5, "event": "in", "n": 1, "sender": "Conductor -001 of [ap:ABC123]", "text": "May I merge?"},
          {"at": 1795590060.0, "event": "held", "n": 1, "summary": "asks to merge", "recommends": "yes", "due": 1795590960.0}]


class Runner:
    """Stands in for run_child: answers by the script and verb, records every argv, cwd and timeout."""

    def __init__(self, answers=None, gate=None):
        self.answers = answers or {}
        self.calls, self.lock, self.gate = [], threading.Lock(), gate

    def __call__(self, argv, cwd, timeout):
        with self.lock:
            self.calls.append((list(argv), str(cwd), timeout))
        if self.gate is not None:
            self.gate.wait(5)
        key = 'status' if argv[2] == 'standing' else 'log'
        answer = self.answers.get(key)
        if callable(answer):
            return answer(argv)
        if answer is not None:
            return answer
        if key == 'status':
            return 0, json.dumps({'allocator': ALLOCATOR, 'inbox': INBOX}), ''
        return 0, json.dumps(EVENTS), ''


def owner(runner=None, now=None, **kw):
    clock = (lambda: now[0]) if now is not None else (lambda: 1800000000.0)
    return standing_agents.StandingAgents(runner=runner or Runner(), clock=clock, **kw)


def test_fixed_argv_and_cwd_for_the_one_status_read_and_each_log_window():
    runner = Runner()
    sa = owner(runner)
    code, payload = sa.status()
    assert code == 200
    assert [c[0] for c in runner.calls] == [['bash', OC_SH, 'standing', 'health', '--json']]   # both roles, one child
    assert {c[1] for c in runner.calls} == {str(REPO)} and {c[2] for c in runner.calls} == {standing_agents.CHILD_SECONDS}
    for window, flag in (('24h', '24h'), ('7d', '7d'), ('all', '0')):
        sa.inbox_log(window)
        assert runner.calls[-1][0] == ['bash', OC_SH, 'inbox_agent', 'log', '--json', '--since', flag]


def test_status_answers_each_agents_own_json_unchanged_with_the_one_exit_and_read_time():
    code, payload = owner().status()
    assert code == 200 and payload['schemaVersion'] == 1 and list(payload['agents']) == ['allocator', 'inbox']
    assert payload['agents']['allocator'] == {'ok': True, 'readAt': 1800000000000, 'exit': 0, 'status': ALLOCATOR}
    assert payload['agents']['inbox'] == {'ok': True, 'readAt': 1800000000000, 'exit': 0, 'status': INBOX}
    assert payload['servedAt'] == 1800000000000 and payload['cacheHit'] is False


@pytest.mark.parametrize('answer,needle', [
    ((2, '', 'oc.sh standing health --json: boom'), 'exit 2): oc.sh standing health --json: boom'),
    ((0, 'not json', ''), "output that is not its health JSON (exit 0)"),
    ((0, json.dumps({**ALLOCATOR, 'status': 'asleep'}), ''), 'no allocator reading in its health JSON (exit 0)'),
    ((1, json.dumps({'allocator': ALLOCATOR, 'inbox': INBOX}), ''), 'no allocator reading in its health JSON (exit 1)'),
    ((None, '', ' (no answer within 60 s: stopped)'), 'no output (no exit: stopped): (no answer within 60 s: stopped)'),
])
def test_anything_but_a_role_object_with_a_status_word_is_that_roles_own_plain_error(answer, needle):
    code, payload = owner(Runner({'status': answer})).status()
    assert code == 200
    bad = payload['agents']['allocator']
    assert bad['ok'] is False and 'status' not in bad and needle in bad['error'], bad
    assert bad['error'].startswith('oc.sh standing health --json gave ')


def test_a_role_missing_from_the_one_reading_is_that_roles_own_plain_error():
    code, payload = owner(Runner({'status': (0, json.dumps({'allocator': ALLOCATOR}), '')})).status()
    assert code == 200 and payload['agents']['allocator']['ok'] is True     # the role it names still reads
    bad = payload['agents']['inbox']
    assert bad['ok'] is False and bad['error'].startswith(
        'oc.sh standing health --json gave no inbox reading in its health JSON (exit 0)')


def test_every_status_word_including_unknown_is_a_reading():
    assert 'unknown' in standing_agents.WORDS
    for word in standing_agents.WORDS:
        data = {'allocator': {**ALLOCATOR, 'status': word}, 'inbox': {**INBOX, 'status': word}}
        reading = owner(Runner({'status': (0, json.dumps(data), '')})).status()[1]['agents']['inbox']
        assert reading['ok'] is True and reading['exit'] == 0 and reading['status']['status'] == word


def test_a_status_reading_answers_again_for_15_s_and_refresh_reads_again():
    now, runner = [1800000000.0], Runner()
    sa = owner(runner, now)
    first = sa.status()[1]
    assert len(runner.calls) == 1 and first['cacheHit'] is False
    now[0] += 14.9
    again = sa.status()[1]
    assert len(runner.calls) == 1 and again['cacheHit'] is True and again['agents'] == first['agents']
    assert again['servedAt'] == int(now[0] * 1000)
    assert sa.status(refresh=True)[1]['cacheHit'] is False and len(runner.calls) == 2
    now[0] += 15.0
    sa.status()
    assert len(runner.calls) == 3


def test_a_log_window_answers_again_for_10_s_each_window_on_its_own_and_an_unusable_log_is_a_502_never_kept():
    now, runner = [1800000000.0], Runner()
    sa = owner(runner, now)
    code, payload = sa.inbox_log('24h')
    assert code == 200 and payload['ok'] is True and payload['since'] == '24h' and payload['events'] == EVENTS
    assert sa.inbox_log('24h')[1]['cacheHit'] is True and len(runner.calls) == 1
    sa.inbox_log('7d')
    assert len(runner.calls) == 2
    now[0] += 10.0
    sa.inbox_log('24h')
    assert len(runner.calls) == 3
    broken = owner(Runner({'log': (2, '', 'oc.sh inbox_agent log: no such state')}), now)
    code, payload = broken.inbox_log('all')
    assert code == 502 and payload['ok'] is False and 'events' not in payload and payload['since'] == 'all'
    assert payload['error'] == 'oc.sh inbox_agent log --json gave no output (exit 2): oc.sh inbox_agent log: no such state'
    broken.inbox_log('all')
    assert len(broken.runner.calls) == 2  # an unusable log is read again, never kept
    assert owner(Runner({'log': (0, json.dumps({'not': 'a list'}), '')})).inbox_log('24h')[0] == 502
    assert owner(Runner({'log': (0, json.dumps([1, 2]), '')})).inbox_log('24h')[0] == 502


@pytest.mark.parametrize('since', ['1y', '', '24H', None, '0'])
def test_any_other_window_is_refused_before_any_child(since):
    runner = Runner()
    with pytest.raises(standing_agents.StandingError) as refused:
        owner(runner).inbox_log(since)
    assert refused.value.code == 400 and runner.calls == []


def test_identical_reads_in_flight_share_one_child_and_a_gone_page_stops_waiting():
    gate = threading.Event()
    runner = Runner(gate=gate)
    sa = owner(runner)
    replies = []
    threads = [threading.Thread(target=lambda: replies.append(sa.inbox_log('7d'))) for _ in range(3)]
    for t in threads:
        t.start()
    deadline = time.monotonic() + 5
    while len(runner.calls) < 1 and time.monotonic() < deadline:
        time.sleep(0.01)
    assert sa.inbox_log('7d', gone=lambda: True, wait=0.01) is None  # a page gone while waiting gets no answer
    gate.set()
    for t in threads:
        t.join(5)
    assert len(runner.calls) == 1 and len(replies) == 3 and all(r[0] == 200 for r in replies)
    assert sa.inbox_log('7d')[1]['cacheHit'] is True  # the reading finished and was kept for the next ask


def test_a_failing_runner_is_answered_and_never_kept():
    def explode(argv):
        raise OSError('no bash')
    sa = owner(Runner({'log': explode}))
    code, payload = sa.inbox_log('24h')
    assert code == 502 and payload['ok'] is False and 'no bash' in payload['error']
    assert sa.kept == {} and sa.jobs == {}


def test_run_child_answers_and_stops_a_silent_child_with_its_whole_group():
    assert standing_agents.run_child(['bash', '-c', 'echo "{}"; echo warn >&2; exit 3'], REPO, 10) == (3, '{}\n', 'warn\n')
    folder = pathlib.Path(tempfile.mkdtemp(prefix='sa-child-'))
    try:
        pidfile = folder / 'grandchild'
        script = f'sleep 30 & echo $! > {pidfile}; echo partial; wait'
        start = time.monotonic()
        code, out, err = standing_agents.run_child(['bash', '-c', script], REPO, 0.5)
        assert code is None and out == 'partial\n' and 'no answer within' in err and err.endswith(': stopped)')
        assert time.monotonic() - start < 10
        grandchild = int(pidfile.read_text())
        deadline = time.monotonic() + 5

        def alive(pid):
            try:
                os.kill(pid, 0)
            except OSError:
                return False
            try:  # a zombie still answers kill 0: read its state
                return pathlib.Path(f'/proc/{pid}/stat').read_text().split()[2] != 'Z'
            except OSError:
                return False
        while alive(grandchild) and time.monotonic() < deadline:
            time.sleep(0.05)
        assert not alive(grandchild)
    finally:
        for p in folder.iterdir():
            p.unlink()
        folder.rmdir()


# ---------------------------------------------------------------------------------------------- the routes

@pytest.fixture
def pane():
    httpd = ThreadingHTTPServer(('127.0.0.1', 0), server.Handler)
    httpd.standing_agents = owner(Runner())
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    yield httpd
    httpd.shutdown()
    httpd.server_close()
    thread.join()


def request(httpd, path='/api/standing-agents', method='GET', headers=()):
    connection = http.client.HTTPConnection('127.0.0.1', httpd.server_port, timeout=10)
    connection.putrequest(method, path, skip_host=True, skip_accept_encoding=True)
    sent = dict(headers)
    if 'Host' not in sent:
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


def test_status_route_answers_both_readings_unchanged(pane):
    code, headers, payload = request(pane)
    assert code == 200 and headers['Cache-Control'] == 'no-store' and 'Access-Control-Allow-Origin' not in headers
    assert payload['agents']['allocator']['status'] == ALLOCATOR and payload['agents']['inbox']['status'] == INBOX
    assert payload['cacheHit'] is False and request(pane)[2]['cacheHit'] is True
    assert request(pane, '/api/standing-agents?refresh=1')[2]['cacheHit'] is False
    assert len(pane.standing_agents.runner.calls) == 2      # one `standing health --json` per uncached read


def test_log_route_answers_the_events_unchanged_for_each_window(pane):
    code, _, payload = request(pane, '/api/standing-agents/inbox-log?since=7d')
    assert code == 200 and payload['events'] == EVENTS and payload['since'] == '7d'
    assert request(pane, '/api/standing-agents/inbox-log')[2]['since'] == '24h'
    assert request(pane, '/api/standing-agents/inbox-log?since=all&refresh=1')[2]['since'] == 'all'
    assert [c[0][-1] for c in pane.standing_agents.runner.calls] == ['7d', '24h', '0']


def test_routes_refuse_bad_methods_queries_paths_and_preflight(pane):
    for path, method, want in (('/api/standing-agents', 'POST', 405), ('/api/standing-agents/inbox-log', 'DELETE', 405),
                               ('/api/standing-agents?since=7d', 'GET', 400), ('/api/standing-agents?refresh=0', 'GET', 400),
                               ('/api/standing-agents?refresh=1&refresh=1', 'GET', 400), ('/api/standing-agents?x=1', 'GET', 400),
                               ('/api/standing-agents/inbox-log?since=1y', 'GET', 400), ('/api/standing-agents/inbox-log?since', 'GET', 400),
                               ('/api/standing-agents/other', 'GET', 404), ('/api/standing-agents/', 'GET', 404),
                               ('/api/standing-agents', 'OPTIONS', 403), ('/api/standing-agents/inbox-log', 'OPTIONS', 403)):
        code, _, payload = request(pane, path, method)
        assert code == want, (path, method, code, payload)
        assert payload['ok'] is False and payload['error'], payload
    assert pane.standing_agents.runner.calls == []


def test_routes_keep_the_loopback_and_configured_serve_origin_policy(pane, tmp_path):
    for extra in ([('Origin', 'http://foreign.invalid')], [('Sec-Fetch-Site', 'cross-site')], [('Host', 'evil.example')]):
        assert request(pane, headers=extra)[0] == 403, extra
        assert request(pane, '/api/standing-agents/inbox-log', headers=extra)[0] == 403, extra
    assert pane.standing_agents.runner.calls == []
    assert request(pane, headers=[('Origin', f'http://127.0.0.1:{pane.server_port}'), ('Sec-Fetch-Site', 'same-origin')])[0] == 200
    origin, login = 'https://pane.example.ts.net', 'dan@example.test'
    serve = [('Host', 'pane.example.ts.net'), ('Origin', origin), ('Tailscale-User-Login', login)]
    assert request(pane, headers=serve)[0] == 403  # no remote policy configured: refused
    config = tmp_path / 'pane-remote.json'
    config.write_text(json.dumps({'origin': origin, 'login': login}))
    pane.remote_origin_policy = server.load_remote_policy(config)
    assert request(pane, '/api/standing-agents/inbox-log', headers=serve)[0] == 200


def test_log_route_502_carries_a_plain_error(pane):
    pane.standing_agents = owner(Runner({'log': (2, '', 'oc.sh inbox_agent log: refused')}))
    code, _, payload = request(pane, '/api/standing-agents/inbox-log?since=24h')
    assert code == 502 and payload['ok'] is False and 'refused' in payload['error'] and payload['cacheHit'] is False


def test_the_production_owner_reaches_the_dispatch_with_the_real_child_runner():
    assert isinstance(server._standing, standing_agents.StandingAgents)
    assert server._standing.runner is standing_agents.run_child and server._standing.oc_sh == standing_agents.OC_SH
    assert server._standing.cwd == REPO and (REPO / 'scripts' / 'oc.sh').is_file()
