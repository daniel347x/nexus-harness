"""💥 Boom's bridge (boom_bridge.py) and its route (POST /api/boom): fake children and U56-Boom-v1 envelopes only.

No real oc.sh, CLI, Workflowy, provider or model is ever run: a runner stands in for the child, except the cleanup case,
which runs a tiny bash script under the real run_child to prove the process group is killed and reaped.
"""
import scratch_settings  # noqa: F401  (a scratch Library before any pane import)
import copy
import http.client
import json
import os
import pathlib
import re
import sys
import tempfile
import threading
import time
from http.server import ThreadingHTTPServer

import pytest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
import boom_bridge  # noqa: E402
import server  # noqa: E402

ENVELOPES = json.loads((pathlib.Path(__file__).resolve().parent / 'fixtures' / 'boom' / 'envelopes.json').read_text(encoding='utf-8'))
OC_SH = str(boom_bridge.OC_SH)
REPO = boom_bridge.REPO


def env(name, **change):
    out = copy.deepcopy(ENVELOPES[name])
    out.update(change)
    return out


class Clock:
    def __init__(self, t=1800000000.0):
        self.t = t

    def __call__(self):
        return self.t


class Runner:
    """Records every child (argv, cwd); answers from a list of (code, stdout, stderr), or a function of argv.
    Ask-mode children pass the question as a third argument; the fixture records it nowhere but accepts it."""
    def __init__(self, replies=None, gate=None):
        self.calls, self.replies, self.gate = [], list(replies or []), gate

    def __call__(self, argv, cwd, text=None):
        self.calls.append((list(argv), str(cwd)))
        if self.gate:
            self.gate(argv)
        reply = self.replies.pop(0) if self.replies else (0, json.dumps(ENVELOPES['list']), '')
        return reply(argv) if callable(reply) else reply


def inline(work):
    work()


def bridge(runner, clock=None, activity=None, start=inline):
    return boom_bridge.BoomBridge(runner=runner, clock=clock or Clock(), activity=activity, start=start)


# ---------------------------------------------------------------------------------------------- the owner

def test_fixed_argv_and_cwd_for_list_all_since_and_program():
    runner = Runner([(0, json.dumps(ENVELOPES['list']), '')] * 4 + [(0, json.dumps(ENVELOPES['programReady']), '')])
    b = bridge(runner)
    assert b.answer({'schemaVersion': 1, 'mode': 'list', 'since': '48h', 'all': False, 'refresh': False})[0] == 200
    b.answer({'schemaVersion': 1, 'mode': 'list'})
    b.answer({'schemaVersion': 1, 'mode': 'list', 'all': True})
    b.answer({'schemaVersion': 1, 'mode': 'list', 'since': '6H', 'all': True, 'refresh': True})
    b.answer({'schemaVersion': 1, 'mode': 'program', 'handle': ' [ap:abc123] ', 'refresh': False})
    assert [c[0] for c in runner.calls] == [
        ['bash', OC_SH, 'view', '--json'], ['bash', OC_SH, 'view', '--json'], ['bash', OC_SH, 'view', '--json', '--all'],
        ['bash', OC_SH, 'view', '--json', '--since', '6h', '--all'], ['bash', OC_SH, 'view', '--json', '-v', '[ap:ABC123]']]
    assert {c[1] for c in runner.calls} == {str(REPO)} and OC_SH == str(REPO / 'scripts' / 'oc.sh')


@pytest.mark.parametrize('body', [
    None, [], {}, {'schemaVersion': True, 'mode': 'list'}, {'schemaVersion': 2, 'mode': 'list'}, {'schemaVersion': 1, 'mode': 'sessions'},
    {'schemaVersion': 1, 'mode': 'list', 'argv': ['--records']}, {'schemaVersion': 1, 'mode': 'list', 'since': '48h; rm -rf'},
    {'schemaVersion': 1, 'mode': 'list', 'since': '--all'}, {'schemaVersion': 1, 'mode': 'list', 'all': 'yes'},
    {'schemaVersion': 1, 'mode': 'list', 'refresh': 1}, {'schemaVersion': 1, 'mode': 'list', 'model': 'claude-opus-5-5'},
    {'schemaVersion': 1, 'mode': 'program'}, {'schemaVersion': 1, 'mode': 'program', 'handle': 'ABC123'},
    {'schemaVersion': 1, 'mode': 'program', 'handle': '[ap:ABC12]'}, {'schemaVersion': 1, 'mode': 'program', 'handle': '[ap:ABC123] --all'},
    {'schemaVersion': 1, 'mode': 'program', 'handle': '[ap:ABC123]', 'all': True},
    {'schemaVersion': 1, 'mode': 'program', 'handle': '[ap:ABC123]', 'summaryModel': 'x'}])
def test_bad_bodies_are_refused_before_any_child(body):
    runner = Runner()
    with pytest.raises(boom_bridge.BoomError) as caught:
        bridge(runner).answer(body)
    assert caught.value.code == 400 and runner.calls == []


def test_program_payload_is_reused_for_600_s_then_collected_again_and_refresh_skips_reuse():
    clock = Clock()
    first, second, third = env('programReady'), env('programReady', asOf=1800000500000), env('programReady', asOf=1800000700000)
    runner = Runner([(0, json.dumps(first), ''), (0, json.dumps(second), ''), (0, json.dumps(third), '')])
    b = bridge(runner, clock)
    ask = lambda refresh=False: b.answer({'schemaVersion': 1, 'mode': 'program', 'handle': '[ap:ABC123]', 'refresh': refresh})
    code, one = ask()
    assert code == 200 and one['cacheHit'] is False and one['servedAt'] == 1800000000000 and len(runner.calls) == 1
    assert {k: v for k, v in one.items() if k not in ('servedAt', 'cacheHit')} == first  # the envelope, unchanged
    clock.t += 599
    code, again = ask()
    assert again['cacheHit'] is True and again['asOf'] == first['asOf'] and len(runner.calls) == 1
    assert again['entries'][0]['detail']['summary']['at'] == 1799999700000 and again['servedAt'] == 1800000599000
    code, fresh = ask(refresh=True)  # explicit refresh: a new child, a new snapshot; the old summary.at survives in it
    assert fresh['cacheHit'] is False and fresh['asOf'] == 1800000500000 and len(runner.calls) == 2
    assert fresh['entries'][0]['detail']['summary']['at'] == 1799999700000 and fresh['entries'][0]['detail']['summary']['cached'] is True
    clock.t += 300
    assert ask()[1]['asOf'] == 1800000500000 and len(runner.calls) == 2  # the refreshed payload is what is kept
    clock.t += 300  # 600 s after the refresh: expired, collected again
    assert ask()[1]['asOf'] == 1800000700000 and len(runner.calls) == 3


def test_the_list_is_never_reused_and_lists_never_run_verbose():
    runner = Runner()
    b = bridge(runner)
    for _ in range(3):
        assert b.answer({'schemaVersion': 1, 'mode': 'list'})[1]['cacheHit'] is False
    assert len(runner.calls) == 3 and all('-v' not in c[0] for c in runner.calls)


def test_unusable_children_are_a_plain_502_never_an_empty_list_and_are_never_kept():
    cases = [(2, '', 'view: error: unrecognized arguments: --json'), (0, 'NOW · active in the last 48h · 1 running', ''),
             (0, json.dumps({'schemaVersion': 2, 'mode': 'program', 'status': 'ok', 'entries': []}), ''),
             (0, json.dumps(env('list')), ''),  # a list where a program was asked
             (1, json.dumps(env('programReady'))[:-9], 'Traceback: boom'),
             (0, json.dumps(env('programReady')) + '\nwake: oc_seat.sh wait', '')]
    for case in cases:
        runner = Runner([case, (0, json.dumps(ENVELOPES['programReady']), '')])
        b = bridge(runner)
        code, payload = b.answer({'schemaVersion': 1, 'mode': 'program', 'handle': '[ap:ABC123]'})
        assert code == 502, case
        assert payload['status'] == 'error' and payload['mode'] == 'program' and payload['cacheHit'] is False and 'entries' not in payload
        assert f'(exit {case[0]})' in payload['error']
        assert b.answer({'schemaVersion': 1, 'mode': 'program', 'handle': '[ap:ABC123]'})[0] == 200 and len(runner.calls) == 2
    assert 'unrecognized arguments: --json' in bridge(Runner([cases[0]])).answer({'schemaVersion': 1, 'mode': 'list'})[1]['error']


def test_exit_2_partial_is_data_and_a_cli_status_error_is_a_502_with_its_envelope():
    partial = env('listPartial')
    code, payload = bridge(Runner([(2, json.dumps(partial), 'claude host: connection refused')])).answer({'schemaVersion': 1, 'mode': 'list'})
    assert code == 200 and payload['status'] == 'partial' and payload['sourceStatus']['claude'] == 'unavailable'
    failed = env('list', status='error', entries=[], error='no usable view: both sources unavailable')
    code, payload = bridge(Runner([(2, json.dumps(failed), '')])).answer({'schemaVersion': 1, 'mode': 'list'})
    assert code == 502 and payload['error'] == 'no usable view: both sources unavailable'
    # A usable partial program view is kept like an ok one; an unavailable summary does not make it unusable.
    runner = Runner([(2, json.dumps(env('programUnavailable', status='partial')), '')])
    b = bridge(runner)
    assert b.answer({'schemaVersion': 1, 'mode': 'program', 'handle': '[ap:ABC123]'})[1]['entries'][0]['detail']['summary']['status'] == 'unavailable'
    assert b.answer({'schemaVersion': 1, 'mode': 'program', 'handle': '[ap:ABC123]'})[1]['cacheHit'] is True and len(runner.calls) == 1


def test_a_failed_refresh_keeps_the_last_good_payload_for_the_next_ask():
    clock = Clock()
    runner = Runner([(0, json.dumps(ENVELOPES['programReady']), ''), (2, '', 'boom')])
    b = bridge(runner, clock)
    ask = lambda refresh=False: b.answer({'schemaVersion': 1, 'mode': 'program', 'handle': '[ap:ABC123]', 'refresh': refresh})
    assert ask()[0] == 200
    assert ask(refresh=True)[0] == 502
    code, kept = ask()
    assert code == 200 and kept['cacheHit'] is True and kept['asOf'] == ENVELOPES['programReady']['asOf'] and len(runner.calls) == 2


def test_identical_requests_share_one_child_and_unrelated_programs_never_wait():
    release = {'[ap:ABC123]': threading.Event(), '[ap:RUN001]': threading.Event()}
    started = []

    def gate(argv):
        started.append(argv[-1])
        release[argv[-1]].wait(5)

    def reply(argv):
        return 0, json.dumps(ENVELOPES['programReady'] if argv[-1] == '[ap:ABC123]' else ENVELOPES['programOther']), ''
    runner = Runner([reply] * 4, gate=gate)
    b = boom_bridge.BoomBridge(runner=runner, clock=Clock())
    out = {}

    def ask(name, handle, refresh=False):
        out[name] = b.answer({'schemaVersion': 1, 'mode': 'program', 'handle': handle, 'refresh': refresh}, wait=0.01)
    threads = [threading.Thread(target=ask, args=('a1', '[ap:ABC123]')), threading.Thread(target=ask, args=('a2', '[ap:ABC123]', True))]
    threads[0].start()
    deadline = time.monotonic() + 5
    while not started and time.monotonic() < deadline:
        time.sleep(0.01)
    threads[1].start()  # a refresh joins the child already collecting
    other = threading.Thread(target=ask, args=('b', '[ap:RUN001]'))
    other.start()
    while len(started) < 2 and time.monotonic() < deadline:
        time.sleep(0.01)
    assert sorted(started) == ['[ap:ABC123]', '[ap:RUN001]'], 'B started while A was still running'
    release['[ap:RUN001]'].set()
    other.join(5)
    assert out['b'][0] == 200 and 'a1' not in out and 'a2' not in out, 'B answered while A still waits'
    release['[ap:ABC123]'].set()
    for t in threads:
        t.join(5)
    assert out['a1'][0] == out['a2'][0] == 200 and out['a1'][1]['asOf'] == out['a2'][1]['asOf'] and len(runner.calls) == 2
    assert b.jobs == {}


def test_a_gone_page_stops_waiting_while_its_child_finishes_and_keeps_the_payload():
    release = threading.Event()
    runner = Runner([(0, json.dumps(ENVELOPES['programReady']), '')], gate=lambda argv: release.wait(5))
    b = boom_bridge.BoomBridge(runner=runner, clock=Clock())
    assert b.answer({'schemaVersion': 1, 'mode': 'program', 'handle': '[ap:ABC123]'}, gone=lambda: True, wait=0.01) is None
    release.set()
    deadline = time.monotonic() + 5
    while b.jobs and time.monotonic() < deadline:
        time.sleep(0.01)
    code, kept = b.answer({'schemaVersion': 1, 'mode': 'program', 'handle': '[ap:ABC123]'})
    assert code == 200 and kept['cacheHit'] is True and len(runner.calls) == 1


def test_a_running_child_holds_the_quiet_restart():
    activity = server.PaneActivity()
    seen = []
    runner = Runner([(0, json.dumps(ENVELOPES['list']), '')], gate=lambda argv: seen.append(activity.snapshot()))
    bridge(runner, activity=activity).answer({'schemaVersion': 1, 'mode': 'list'})
    assert seen == [{'quiet': False, 'busy': ['/api/boom request in flight']}] and activity.snapshot() == {'quiet': True, 'busy': []}

    def boom(argv, cwd):
        raise OSError('bash missing')
    code, payload = bridge(boom, activity=activity).answer({'schemaVersion': 1, 'mode': 'list'})
    assert code == 502 and 'bash missing' in payload['error'] and activity.snapshot()['quiet'] is True


def test_run_child_drains_and_reaps_and_kills_its_group_on_an_exception(monkeypatch):
    with tempfile.TemporaryDirectory(dir='/tmp') as tmp:
        ok = pathlib.Path(tmp, 'ok.sh')
        ok.write_text('echo "{\\"x\\": 1}"; echo warn >&2; exit 2\n')
        code, out, err = boom_bridge.run_child(['bash', str(ok)], tmp)
        assert (code, out.strip(), err.strip()) == (2, '{"x": 1}', 'warn')
        slow = pathlib.Path(tmp, 'slow.sh')
        pids = pathlib.Path(tmp, 'pids')
        slow.write_text(f'sleep 60 & echo $$ $! > {pids}; wait\n')
        real = boom_bridge.subprocess.Popen

        class Exploding(real):
            def communicate(self, *a, **k):
                deadline = time.monotonic() + 5
                while not pids.exists() or not pids.read_text().strip():
                    if time.monotonic() > deadline:
                        break
                    time.sleep(0.02)
                raise RuntimeError('drain failed')
        monkeypatch.setattr(boom_bridge.subprocess, 'Popen', Exploding)
        with pytest.raises(RuntimeError):
            boom_bridge.run_child(['bash', str(slow)], tmp)
        parent, grandchild = map(int, pids.read_text().split())

        def alive(pid):
            try:
                with open(f'/proc/{pid}/stat') as f:
                    return f.read().split(')')[-1].split()[0] != 'Z'
            except FileNotFoundError:
                return False
        deadline = time.monotonic() + 5
        while (alive(parent) or alive(grandchild)) and time.monotonic() < deadline:
            time.sleep(0.05)
        assert not alive(parent) and not alive(grandchild)


# ---------------------------------------------------------------------------------------------- the route

@pytest.fixture
def pane():
    httpd = ThreadingHTTPServer(('127.0.0.1', 0), server.Handler)
    by_mode = lambda argv: (0, json.dumps(ENVELOPES['programReady' if '-v' in argv else 'list']), '')
    httpd.boom = bridge(Runner([by_mode] * 20))
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    yield httpd
    httpd.shutdown()
    httpd.server_close()
    thread.join()


def request(httpd, data=None, method='POST', headers=(), path='/api/boom', raw=None):
    connection = http.client.HTTPConnection('127.0.0.1', httpd.server_port, timeout=10)
    body = raw if raw is not None else (json.dumps(data).encode() if data is not None else None)
    connection.putrequest(method, path, skip_host=True, skip_accept_encoding=True)
    sent = dict(headers)
    if 'Host' not in sent:
        connection.putheader('Host', f'127.0.0.1:{httpd.server_port}')
    for key, value in headers:
        connection.putheader(key, value)
    if body is not None:
        if 'Content-Type' not in sent:
            connection.putheader('Content-Type', 'application/json')
        connection.putheader('Content-Length', str(len(body)))
    connection.endheaders(body)
    response = connection.getresponse()
    raw_reply = response.read()
    code, reply_headers = response.status, dict(response.getheaders())
    connection.close()
    try:
        return code, reply_headers, json.loads(raw_reply)
    except ValueError:
        return code, reply_headers, raw_reply


def test_route_answers_the_envelope_with_served_at_and_cache_hit(pane):
    code, headers, payload = request(pane, {'schemaVersion': 1, 'mode': 'program', 'handle': '[ap:ABC123]', 'refresh': False})
    assert code == 200 and headers['Cache-Control'] == 'no-store' and 'Access-Control-Allow-Origin' not in headers
    assert payload['cacheHit'] is False and payload['servedAt'] == 1800000000000
    assert {k: v for k, v in payload.items() if k not in ('servedAt', 'cacheHit')} == ENVELOPES['programReady']
    assert request(pane, {'schemaVersion': 1, 'mode': 'program', 'handle': '[ap:ABC123]'})[2]['cacheHit'] is True
    assert request(pane, {'schemaVersion': 1, 'mode': 'list', 'since': '48h', 'all': False, 'refresh': False})[2]['mode'] == 'list'
    assert [c[0][-1] for c in pane.boom.runner.calls] == ['[ap:ABC123]', '--json']


def test_route_refuses_bad_methods_types_queries_bodies_and_preflight(pane, monkeypatch):
    monkeypatch.setattr(boom_bridge, 'BODY_LIMIT', 4096)  # exercise the route's bound without an 8 MiB fixture
    good = {'schemaVersion': 1, 'mode': 'list'}
    assert request(pane, method='GET', data=None)[0] == 405
    assert request(pane, good, headers=[('Content-Type', 'text/plain')])[0] == 403
    assert request(pane, good, path='/api/boom?mode=list')[0] == 403
    assert request(pane, raw=b'{"schemaVersion":1,"mode":')[0] == 400
    assert request(pane, raw=b'{"schemaVersion":1,"mode":"list","pad":"' + b'x' * 5000 + b'"}')[0] == 413
    code, _, payload = request(pane, {'schemaVersion': 1, 'mode': 'program', 'handle': 'rm -rf /'})
    assert code == 400 and payload == {'schemaVersion': 1, 'status': 'error', 'error': 'a Boom program handle is [ap:CORE]'}
    assert request(pane, method='OPTIONS', data=None)[0] == 403
    assert pane.boom.runner.calls == []


def test_route_keeps_the_loopback_and_configured_serve_origin_policy(pane, tmp_path):
    good = {'schemaVersion': 1, 'mode': 'list'}
    for extra in ([('Origin', 'http://foreign.invalid')], [('Sec-Fetch-Site', 'cross-site')], [('Host', 'evil.example')],
                  [('Origin', 'http://localhost:1')]):
        assert request(pane, good, headers=extra)[0] == 403, extra
    assert request(pane, good, headers=[('Origin', f'http://127.0.0.1:{pane.server_port}'), ('Sec-Fetch-Site', 'same-origin')])[0] == 200
    origin, login = 'https://pane.example.ts.net', 'dan@example.test'
    serve = [('Host', 'pane.example.ts.net'), ('Origin', origin), ('Tailscale-User-Login', login)]
    assert request(pane, good, headers=serve)[0] == 403  # no remote policy configured: refused
    config = tmp_path / 'pane-remote.json'
    config.write_text(json.dumps({'origin': origin, 'login': login}))
    pane.remote_origin_policy = server.load_remote_policy(config)
    calls = len(pane.boom.runner.calls)
    assert request(pane, good, headers=serve)[0] == 200
    for wrong in ([('Host', 'pane.example.ts.net'), ('Origin', origin), ('Tailscale-User-Login', 'someone@else.test')],
                  [('Host', 'pane.example.ts.net'), ('Origin', 'https://other.example'), ('Tailscale-User-Login', login)],
                  serve + [('Sec-Fetch-Site', 'cross-site')]):
        assert request(pane, good, headers=wrong)[0] == 403
    assert len(pane.boom.runner.calls) == calls + 1


def test_route_502_carries_a_plain_error_envelope(pane):
    pane.boom = bridge(Runner([(2, '', 'view: error: unrecognized arguments: --json')]))
    code, _, payload = request(pane, {'schemaVersion': 1, 'mode': 'list'})
    assert code == 502 and payload['status'] == 'error' and 'unrecognized arguments' in payload['error'] and payload['cacheHit'] is False


def test_the_production_bridge_reaches_the_dispatch_and_is_counted_in_the_one_activity():
    assert isinstance(server._boom, boom_bridge.BoomBridge) and server._boom.activity is server._activity
    assert server._boom.oc_sh == boom_bridge.OC_SH and server._boom.runner is boom_bridge.run_child


def program_update(state, run='abc123', error=None, handle='[ap:ABC123]'):
    data = env('programReady')
    data['entries'][0]['handle'] = handle
    data['entries'][0]['detail']['summary']['update'] = {'state': state, 'runId': run, 'error': error}
    return data


def test_question_history_uses_the_cli_array_and_whole_scoped_answer_without_reuse():
    record = {'v': 1, 'runId': 'abc123-2', 'program': 'root-uuid', 'question': 'What changed?',
              'answeredAt': 1800000000, 'answer': '\n'.join(f'Whole line {n} 😀' for n in range(700)), 'nodes': []}
    runner = Runner([(0, json.dumps([{k: v for k, v in record.items() if k != 'answer'}]), ''),
                     (0, json.dumps(record), ''), (0, '[]', '')])
    b = bridge(runner)
    questions = {'schemaVersion': 1, 'mode': 'questions', 'handle': '[ap:ABC123]'}
    assert b.answer(questions)[1]['questions'][0]['runId'] == 'abc123-2'
    answer = b.answer({'schemaVersion': 1, 'mode': 'answer', 'handle': '[ap:ABC123]', 'run': 'abc123-2'})[1]
    assert answer['record'] == record
    assert b.answer(questions)[1]['questions'] == [] and b.kept == {}
    assert [call[0][2:] for call in runner.calls] == [
        ['view', '[ap:ABC123]', '--asked', '--limit', '0', '--json'],
        ['view', '[ap:ABC123]', '--answer', 'abc123-2', '--json'],
        ['view', '[ap:ABC123]', '--asked', '--limit', '0', '--json']]


def test_ask_is_asynchronous_pipes_exact_question_and_polls_the_same_cli_run_without_resending():
    work, calls = [], []
    replies = [program_update('launching'), program_update('summarizing'), program_update('ready')]

    def run(argv, cwd, text=None):
        calls.append((argv, text))
        return 0, json.dumps(replies.pop(0)), ''
    b = bridge(run, start=work.append)
    body = {'schemaVersion': 1, 'mode': 'ask', 'handle': '[ap:ABC123]', 'question': 'A long question\nwith “quotes” 😀\n', 'operationId': 'op-1'}
    poll = {'schemaVersion': 1, 'mode': 'operation', 'handle': '[ap:ABC123]', 'operationId': 'op-1'}
    assert b.answer(body)[0] == 202 and not calls and len(work) == 1
    assert b.answer(body)[1]['state'] == 'running' and len(work) == 1
    work.pop(0)()
    assert calls[0][1] == body['question']
    assert calls[0][0][2:] == ['view', '--json', '-v', '[ap:ABC123]', '--hint-file', '-']
    assert b.answer(poll)[1]['state'] == 'running' and len(work) == 1
    work.pop(0)()
    assert calls[1] == ([*b.argv(['view', '--json', '--wait-on', 'abc123', '--wait', '0'])], None)
    assert b.answer(poll)[1]['state'] == 'running'
    work.pop(0)()
    done = b.answer(poll)[1]
    assert done['state'] == 'done' and done['result']['code'] == 200
    assert len(calls) == 3 and sum('--hint-file' in call[0] for call in calls) == 1
    with pytest.raises(boom_bridge.BoomError):
        b.answer({**body, 'question': 'Different words on the same id'})


def test_rebuild_is_deliberate_and_failure_is_read_from_update_not_exit_or_standin_status():
    runner = Runner([(0, json.dumps(ENVELOPES['programReady']), ''),
                     (0, json.dumps(program_update('failed', error='Gatherer could not start')), '')])
    b = bridge(runner)
    b.answer({'schemaVersion': 1, 'mode': 'program', 'handle': '[ap:ABC123]'})
    assert b.kept
    body = {'schemaVersion': 1, 'mode': 'rebuild', 'handle': '[ap:ABC123]', 'operationId': 'op-rebuild'}
    assert b.answer(body)[0] == 202 and b.kept == {}
    assert runner.calls[-1][0][2:] == ['view', '--json', '-v', '[ap:ABC123]', '--refresh']
    done = b.answer({**body, 'mode': 'operation'})[1]
    assert done['state'] == 'done' and done['result']['code'] == 502
    assert done['result']['data']['error'] == 'Gatherer could not start'


def test_company_flag_uses_cli_identity_rule_only_on_build_modes():
    calls = []
    def run(argv, cwd, text=None):
        calls.append(argv)
        if '--asked' in argv:
            return 0, '[]', ''
        if '--answer' in argv:
            return 0, json.dumps({'answer': 'Stored text'}), ''
        return 0, json.dumps(program_update('ready', handle='[ap:SWSMP1]')), ''
    b = bridge(run)
    for mode in ('program', 'rebuild', 'ask'):
        body = {'schemaVersion': 1, 'mode': mode, 'handle': '[ap:swsmp1]'}
        if mode != 'program':
            body['operationId'] = 'company-' + mode
        if mode == 'ask':
            body['question'] = 'What is next?'
        b.answer(body)
        assert calls[-1][-1] == '--no-chinese'
    for mode in ('questions', 'answer'):
        body = {'schemaVersion': 1, 'mode': mode, 'handle': '[ap:SWSMP1]'}
        if mode == 'answer':
            body['run'] = 'abc123'
        b.answer(body)
        assert '--no-chinese' not in calls[-1]


@pytest.mark.parametrize('body', [
    {'mode': 'ask', 'operationId': 'op', 'question': '   '},
    {'mode': 'ask', 'operationId': 'op', 'question': ''},
    {'mode': 'ask', 'question': 'No request id'},
    {'mode': 'ask', 'operationId': 'op', 'question': 'Q', 'answerAgent': 123},
    {'mode': 'ask', 'operationId': 'op', 'question': 'Q', 'researchAgent': ['quick-alpha-xhigh']},
    {'mode': 'answer', 'run': '../other'},
    {'mode': 'answer', 'run': '--refresh'},
    {'mode': 'questions', 'noChinese': True},
])
def test_bad_question_requests_never_become_a_standing_account(body):
    runner = Runner()
    with pytest.raises(boom_bridge.BoomError):
        bridge(runner).answer({'schemaVersion': 1, 'handle': '[ap:ABC123]', **body})
    assert not runner.calls


def test_run_child_passes_unicode_stdin_without_shell_interpolation(tmp_path):
    script = tmp_path / 'echo-input.sh'
    script.write_text('cat\n')
    text = 'A question with $HOME, "quotes", and 😀\n'
    assert boom_bridge.run_child(['bash', str(script)], tmp_path, text) == (0, text, '')


def test_question_routes_share_the_existing_origin_guard_and_async_receipt(pane):
    pane.boom = bridge(lambda argv, cwd, text=None: (0, json.dumps(program_update('ready')), ''))
    body = {'schemaVersion': 1, 'mode': 'ask', 'handle': '[ap:ABC123]', 'operationId': 'http-question', 'question': 'What changed?'}
    assert request(pane, body, headers=[('Origin', 'http://foreign.invalid')])[0] == 403
    assert request(pane, body)[0] == 202
    poll = {k: v for k, v in body.items() if k != 'question'}
    poll['mode'] = 'operation'
    code, _, data = request(pane, poll)
    assert code == 200 and data['state'] == 'done' and data['result']['code'] == 200


# ---------------------------------------------------------------------------------------------- the cast (leg 2)

AGENTS = {
    # The CLI's own defaults, so a resolved Default is runnable inside the fake folder.
    'quick-opus55-xhigh': ("'[QUICK WORKER · CLAUDE CODE] Opus 5.5 xhigh.'", 'anthropic/claude-opus-5-5#xhigh'),
    'quick-grok47sub-xhigh': ("'[QUICK WORKER] Grok 4.7 sub xhigh.'", 'xai/grok-4.7#xhigh'),
    # Ordinary permitted agents, Chinese-provider flagged and unflagged.
    'quick-alpha-xhigh': ("'[QUICK WORKER] Alpha xhigh.'", 'anthropic/claude-opus-5-5#xhigh'),
    'quick-grok-xhigh': ("'[QUICK WORKER] Grok direct xhigh.'", 'xai/grok-4.7#xhigh'),
    'quick-beta-max': ("'[QUICK WORKER] Beta on GLM, max.'", 'zai-coding-plan/glm-5.3#max'),
    'quick-glm53-openrouter-flashx': ("'[QUICK WORKER] GLM flashx on OpenRouter.'", 'openrouter/z-ai/glm-5.3-flashx'),
    # The retired alias (its own description pointer), kept installed.
    'quick-glm53-flashx': ("'retired: use quick-glm53-openrouter-flashx. Kept so existing prompts that name this file still launch.'",
                           'openrouter/z-ai/glm-5.3-flashx'),
    # The installed GPT-6.2 aliases and their permitted twins.
    'quick-sol62-xhigh': ('"[NOT FOR USE: Dan, Manager-Session-330: GPT-6.2 excluded for every role, period.] Sol 6.2 xhigh. Use quick-sol61-xhigh instead."',
                          'openai/gpt-6.2-sol#xhigh'),
    'quick-sol62-fast-high': ('"[NOT FOR USE: Dan, Manager-Session-330: GPT-6.2 excluded.] Sol 6.2 fast high. Use quick-sol61-fast-high instead."',
                              'openai/gpt-6.2-sol-fast#high'),
    'quick-astra62-high': ('"[NOT FOR USE: Dan, Manager-Session-330: GPT-6.2 excluded.] Astra 6.2 high. Use quick-astra-high instead."',
                           'openrouter/openai/gpt-6.2-astra#high'),
    'quick-sol61-xhigh': ("'[QUICK WORKER] Sol 6.1 xhigh.'", 'openai/gpt-6.1-sol#xhigh'),
    'quick-sol61-fast-high': ("'[QUICK WORKER] Sol 6.1 fast high.'", 'openai/gpt-6.1-sol-fast#high'),
    'quick-astra-high': ("'[QUICK WORKER] GPT-6 Astra high.'", 'openai/gpt-6-astra#high'),
}


def fake_agents(monkeypatch, tmp_path):
    """Point the CLI's own registry functions (oc_seat.REPO and everything that reads it) at a fake agents folder."""
    root = tmp_path / 'agents' / 'agent'
    root.mkdir(parents=True)
    template = '---\ndescription: {description}\nmode: subagent\nmodel: {model}\npermissions: []\n---\n\nBody.\n'
    for name, (description, model) in AGENTS.items():
        (root / f'{name}.md').write_text(template.format(description=description, model=model), encoding='utf-8')
    monkeypatch.setattr('oc_seat.REPO', tmp_path)
    return root


def clean_cast_env(monkeypatch):
    for name in ('OC_VIEW_ANSWER_AGENT', 'OC_VIEW_RESEARCH_AGENT', 'OC_VIEW_NO_CHINESE'):
        monkeypatch.delenv(name, raising=False)


def loud_runner():
    def run(argv, cwd, text=None):
        raise AssertionError('the cast starts no child: ' + ' '.join(argv))
    return run


def test_cast_lists_permitted_entries_and_environment_aware_defaults(monkeypatch, tmp_path):
    fake_agents(monkeypatch, tmp_path)
    clean_cast_env(monkeypatch)
    b = bridge(Runner())
    code, payload = b.answer({'schemaVersion': 1, 'mode': 'cast', 'handle': ' [ap:abc123] '})
    assert code == 200 and payload['handle'] == '[ap:ABC123]' and payload['companyFacing'] is False
    by_agent = {row['agent']: row for row in payload['entries']}
    assert not {'quick-sol62-xhigh', 'quick-sol62-fast-high', 'quick-astra62-high', 'quick-glm53-flashx'} & set(by_agent)
    assert {'quick-opus55-xhigh', 'quick-grok47sub-xhigh', 'quick-alpha-xhigh', 'quick-grok-xhigh',
            'quick-beta-max', 'quick-glm53-openrouter-flashx', 'quick-sol61-xhigh', 'quick-sol61-fast-high',
            'quick-astra-high'} <= set(by_agent)
    assert by_agent['quick-alpha-xhigh'] == {'agent': 'quick-alpha-xhigh', 'model': 'anthropic/claude-opus-5-5',
                                             'level': 'xhigh', 'nonChinese': True}
    assert by_agent['quick-beta-max']['nonChinese'] is False and by_agent['quick-beta-max']['level'] == 'max'
    assert b.kept == {} and b.answer({'schemaVersion': 1, 'mode': 'cast', 'handle': '[ap:ABC123]'})[0] == 200
    answerer, gatherer = payload['defaults']['answerer'], payload['defaults']['gatherer']
    assert answerer == {'agent': 'quick-opus55-xhigh', 'model': 'anthropic/claude-opus-5-5', 'level': 'xhigh',
                        'nonChinese': True, 'runnable': True, 'reason': None}
    assert gatherer['agent'] == 'quick-grok47sub-xhigh' and gatherer['runnable'] is True and gatherer['reason'] is None


def test_cast_defaults_follow_the_crunch_file_and_keep_the_company_facing_rule(monkeypatch, tmp_path):
    """config/claude-crunch.json's seats (Dan's Claude-less days) are each role's default when no environment override
    names one; a company-facing program is offered no Chinese-provider crunch seat, and the environment still wins."""
    import claude_crunch
    fake_agents(monkeypatch, tmp_path)
    clean_cast_env(monkeypatch)
    monkeypatch.setattr(claude_crunch, '_read', lambda: {'seat_ladders': {
        'boom_answerers': {'preferred': ['sol61-xhigh']}, 'boom_gatherers': {'preferred': ['beta-max']}}})
    payload = bridge(loud_runner()).answer({'schemaVersion': 1, 'mode': 'cast', 'handle': '[ap:ABC123]'})[1]
    answerer, gatherer = payload['defaults']['answerer'], payload['defaults']['gatherer']
    assert answerer['agent'] == 'quick-sol61-xhigh' and answerer['runnable'] is True and answerer['nonChinese'] is True
    assert gatherer['agent'] == 'quick-beta-max' and gatherer['runnable'] is True
    company = bridge(loud_runner()).answer({'schemaVersion': 1, 'mode': 'cast', 'handle': '[ap:swsmp1]'})[1]
    assert company['defaults']['answerer']['agent'] == 'quick-sol61-xhigh'      # Sol is allow-listed
    assert company['defaults']['gatherer']['agent'] == 'quick-grok47sub-xhigh'  # the page's own company order
    monkeypatch.setenv('OC_VIEW_ANSWER_AGENT', 'quick-alpha-xhigh')
    again = bridge(loud_runner()).answer({'schemaVersion': 1, 'mode': 'cast', 'handle': '[ap:ABC123]'})[1]
    assert again['defaults']['answerer']['agent'] == 'quick-alpha-xhigh'


def test_cast_for_a_company_facing_program_offers_no_chinese_entry(monkeypatch, tmp_path):
    fake_agents(monkeypatch, tmp_path)
    clean_cast_env(monkeypatch)
    payload = bridge(loud_runner()).answer({'schemaVersion': 1, 'mode': 'cast', 'handle': '[ap:swsmp1]'})[1]
    assert payload['companyFacing'] is True
    agents = {row['agent'] for row in payload['entries']}
    assert not {'quick-beta-max', 'quick-glm53-openrouter-flashx'} & agents  # Chinese providers, even on OpenRouter
    assert {'quick-alpha-xhigh', 'quick-grok-xhigh', 'quick-opus55-xhigh'} <= agents
    assert payload['defaults']['gatherer']['agent'] == 'quick-grok47sub-xhigh'  # xai stays allow-listed
    assert payload['defaults']['answerer']['agent'] == 'quick-opus55-xhigh' and payload['defaults']['answerer']['runnable']


def test_a_forbidden_environment_default_is_neither_offered_nor_launched(monkeypatch, tmp_path):
    fake_agents(monkeypatch, tmp_path)
    clean_cast_env(monkeypatch)
    monkeypatch.setenv('OC_VIEW_ANSWER_AGENT', 'quick-sol62-xhigh')
    monkeypatch.setenv('OC_VIEW_RESEARCH_AGENT', 'quick-glm53-flashx')
    payload = bridge(loud_runner()).answer({'schemaVersion': 1, 'mode': 'cast', 'handle': '[ap:ABC123]'})[1]
    answerer, gatherer = payload['defaults']['answerer'], payload['defaults']['gatherer']
    assert answerer['agent'] == 'quick-sol62-xhigh' and answerer['runnable'] is False
    assert 'GPT-6.2' in answerer['reason'] and 'gpt-6.1-sol' in answerer['reason'] and 'any role, period' in answerer['reason']
    assert gatherer['agent'] == 'quick-glm53-flashx' and gatherer['runnable'] is False
    assert 'retired' in gatherer['reason'] and 'quick-glm53-openrouter-flashx' in gatherer['reason']
    # An omitted (Default) role is refused with the explanation and no child; a permitted explicit choice proceeds
    # even while the other role's environment default is forbidden.
    runner = Runner([(0, json.dumps(program_update('ready')), '')])
    b = bridge(runner)
    plain = {'schemaVersion': 1, 'mode': 'ask', 'handle': '[ap:ABC123]', 'question': 'What changed?', 'operationId': 'op-def'}
    with pytest.raises(boom_bridge.BoomError) as caught:
        b.answer(plain)
    assert caught.value.code == 400 and 'default resolves to quick-sol62-xhigh' in str(caught.value) and runner.calls == []
    both = {**plain, 'operationId': 'op-exp', 'answerAgent': 'quick-alpha-xhigh', 'researchAgent': 'quick-grok-xhigh'}
    assert b.answer(both)[0] == 202
    assert runner.calls[0][0][2:] == ['view', '--json', '-v', '[ap:ABC123]', '--answer-agent', 'quick-alpha-xhigh',
                                     '--research-agent', 'quick-grok-xhigh', '--hint-file', '-']


@pytest.mark.parametrize('field,agent', [(f, a) for f in ('answerAgent', 'researchAgent') for a in (
    'quick-sol62-xhigh', 'quick-sol62-fast-high', 'quick-astra62-high', 'quick-glm53-flashx')])
def test_gpt62_and_retired_aliases_are_neither_offered_nor_accepted_on_any_program(field, agent, monkeypatch, tmp_path):
    fake_agents(monkeypatch, tmp_path)
    clean_cast_env(monkeypatch)
    offered = bridge(loud_runner()).answer({'schemaVersion': 1, 'mode': 'cast', 'handle': '[ap:ABC123]'})[1]
    assert agent not in {row['agent'] for row in offered['entries']}
    for handle in ('[ap:ABC123]', '[ap:SWSMP1]'):
        runner = Runner()
        body = {'schemaVersion': 1, 'mode': 'ask', 'handle': handle, 'question': 'What?', 'operationId': 'op-x', field: agent}
        with pytest.raises(boom_bridge.BoomError) as caught:
            bridge(runner).answer(body)
        assert caught.value.code == 400 and runner.calls == []
        words = str(caught.value)
        if agent == 'quick-glm53-flashx':
            assert 'retired' in words and 'quick-glm53-openrouter-flashx' in words
        else:
            assert 'GPT-6.2' in words and 'any role, period' in words


@pytest.mark.parametrize('value', ['quick-does-not-exist', 'not-an-agent', '', '   ', 123, ['quick-alpha-xhigh'], None])
def test_an_unknown_or_malformed_agent_name_is_a_400_before_any_child(monkeypatch, tmp_path, value):
    fake_agents(monkeypatch, tmp_path)
    clean_cast_env(monkeypatch)
    for field in ('answerAgent', 'researchAgent'):
        runner = Runner()
        role = 'answering agent' if field == 'answerAgent' else 'question gatherer'
        body = {'schemaVersion': 1, 'mode': 'ask', 'handle': '[ap:ABC123]', 'question': 'What?',
                'operationId': 'op-x', field: value}
        with pytest.raises(boom_bridge.BoomError) as caught:
            bridge(runner).answer(body)
        assert caught.value.code == 400 and (role in str(caught.value) or field in str(caught.value)) and runner.calls == []


def test_ask_defaults_send_exactly_leg1_argv_and_choices_send_exactly_the_two_flag_pairs(monkeypatch, tmp_path):
    fake_agents(monkeypatch, tmp_path)
    clean_cast_env(monkeypatch)
    runner = Runner([(0, json.dumps(program_update('ready')), '')] * 2)
    b = bridge(runner)
    b.answer({'schemaVersion': 1, 'mode': 'ask', 'handle': '[ap:ABC123]', 'question': 'Q1', 'operationId': 'op-plain'})
    assert runner.calls[0][0][2:] == ['view', '--json', '-v', '[ap:ABC123]', '--hint-file', '-']
    b.answer({'schemaVersion': 1, 'mode': 'ask', 'handle': '[ap:ABC123]', 'question': 'Q2', 'operationId': 'op-cast',
              'answerAgent': 'quick-alpha-xhigh', 'researchAgent': 'quick-grok-xhigh'})
    assert runner.calls[1][0][2:] == ['view', '--json', '-v', '[ap:ABC123]', '--answer-agent', 'quick-alpha-xhigh',
                                     '--research-agent', 'quick-grok-xhigh', '--hint-file', '-']


def test_a_chinese_agent_for_sample_swarm_is_refused_and_the_ask_still_carries_no_chinese(monkeypatch, tmp_path):
    fake_agents(monkeypatch, tmp_path)
    clean_cast_env(monkeypatch)
    runner = Runner([(0, json.dumps(program_update('ready', handle='[ap:SWSMP1]')), '')])
    b = bridge(runner)
    body = {'schemaVersion': 1, 'mode': 'ask', 'handle': '[ap:swsmp1]', 'question': 'What next?',
            'operationId': 'op-cn', 'researchAgent': 'quick-beta-max'}
    with pytest.raises(boom_bridge.BoomError) as caught:
        b.answer(body)
    assert caught.value.code == 400 and 'no-Chinese' in str(caught.value) and runner.calls == []
    assert b.answer({**body, 'researchAgent': 'quick-alpha-xhigh'})[0] == 202
    argv = runner.calls[0][0]
    assert argv[-1] == '--no-chinese' and argv[argv.index('--research-agent') + 1] == 'quick-alpha-xhigh'


def test_after_an_ask_with_a_cast_the_reobserve_argv_is_still_wait_on(monkeypatch, tmp_path):
    fake_agents(monkeypatch, tmp_path)
    clean_cast_env(monkeypatch)
    work, calls = [], []
    replies = [program_update('launching'), program_update('summarizing'), program_update('ready')]

    def run(argv, cwd, text=None):
        calls.append((argv, text))
        return 0, json.dumps(replies.pop(0)), ''
    b = bridge(run, start=work.append)
    body = {'schemaVersion': 1, 'mode': 'ask', 'handle': '[ap:ABC123]', 'question': 'Same words', 'operationId': 'op-obs',
            'answerAgent': 'quick-alpha-xhigh', 'researchAgent': 'quick-grok-xhigh'}
    assert b.answer(body)[0] == 202 and len(work) == 1
    work.pop(0)()
    assert calls[0][1] == 'Same words'
    assert calls[0][0][2:] == ['view', '--json', '-v', '[ap:ABC123]', '--answer-agent', 'quick-alpha-xhigh',
                               '--research-agent', 'quick-grok-xhigh', '--hint-file', '-']
    poll = {'schemaVersion': 1, 'mode': 'operation', 'handle': '[ap:ABC123]', 'operationId': 'op-obs'}
    assert b.answer(poll)[1]['state'] == 'running' and len(work) == 1
    work.pop(0)()
    assert calls[1][0][2:] == ['view', '--json', '--wait-on', 'abc123', '--wait', '0']  # never the ask's cast


def test_the_same_operation_id_with_a_different_cast_is_refused(monkeypatch, tmp_path):
    fake_agents(monkeypatch, tmp_path)
    clean_cast_env(monkeypatch)
    runner = Runner([(0, json.dumps(program_update('ready')), '')])
    b = bridge(runner)
    body = {'schemaVersion': 1, 'mode': 'ask', 'handle': '[ap:ABC123]', 'question': 'Same words', 'operationId': 'op-id',
            'researchAgent': 'quick-grok-xhigh'}
    assert b.answer(body)[0] == 202 and len(runner.calls) == 1
    with pytest.raises(boom_bridge.BoomError) as caught:
        b.answer({**body, 'researchAgent': 'quick-alpha-xhigh'})
    assert caught.value.code == 400 and 'another request' in str(caught.value) and len(runner.calls) == 1


@pytest.mark.parametrize('mode,extra', [('questions', {}), ('answer', {'run': 'abc123'})])
def test_history_modes_reject_cast_fields(mode, extra):
    runner = Runner()
    body = {'schemaVersion': 1, 'mode': mode, 'handle': '[ap:ABC123]', 'answerAgent': 'quick-alpha-xhigh', **extra}
    with pytest.raises(boom_bridge.BoomError) as caught:
        bridge(runner).answer(body)
    assert caught.value.code == 400 and runner.calls == []


def test_the_real_agent_folder_offers_no_gpt62_or_retired_file_and_the_twins_are_there():
    # Against the real agents/agent folder at this pin: every installed 6.2 file and every retired or
    # not-for-use file is left out, and the permitted twins are offered. No child, no environment, no launch.
    import oc_seat as seat
    from gpt62_launch_guard import gpt61_twin
    payload = boom_bridge.BoomBridge(runner=loud_runner(), clock=Clock()).answer(
        {'schemaVersion': 1, 'mode': 'cast', 'handle': '[ap:ABC123]'})[1]
    agents = {row['agent'] for row in payload['entries']}
    assert isinstance(payload['defaults']['answerer']['runnable'], bool)
    for path in (boom_bridge.REPO / 'agents' / 'agent').glob('*.md'):
        if not re.fullmatch(r'quick-[a-zA-Z0-9-]+', path.stem):
            continue
        try:
            model = seat.agent_model(path.stem)
        except SystemExit:
            continue
        described = boom_bridge._description_pointer(path) or ''
        if gpt61_twin(model) is not None or described.startswith(('[NOT FOR USE', 'retired:')):
            assert path.stem not in agents, path.stem
    assert {'quick-sol61-xhigh', 'quick-sol61-fast-high', 'quick-astra-high',
            'quick-glm53-openrouter-flashx'} <= agents


def test_the_route_answers_cast_and_refuses_its_bad_bodies(pane):
    code, _, payload = request(pane, {'schemaVersion': 1, 'mode': 'cast', 'handle': '[ap:ABC123]'})
    assert code == 200 and payload['mode'] == 'cast' and payload['status'] == 'ok'
    assert payload['servedAt'] == 1800000000000 and payload['cacheHit'] is False
    assert isinstance(payload['entries'], list) and set(payload['defaults']) == {'answerer', 'gatherer'}
    assert pane.boom.runner.calls == []  # the listing runs no child, ever
    assert request(pane, {'schemaVersion': 1, 'mode': 'cast'})[0] == 400
    assert request(pane, {'schemaVersion': 1, 'mode': 'cast', 'handle': '[ap:ABC123]', 'refresh': True})[0] == 400
    assert request(pane, {'schemaVersion': 1, 'mode': 'cast', 'handle': '[ap:ABC123]', 'answerAgent': 'x'})[0] == 400
    assert pane.boom.runner.calls == []


def test_host_only_neon_is_offered_validated_and_permitted_for_company_facing(monkeypatch, tmp_path):
    fake_agents(monkeypatch, tmp_path)
    clean_cast_env(monkeypatch)
    # Cast lists host-only quick-neon-xhigh (no .md file) without SystemExit, including on company-facing Sample Swarm.
    for handle, company in (('[ap:ABC123]', False), ('[ap:SWSMP1]', True)):
        payload = bridge(loud_runner()).answer({'schemaVersion': 1, 'mode': 'cast', 'handle': handle})[1]
        by_agent = {row['agent']: row for row in payload['entries']}
        assert by_agent['quick-neon-xhigh'] == {
            'agent': 'quick-neon-xhigh', 'model': 'antigravity/gemini-4-neon', 'level': 'xhigh', 'nonChinese': True}
        assert payload['companyFacing'] is company
    # Environment override pointing at host-only quick-neon-xhigh is runnable without an agent .md file.
    monkeypatch.setenv('OC_VIEW_RESEARCH_AGENT', 'quick-neon-xhigh')
    payload = bridge(loud_runner()).answer({'schemaVersion': 1, 'mode': 'cast', 'handle': '[ap:SWSMP1]'})[1]
    assert payload['defaults']['gatherer'] == {
        'agent': 'quick-neon-xhigh', 'model': 'antigravity/gemini-4-neon', 'level': 'xhigh',
        'nonChinese': True, 'runnable': True, 'reason': None}
    # Explicit ask choosing quick-neon-xhigh on Sample Swarm succeeds and passes both flags.
    runner = Runner([(0, json.dumps(program_update('ready', handle='[ap:SWSMP1]')), '')])
    b = bridge(runner)
    code, _ = b.answer({'schemaVersion': 1, 'mode': 'ask', 'handle': '[ap:SWSMP1]', 'question': 'What next?',
                        'operationId': 'op-neon', 'researchAgent': 'quick-neon-xhigh'})
    assert code == 202
    argv = runner.calls[0][0]
    assert argv[argv.index('--research-agent') + 1] == 'quick-neon-xhigh' and argv[-1] == '--no-chinese'


def test_default_seat_choice_defers_to_run_owner_without_reading_posture(monkeypatch, tmp_path):
    import oc_view_research
    fake_agents(monkeypatch, tmp_path)
    clean_cast_env(monkeypatch)
    monkeypatch.setattr(oc_view_research, 'seat_choices', lambda *a, **k: (_ for _ in ()).throw(
        AssertionError('boom_bridge must defer ladder seat choice to the run owner')))
    monkeypatch.setattr(oc_view_research, 'research_agent_choice', lambda *a, **k: (_ for _ in ()).throw(
        AssertionError('boom_bridge must defer ladder seat choice to the run owner')))
    runner = Runner([(0, json.dumps(program_update('ready')), '')])
    b = bridge(runner)
    assert b.answer({'schemaVersion': 1, 'mode': 'cast', 'handle': '[ap:ABC123]'})[0] == 200
    assert b.answer({'schemaVersion': 1, 'mode': 'ask', 'handle': '[ap:ABC123]', 'question': 'Status?',
                     'operationId': 'op-defer'})[0] == 202
    assert runner.calls[0][0][2:] == ['view', '--json', '-v', '[ap:ABC123]', '--hint-file', '-']
