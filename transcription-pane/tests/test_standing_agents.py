"""🎛️ 📥 Standing agents (standing_agents.py) and their routes (GET /api/standing-agents, /api/standing-agents/inbox-log).

No real oc.sh, CLI, host, OpenCode or Workflowy read ever runs: the App Room Hub's health snapshot stands in for the
standing roles, and a runner stands in for the log child, except the cleanup case, which runs a tiny bash script under
the real run_child to prove a silent child is stopped with its whole group.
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
# One Hub health_snapshot reading, in the shape AppRoomHub.health_snapshot publishes: health is Room.health's
# answer envelope (its data.roles carries each role's reading), standing is Room.holder's data per role.
HEALTH = {
    "health": {"data": {"roles": {
        "allocator": {"state": "covering", "overdue_kind": None,
                      "reason": "last wake 2026-11-25 07:00 UTC; next 2026-11-25 08:06 UTC",
                      "holder_exists": True, "resumable_holder": True,
                      "facts": {"last_done_at": 1795590000.0, "next_due_at": 1795593960.0, "due_at": None,
                                "open": None, "unhandled": None, "out": None}},
        "inbox": {"state": "stopped", "overdue_kind": None, "reason": "nobody holds the inbox",
                  "holder_exists": True, "resumable_holder": True,
                  "facts": {"last_done_at": None, "next_due_at": None, "due_at": 1795590960.0,
                            "open": 0, "unhandled": 2, "out": 0}},
    }}},
    "standing": {
        "allocator": {"number": 4, "session": "cc-24c06f08-958c-4225-ae2b-9bc83632d943", "page": "[ap:R7RI2Z]",
                      "backend": "claude", "phase": "running"},
        "inbox": {"data": {"number": None, "session": None, "page": None, "backend": None, "phase": "unknown"}},
    },
    "reaping_queue": {"items_open": 0, "oldest_item_s": None},
    "at": 1800000000.0,
}
ALLOCATOR = {"status": "covering", "session": "cc-24c06f08-958c-4225-ae2b-9bc83632d943", "page": "[ap:R7RI2Z]",
             "title": "Allocator-004", "agent": None,
             "reason": "last wake 2026-11-25 07:00 UTC; next 2026-11-25 08:06 UTC",
             "last_wake_at": "2026-11-25 07:00 UTC", "next_wake_at": "2026-11-25 08:06 UTC", "due_at": None,
             "host": "claude", "open": None, "unhandled": None, "out": None,
             "holder_exists": True, "resumable_holder": True, "backend": "claude", "phase": "running"}
INBOX = {"status": "stopped", "session": None, "page": None, "title": None, "agent": None,
         "reason": "nobody holds the inbox", "last_wake_at": None, "next_wake_at": None,
         "due_at": "2026-11-25 07:16 UTC", "host": None, "open": 0, "unhandled": 2, "out": 0,
         "holder_exists": True, "resumable_holder": True, "backend": None, "phase": "unknown"}
EVENTS = [{"at": 1795590000.5, "event": "in", "n": 1, "sender": "Conductor -001 of [ap:ABC123]", "text": "May I merge?"},
          {"at": 1795590060.0, "event": "held", "n": 1, "summary": "asks to merge", "recommends": "yes", "due": 1795590960.0}]


class Runner:
    """Stands in for run_child: answers the one log child per window, records every argv, cwd and timeout."""

    def __init__(self, answers=None, gate=None):
        self.answers = answers or {}
        self.calls, self.lock, self.gate = [], threading.Lock(), gate

    def __call__(self, argv, cwd, timeout):
        with self.lock:
            self.calls.append((list(argv), str(cwd), timeout))
        if self.gate is not None:
            self.gate.wait(5)
        answer = self.answers.get('log')
        if callable(answer):
            return answer(argv)
        if answer is not None:
            return answer
        return 0, json.dumps(EVENTS), ''


class FakeRoom:
    """Stands in for the Hub's health_snapshot projection: the standing roles' readings, never a child."""

    def __init__(self, readings=None):
        self.readings = readings if readings is not None else {'allocator': ALLOCATOR, 'inbox': INBOX}
        self.calls = []

    def __call__(self, roles):
        self.calls.append(tuple(roles))
        return {name: self.readings[name] for name in (roles or self.readings) if name in self.readings}


def owner(runner=None, now=None, room=None, **kw):
    clock = (lambda: now[0]) if now is not None else (lambda: 1800000000.0)
    return standing_agents.StandingAgents(runner=runner or Runner(), clock=clock, room=room or FakeRoom(), **kw)


def test_status_reads_the_room_reading_once_and_each_log_window_keeps_its_argv():
    runner, room = Runner(), FakeRoom()
    sa = owner(runner, room=room)
    code, payload = sa.status()
    assert code == 200
    assert runner.calls == []             # the status reading is RAM: no oc.sh child at all
    assert room.calls == [('allocator', 'inbox')]   # both roles, one Hub reading
    for window, flag in (('24h', '24h'), ('7d', '7d'), ('all', '0')):
        sa.inbox_log(window)
        assert runner.calls[-1][0] == ['bash', OC_SH, 'inbox_agent', 'log', '--json', '--since', flag]
    assert {c[1] for c in runner.calls} == {str(REPO)} and {c[2] for c in runner.calls} == {standing_agents.CHILD_SECONDS}


def test_status_answers_each_roles_reading_unchanged_with_the_one_read_time():
    code, payload = owner().status()
    assert code == 200 and payload['schemaVersion'] == 1 and list(payload['agents']) == ['allocator', 'inbox']
    assert payload['agents']['allocator'] == {'ok': True, 'readAt': 1800000000000, 'status': ALLOCATOR}
    assert payload['agents']['inbox'] == {'ok': True, 'readAt': 1800000000000, 'status': INBOX}
    assert payload['servedAt'] == 1800000000000 and payload['cacheHit'] is False


def test_room_status_projects_every_declared_role_from_the_hub_health_snapshot():
    assert standing_agents.room_status(('allocator', 'inbox'), snapshot=HEALTH) == {'allocator': ALLOCATOR, 'inbox': INBOX}
    # The declared roles are the file's own list, never a hardcoded pair, unless a caller names them.
    assert set(standing_agents.room_status(snapshot=HEALTH)) == set(standing_agents.standing_roles())


def test_room_status_answers_unknown_for_a_role_the_health_snapshot_omits():
    reading = standing_agents.room_status(('desk',), snapshot=HEALTH)['desk']
    assert reading == {'status': 'unknown', 'session': None, 'page': None, 'title': None, 'agent': None,
                       'reason': None, 'last_wake_at': None, 'next_wake_at': None, 'due_at': None, 'host': None,
                       'open': None, 'unhandled': None, 'out': None, 'holder_exists': None,
                       'resumable_holder': None, 'backend': None, 'phase': None}


def test_every_status_word_including_unknown_is_a_reading():
    assert 'unknown' in standing_agents.WORDS
    for word in standing_agents.WORDS:
        reading = standing_agents.room_status(('allocator', 'inbox'), snapshot={**HEALTH, 'health': {'data': {'roles': {
            'allocator': dict(HEALTH['health']['data']['roles']['allocator'], state=word),
            'inbox': dict(HEALTH['health']['data']['roles']['inbox'], state=word)}}}})
        assert reading['allocator']['status'] == word and reading['inbox']['status'] == word
    # A word this answer does not know is unknown, never a guessed state.
    reading = standing_agents.room_status(('allocator',), snapshot={**HEALTH, 'health': {'data': {'roles': {
        'allocator': dict(HEALTH['health']['data']['roles']['allocator'], state='asleep')}}}})
    assert reading['allocator']['status'] == 'unknown'


def test_a_status_reading_answers_again_for_15_s_and_refresh_reads_again():
    now, room = [1800000000.0], FakeRoom()
    sa = owner(now=now, room=room)
    first = sa.status()[1]
    assert len(room.calls) == 1 and first['cacheHit'] is False
    now[0] += 14.9
    again = sa.status()[1]
    assert len(room.calls) == 1 and again['cacheHit'] is True and again['agents'] == first['agents']
    assert again['servedAt'] == int(now[0] * 1000)
    assert sa.status(refresh=True)[1]['cacheHit'] is False and len(room.calls) == 2
    now[0] += 15.0
    sa.status()
    assert len(room.calls) == 3


def test_a_failing_room_is_a_502_status_answer_and_never_kept():
    class Down:
        def __call__(self, roles):
            raise RuntimeError('the Hub has no ready snapshot')
    sa = owner(room=Down())
    code, payload = sa.status()
    assert code == 502 and payload['ok'] is False and 'no ready snapshot' in payload['error']
    assert sa.kept == {} and sa.jobs == {}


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
    assert pane.standing_agents.runner.calls == []          # the status reading never runs an oc.sh child
    assert len(pane.standing_agents.room.calls) == 2        # one Hub health reading per uncached read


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
    assert pane.standing_agents.runner.calls == [] and pane.standing_agents.room.calls == []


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
    assert server._standing.room is standing_agents.room_status   # the Hub's health snapshot, never a status child
    assert server._standing.cwd == REPO and (REPO / 'scripts' / 'oc.sh').is_file()
