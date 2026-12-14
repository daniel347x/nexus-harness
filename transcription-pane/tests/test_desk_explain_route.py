"""The fixed report action and its generation fence, with an injected runner only.

All new owner and route seams are absent at base, not behavioral-red evidence.
History argv, its deadline and cache reuse are preserved controls in the regression files.
"""
import scratch_settings  # noqa: F401
import http.client
import json
from pathlib import Path
import socket
import sys
import threading
from http.server import ThreadingHTTPServer

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import desk_history  # noqa: E402
import server  # noqa: E402
import standing_agents  # noqa: E402

RID = 'DR-20270115-004'
SECOND = 'DR-20270115-1000'
ANSWER = {'schemaVersion': 1, 'results': [{'id': RID, 'result': 'started', 'reason': None, 'report': {'state': 'writing'}}], 'reason': None}


class Runner:
    def __init__(self, answer=None):
        self.answer = answer
        self.calls = []

    def __call__(self, argv, cwd, timeout):
        self.calls.append((list(argv), str(cwd), timeout))
        if callable(self.answer):
            return self.answer(argv)
        return self.answer if self.answer is not None else (0, json.dumps(ANSWER), '')


def owner(runner=None, **options):
    return desk_history.DeskHistory(runner=runner or Runner(), clock=lambda: 1800000000, **options)


@pytest.mark.parametrize('code,data', [(0, ANSWER), (1, {'schemaVersion': 1, 'results': [], 'reason': 'The caller is refused.'}),
    (1, {'schemaVersion': 1, 'results': [{'id': RID, 'result': 'not started', 'reason': 'desk_reports.dock is not set', 'report': None}],
         'reason': 'desk_reports.dock is not set'})])
def test_exact_fixed_command_and_exit_zero_or_one_payload_passes_through(code, data):
    runner = Runner((code, json.dumps(data), ''))
    desk = owner(runner)
    reply = desk.explain(' dr-20270115-004 ')
    assert reply == (200, {**data, 'exitCode': code})
    assert runner.calls == [(['bash', str(standing_agents.OC_SH), 'desk', 'explain', RID, '--write-report', '--json'], str(standing_agents.REPO), None)]
    assert desk.explaining == {} and desk.generation == 1
    assert desk.explain(RID) == reply
    assert len(runner.calls) == 2, 'completed replies are not kept; the CLI owns idempotency'


@pytest.mark.parametrize('code,out,needle', [
    (0, '', 'no output (exit 0)'), (0, 'not JSON', 'output that is not its JSON (exit 0)'),
    (0, '[]', 'output that is not its JSON (exit 0)'),
    (0, '{"schemaVersion":true,"results":[],"reason":null}', 'output that is not its JSON (exit 0)'),
    (0, '{"schemaVersion":2,"results":[],"reason":null}', 'output that is not its JSON (exit 0)'),
    (0, '{"schemaVersion":1,"results":{},"reason":null}', 'output that is not its JSON (exit 0)'),
    (0, '{"schemaVersion":1,"results":[],"reason":2}', 'output that is not its JSON (exit 0)'),
    (2, json.dumps(ANSWER), 'output that is not its JSON (exit 2)'),
    (None, '', 'no output (no exit: stopped)'),
])
def test_unusable_child_is_a_plain_502_and_always_fences_history(code, out, needle):
    desk = owner(Runner((code, out, '  a stderr\n tail  ')))
    desk.kept['24h'] = (1800000000, (200, {'old': True}))
    status, data = desk.explain(RID)
    assert status == 502 and data['ok'] is False and data['schemaVersion'] == 1
    assert data['error'] == 'oc.sh desk explain --write-report --json gave ' + needle + ': a stderr tail'
    assert desk.explaining == {} and desk.kept == {} and desk.generation == 1


@pytest.mark.parametrize('failure', ['runner', 'start'])
def test_runner_or_start_exception_answers_every_waiter_and_removes_the_job(failure):
    def fail(*args):
        raise OSError('the injected failure')
    runner = Runner(fail) if failure == 'runner' else Runner()
    desk = owner(runner, **({'start': fail} if failure == 'start' else {}))
    status, data = desk.explain(RID)
    expected = 'Generate report could not run oc.sh: ' if failure == 'runner' else 'Generate report could not start: '
    assert (status, data) == (502, {'schemaVersion': 1, 'ok': False, 'error': expected + 'the injected failure'})
    assert desk.explaining == {} and desk.generation == 1 and desk.kept == {} and desk.jobs == {}
    assert len(runner.calls) == (1 if failure == 'runner' else 0)


def test_id_normalization_uses_the_parsers_one_or_more_digits():
    runner = Runner()
    desk = owner(runner)
    assert desk.explain(' dr-20270115-1000 ')[0] == 200
    assert runner.calls[0][0][-3] == SECOND
    for bad in ['DR-2027011-004', 'DR-20270115-004--again', '', 'not-an-id']:
        with pytest.raises(desk_history.DeskHistoryError) as caught:
            desk.explain(bad)
        assert caught.value.code == 400 and str(caught.value) == 'id must be DR-YYYYMMDD-NNN'
    assert len(runner.calls) == 1


def test_two_waiters_share_one_id_but_different_ids_start_independently():
    gate, entered, second_waiting = threading.Event(), threading.Event(), threading.Event()
    calls, results = [], []
    def run(argv):
        calls.append(argv[-3]); entered.set()
        assert gate.wait(5)
        return 0, json.dumps(ANSWER), ''
    desk = owner(Runner(run))
    first = threading.Thread(target=lambda: results.append(desk.explain(RID, wait=0.001)))
    first.start(); assert entered.wait(2)
    second = threading.Thread(target=lambda: results.append(desk.explain(RID, wait=0.001,
        gone=lambda: second_waiting.set() or False)))
    second.start(); assert second_waiting.wait(2)
    other = threading.Thread(target=lambda: results.append(desk.explain(SECOND, wait=0.001,
        gone=lambda: len(calls) < 2)))
    other.start()
    # Observe the second job's start directly rather than a timer-based sleep.
    with desk.lock:
        assert RID in desk.explaining
    assert desk.explain(SECOND, gone=lambda: True, wait=0.001) is None
    assert calls.count(RID) == 1 and calls.count(SECOND) == 1
    gate.set()
    for thread in [first, second, other]:
        thread.join(5); assert not thread.is_alive()
    assert all(result is None or result[0] == 200 for result in results)
    assert desk.explaining == {}


def test_a_gone_page_gets_no_answer_while_its_child_continues_and_finishes():
    entered, gate = threading.Event(), threading.Event()
    def run(argv):
        entered.set(); assert gate.wait(5); return 0, json.dumps(ANSWER), ''
    desk = owner(Runner(run))
    assert desk.explain(RID, gone=lambda: True, wait=0.001) is None
    assert entered.wait(2)
    with desk.lock:
        job = desk.explaining[RID]
    assert not job.done.is_set()
    gate.set(); assert job.done.wait(2)
    assert job.reply == (200, {**ANSWER, 'exitCode': 0}) and desk.explaining == {}


@pytest.mark.parametrize('selection,key', [({'since': '24h'}, '24h'), ({'id': RID}, 'id:' + RID)])
def test_a_history_read_held_across_explain_answers_its_waiter_but_cannot_publish_or_be_reused(selection, key):
    entered, gate = threading.Event(), threading.Event()
    count, answers = [0], []
    def run(argv):
        if argv[3] == 'explain':
            return 0, json.dumps(ANSWER), ''
        count[0] += 1
        n = count[0]
        if n == 1:
            entered.set(); assert gate.wait(5)
        return 0, json.dumps({'rulings': [{'id': RID, 'title': 'history ' + str(n)}]}), ''
    runner = Runner(run); desk = owner(runner)
    old = threading.Thread(target=lambda: answers.append(desk.history(**selection, wait=0.001)))
    old.start(); assert entered.wait(2)
    with desk.lock:
        old_job = desk.jobs[key]
    assert desk.explain(RID)[0] == 200
    assert desk.jobs == {} and desk.kept == {}
    gate.set(); old.join(5); assert not old.is_alive()
    assert answers[0][0] == 200 and answers[0][1]['rulings'][0]['title'] == 'history 1'
    assert old_job.done.is_set() and desk.kept == {}, 'the detached job answered but did not enter kept'
    assert desk.history(**selection)[1]['rulings'][0]['title'] == 'history 2'
    assert desk.history(**selection, refresh=True)[1]['rulings'][0]['title'] == 'history 3'
    assert count[0] == 3
    assert [call[2] for call in runner.calls] == [90.0, None, 90.0, 90.0]


def test_every_completed_action_clears_all_window_and_exact_id_cache_keys():
    def run(argv):
        return (0, json.dumps(ANSWER), '') if argv[3] == 'explain' else (0, '{"rulings":[]}', '')
    desk = owner(Runner(run))
    desk.history('6h'); desk.history('all'); desk.history(id=RID); desk.history(id=SECOND)
    assert set(desk.kept) == {'6h', 'all', 'id:' + RID, 'id:' + SECOND}
    desk.explain(RID)
    assert desk.kept == {} and desk.jobs == {}


@pytest.fixture
def pane():
    httpd = ThreadingHTTPServer(('127.0.0.1', 0), server.Handler)
    httpd.desk_history = owner()
    thread = threading.Thread(target=httpd.serve_forever, daemon=True); thread.start()
    yield httpd
    httpd.shutdown(); httpd.server_close(); thread.join()


def request(httpd, *, method='POST', path='/api/desk/explain', data=None, raw=None, headers=(), framing=True, finish=False):
    body = raw if raw is not None else json.dumps(data if data is not None else {'schemaVersion': 1, 'id': RID}).encode()
    connection = http.client.HTTPConnection('127.0.0.1', httpd.server_port, timeout=5)
    connection.putrequest(method, path, skip_host=True, skip_accept_encoding=True)
    pairs = list(headers)
    if 'Host' not in dict(pairs): pairs.append(('Host', f'127.0.0.1:{httpd.server_port}'))
    if 'Content-Type' not in dict(pairs): pairs.append(('Content-Type', 'application/json'))
    if framing and 'Content-Length' not in dict(pairs): pairs.append(('Content-Length', str(len(body))))
    for key, value in pairs: connection.putheader(key, value)
    connection.endheaders(body)
    if finish: connection.sock.shutdown(socket.SHUT_WR)
    response = connection.getresponse()
    status, reply_headers, payload = response.status, dict(response.getheaders()), response.read()
    connection.close()
    return status, reply_headers, json.loads(payload)


def test_post_route_uses_the_injected_owner_and_has_no_cors_or_cache_grant(pane):
    status, headers, payload = request(pane, data={'schemaVersion': 1, 'id': ' dr-20270115-1000 '})
    assert status == 200 and payload == {**ANSWER, 'exitCode': 0}
    assert 'Access-Control-Allow-Origin' not in headers and headers['Cache-Control'] == 'no-store'
    assert pane.desk_history.runner.calls[0][0][-3] == SECOND
    assert '/api/desk/explain' in server.MUTATION_PATHS


@pytest.mark.parametrize('change,want', [
    ({'method': 'GET'}, 405), ({'method': 'DELETE'}, 405), ({'method': 'OPTIONS'}, 403),
    ({'path': '/api/desk/explain?anything=1'}, 403),
    ({'headers': [('Content-Type', 'text/plain')]}, 403),
    ({'framing': False}, 400), ({'headers': [('Content-Length', 'no')]}, 400),
    ({'headers': [('Content-Length', '2'), ('Content-Length', '2')]}, 400),
    ({'headers': [('Transfer-Encoding', 'chunked')]}, 400),
    ({'raw': b'{bad JSON'}, 400), ({'raw': b'{"id":"a","id":"b","schemaVersion":1}'}, 400),
    ({'raw': b'{', 'headers': [('Content-Length', '2')], 'finish': True}, 400),
    ({'data': []}, 400), ({'data': {}}, 400), ({'data': {'schemaVersion': 1}}, 400),
    ({'data': {'id': RID}}, 400), ({'data': {'schemaVersion': True, 'id': RID}}, 400),
    ({'data': {'schemaVersion': 2, 'id': RID}}, 400), ({'data': {'schemaVersion': 1, 'id': 4}}, 400),
    ({'data': {'schemaVersion': 1, 'id': RID, 'command': '--again'}}, 400),
    ({'data': {'schemaVersion': 1, 'id': 'not an id'}}, 400),
    ({'headers': [('Origin', 'http://foreign.invalid')]}, 403),
    ({'headers': [('Sec-Fetch-Site', 'cross-site')]}, 403), ({'headers': [('Host', 'evil.example')]}, 403),
])
def test_route_refuses_only_the_existing_origin_json_and_fixed_action_contract(pane, change, want):
    status, headers, payload = request(pane, **change)
    assert status == want and payload['ok'] is False and payload['schemaVersion'] == 1
    assert 'Access-Control-Allow-Origin' not in headers and pane.desk_history.runner.calls == []
    if change.get('method') == 'GET': assert payload['error'] == "the Desk's report action is POST only"
    if change.get('data') is not None and change['data'] != {'schemaVersion': 1, 'id': 'not an id'}:
        assert payload['error'] == "the Desk's report action takes schemaVersion 1 and one ruling id"


def test_route_exposes_runner_errors_without_hiding_the_cli_refusal(pane):
    pane.desk_history = owner(Runner((1, json.dumps({'schemaVersion': 1, 'results': [], 'reason': 'Not this caller.'}), '')))
    assert request(pane)[0] == 200 and request(pane)[2]['reason'] == 'Not this caller.'
    pane.desk_history = owner(Runner((2, '', 'broken')))
    assert request(pane)[0] == 502 and 'broken' in request(pane)[2]['error']


def test_the_production_owner_reaches_the_dispatch_with_the_real_child_runner_without_running_it():
    assert isinstance(server._desk, desk_history.DeskHistory)
    assert server._desk.runner is standing_agents.run_child
    assert server._desk.oc_sh == standing_agents.OC_SH and server._desk.cwd == standing_agents.REPO
    assert callable(server._desk.explain) and callable(server.Handler._desk_explain_route)
    assert (standing_agents.REPO / 'scripts' / 'oc.sh').is_file()
