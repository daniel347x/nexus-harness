"""💥 Boom's bridge (boom_bridge.py) and its route (POST /api/boom): a real migrated engine store, fake children only.

No real oc.sh, CLI, Workflowy, provider or model is ever run: a runner stands in for the child, except the cleanup case,
which runs a tiny bash script under the real run_child to prove the process group is killed and reaped. Every answer
first passes the read-only cutover gate, so the store here is a real ext4 engine store with the prog.boom schema and
prog_boom_meta['migrated_v2_at'] stamped, and the read modes are proved in-process from Room plus the disk blobs.
"""
import scratch_settings  # noqa: F401  (a scratch Library before any pane import)
import copy
import hashlib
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
from types import MappingProxyType, SimpleNamespace

import pytest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
import boom_bridge  # noqa: E402
import agent_catalog  # noqa: E402
import server  # noqa: E402
import oc_view_cache  # noqa: E402
from engine.store import FILE_NAME, Store  # noqa: E402

ENVELOPES = json.loads((pathlib.Path(__file__).resolve().parent / 'fixtures' / 'boom' / 'envelopes.json').read_text(encoding='utf-8'))
OC_SH = str(boom_bridge.OC_SH)
REPO = boom_bridge.REPO

P = '[ap:AAA111]'
U = '12345678-1234-4234-8234-123456789abc'
U2 = '87654321-1234-4234-8234-123456789abc'
MODEL = 'openai/gpt-6.1-sol'
EFFORT = 'high'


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


@pytest.fixture(autouse=True)
def engine(tmp_path, monkeypatch):
    """A real ext4 engine store with prog.boom applied and the cutover gate stamped, per test."""
    from engine.prog import ProgRecords, ensure
    from engine.meta import records
    from engine.prog.boom import Boom
    folder = tmp_path / 'engine'
    monkeypatch.setenv('OC_ENGINE_DIR', str(folder))
    root = tmp_path / 'view-summaries' / 'v2'
    root.mkdir(parents=True)
    monkeypatch.setattr(oc_view_cache, 'ROOT', root)
    store = Store.open(folder / FILE_NAME)
    ensure(store)
    clock = Clock()
    boom = Boom(store, clock=clock)
    boom.mark_migrated(at=1800000000.0)
    # Joined Train 2 readers use explicit durable sensitivity, not the retired hardcoded program list.
    ProgRecords(store).mark_engine_typed_migrated(at=clock())
    records.ensure(store)
    with store.write("meta") as tx:
        for handle, root_id, sensitivity in (
                (P, U, "standard"),
                ("[ap:ABC123]", "99999999-1234-4234-8234-123456789abc", "standard"),
                ("[ap:SWSMP1]", U2, "company_restricted")):
            records.put_program_truth(tx, {"handle": handle, "root_id": root_id,
                                          "kind": "full", "sensitivity_class": sensitivity,
                                          "updated_at": clock()})
    yield SimpleNamespace(store=store, boom=boom, clock=clock, root=root,
                          cache=oc_view_cache.Cache(U, root=root))
    store.close()


@pytest.fixture(autouse=True)
def app_hub(engine, monkeypatch):
    """The joined BoomBridge has no standalone Room reader, so every constructor that omits hub gets the production
    single-reader AppRoomHub over this test's engine store. An explicit hub — broken, unavailable, FakeHub or None —
    still wins, so the fail-closed tests keep proving their own boundary."""
    import hub_fixture
    from app_room_hub import AppRoomHub
    hub_fixture.program_records(engine.store.path)  # the prog records gate Room.program reads behind
    hub = AppRoomHub(engine.store.path)
    original = boom_bridge.BoomBridge.__init__

    def inject(self, *args, **kwargs):
        kwargs.setdefault('hub', hub)
        original(self, *args, **kwargs)

    monkeypatch.setattr(boom_bridge.BoomBridge, '__init__', inject)
    yield hub
    hub.stop()


def unmigrate(engine):
    with engine.store.write('prog') as tx:
        tx.execute("DELETE FROM prog_boom_meta WHERE key='migrated_v2_at'")


def key(hint=None, *, tools=False):
    return oc_view_cache.account_key(U, hint, tools=tools)


def claim(engine, identifier, *, operation_id=None, is_standing=True, account_key=None, mode='summary', kind='full',
          hint=None, record_id=None, refresh=False, detail=None, program_uuid=U, program=P):
    engine.boom.register_program(program_uuid, program)
    return engine.boom.claim_run(
        program_uuid=program_uuid, program=program,
        account_key=account_key or oc_view_cache.account_key(program_uuid, hint, tools=(mode == 'tools')),
        is_standing=is_standing, mode=mode, kind=kind, config_model=MODEL, config_effort=EFFORT,
        config_policy=oc_view_cache.POLICY, hint=hint, record_id=record_id, operation_id=operation_id,
        refresh=refresh, detail=detail, run_id=identifier, now=engine.clock())


def publish(engine, identifier, text='The standing account from SQLite.', *, record_id=None, cut=None):
    run = dict(engine.store.read("SELECT * FROM prog_boom_runs WHERE run_id=?", (identifier,))[0])
    folder = pathlib.Path(engine.root) / run['program_uuid'] / 'blobs'
    path = folder / f'{identifier}.md'
    path.parent.mkdir(parents=True, exist_ok=True)
    data = text.encode('utf-8')
    path.write_bytes(data)
    sha = hashlib.sha256(data).hexdigest()
    cut_path = cut_sha = None
    if cut is not None:
        cut_path = folder / f'{identifier}.cut.json'
        cut_bytes = json.dumps(cut, ensure_ascii=False, separators=(',', ':')).encode('utf-8')
        cut_path.write_bytes(cut_bytes)
        cut_sha = hashlib.sha256(cut_bytes).hexdigest()
    engine.boom.record_stage(identifier, state='generated', writer_state='completed', writer_kind='sealed_opencode',
                             generation_path=str(path), generation_sha256=sha, now=engine.clock())
    return engine.boom.publish_account(identifier, body_path=str(path), body_sha256=sha,
                                       cut_path=str(cut_path) if cut_path else None, cut_sha256=cut_sha,
                                       record_id=record_id, published_model=MODEL, published_effort=EFFORT,
                                       published_policy=oc_view_cache.POLICY, now=engine.clock())


def question_record(engine, *, run='2' * 32, text='The complete stored question answer.',
                    question='Which evidence remains available?'):
    return {'v': 1, 'runId': run, 'program': U, 'key': oc_view_cache.account_key(U, question, tools=True),
            'question': question, 'answer': text, 'askedAt': engine.clock() - 1, 'answeredAt': engine.clock(),
            'asker': {'kind': 'manager'}, 'nodes': [], 'size': len(text), 'partial': False,
            'answerSha256': hashlib.sha256(text.encode('utf-8')).hexdigest()}


def store_question(engine, **kwargs):
    record = question_record(engine, **kwargs)
    engine.cache.save_question(record)
    return record


def values(value):
    if isinstance(value, dict):
        for child in value.values():
            yield from values(child)
    elif isinstance(value, (list, tuple)):
        for child in value:
            yield from values(child)
    else:
        yield value


def program_update(state, run='abc123', error=None, handle=P):
    data = env('programReady')
    data['entries'][0]['handle'] = handle
    data['entries'][0]['detail']['summary']['update'] = {'state': state, 'runId': run, 'error': error}
    return data


def body(mode, **fields):
    return {'schemaVersion': 1, 'mode': mode, **({'handle': P} if mode != 'list' else {}), **fields}


# ---------------------------------------------------------------------------------------------- the cutover gate

def test_every_mode_raises_the_typed_503_before_the_cutover(engine):
    unmigrate(engine)
    calls = []

    def forbidden(argv, cwd, text=None):
        calls.append(argv)
        pytest.fail('A pre-migration request spawned a child.')

    b = boom_bridge.BoomBridge(runner=forbidden, clock=engine.clock)
    before = engine.store.db.total_changes
    bodies = [body('list'), body('program'), body('questions'), body('answer', run='2' * 32), body('cast'),
              body('rebuild', operationId='operation-rebuild-1'),
              body('ask', operationId='operation-ask-1', question='A valid question?'),
              body('operation', operationId='operation-poll-1')]
    for item in bodies:
        with pytest.raises(boom_bridge.BoomMigrationPending) as caught:
            b.answer(item)
        assert caught.value.code == 503 and caught.value.detail_code == 'boom_migration_pending'
    assert calls == [] and engine.store.db.total_changes == before


def request(httpd, data=None, method='POST', headers=(), path='/api/boom', raw=None):
    connection = http.client.HTTPConnection('127.0.0.1', httpd.server_port, timeout=10)
    payload = raw if raw is not None else (json.dumps(data).encode() if data is not None else None)
    connection.putrequest(method, path, skip_host=True, skip_accept_encoding=True)
    sent = dict(headers)
    if 'Host' not in sent:
        connection.putheader('Host', f'127.0.0.1:{httpd.server_port}')
    for name, value in headers:
        connection.putheader(name, value)
    if payload is not None:
        if 'Content-Type' not in sent:
            connection.putheader('Content-Type', 'application/json')
        connection.putheader('Content-Length', str(len(payload)))
    connection.endheaders(payload)
    response = connection.getresponse()
    raw_reply = response.read()
    code, reply_headers = response.status, dict(response.getheaders())
    connection.close()
    try:
        return code, reply_headers, json.loads(raw_reply)
    except ValueError:
        return code, reply_headers, raw_reply


@pytest.fixture
def pane(engine, app_hub):
    httpd = ThreadingHTTPServer(('127.0.0.1', 0), server.Handler)
    by_mode = lambda argv: (0, json.dumps(ENVELOPES['programReady' if '-v' in argv else 'list']), '')
    httpd.boom = bridge(Runner([by_mode] * 20), engine.clock)
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    yield httpd
    httpd.shutdown()
    httpd.server_close()
    thread.join()


def test_route_answers_503_with_retry_after_before_the_cutover(pane, engine):
    unmigrate(engine)
    pane.boom.runner.calls.clear()
    before = engine.store.db.total_changes
    bodies = [body('list'), body('program'), body('questions'), body('answer', run='2' * 32), body('cast'),
              body('rebuild', operationId='operation-rebuild-1'),
              body('ask', operationId='operation-ask-1', question='A valid question?'),
              body('operation', operationId='operation-poll-1')]
    for item in bodies:
        code, headers, payload = request(pane, item)
        assert code == 503 and headers['Retry-After'] == '5', (item, code, payload)
        assert payload['schemaVersion'] == 1 and payload['status'] == 'error'
        assert payload['code'] == 'boom_migration_pending' and payload['error']
    assert pane.boom.runner.calls == [] and engine.store.db.total_changes == before


@pytest.mark.parametrize("scope", ["all", "prog.boom"])
@pytest.mark.parametrize("mode", ["program", "questions", "answer", "operation", "rebuild", "ask"])
def test_real_http_route_preserves_healthy_boom_and_refuses_stale_floors(pane, engine, monkeypatch, scope, mode):
    """Use the production Hub, Bridge and HTTP handler, with populated state before and after a breaking floor."""
    from test_w5_b6_fence import _domain_audit, _reader_floor
    standing, question = '1' * 32, '2' * 32
    claim(engine, standing, operation_id='wrapper-rebuild')
    publish(engine, standing)
    hint = 'Which evidence remains available?'
    claim(engine, question, operation_id='wrapper-ask', is_standing=False, mode='tools',
          hint=hint, record_id=question)
    store_question(engine, run=question, question=hint)
    publish(engine, question, 'The complete stored question answer.', record_id=question)
    fields = ({'run': question} if mode == 'answer' else
              {'operationId': 'wrapper-ask', 'question': hint} if mode == 'ask' else
              {'operationId': 'wrapper-rebuild'} if mode in ('operation', 'rebuild') else {})
    with monkeypatch.context() as healthy:
        reads, _ = _domain_audit(healthy, deny=False)
        code, _, payload = request(pane, body(mode, **fields))
        assert code == (202 if mode in ('rebuild', 'ask') else 200), payload
        assert payload['status'] == 'ok' and reads
    _reader_floor(engine.store, scope)
    reads, _ = _domain_audit(monkeypatch, deny=True)
    code, _, payload = request(pane, body(mode, **fields))
    assert code == 503 and payload['status'] == 'error' and payload['error'], payload
    assert payload['status'] == 'error' and reads == [] and pane.boom.runner.calls == []


# ---------------------------------------------------------------------------------------------- the in-process reads

def test_program_reads_the_standing_account_without_a_child(engine):
    claim(engine, '1' * 32)
    publish(engine, '1' * 32, 'The standing account from SQLite.')

    def forbidden(*args, **kwargs):
        pytest.fail('The program mode spawned a child.')
    b = boom_bridge.BoomBridge(runner=forbidden, clock=engine.clock)
    code, payload = b.answer(body('program'))
    assert code == 200 and payload['mode'] == 'program' and payload['status'] == 'ok'
    entry = payload['entries'][0]
    assert entry['handle'] == P and entry['title'] == P  # an unindexed program falls back to its handle
    assert entry['detail']['summary']['status'] == 'ready'
    assert entry['detail']['summary']['text'] == 'The standing account from SQLite.'
    assert entry['detail']['summary']['at'] == int(1800000000.0 * 1000)
    assert entry['detail']['summary']['cached'] is True
    assert entry['detail']['summary']['update']['state'] == 'ready'
    assert payload['asOf'] == int(engine.clock() * 1000)


def test_program_without_publication_is_skipped_and_a_failed_latest_run_is_unavailable(engine):
    claim(engine, '1' * 32)
    b = boom_bridge.BoomBridge(runner=lambda *a, **k: pytest.fail('A child ran.'), clock=engine.clock)
    assert b.answer(body('program'))[1]['entries'][0]['detail']['summary']['status'] == 'skipped'
    engine.boom.record_failure('1' * 32, failed_stage='writer', error_code='opencode_http_502',
                               error_detail='The writer failed.', now=engine.clock())
    summary = b.answer(body('program'))[1]['entries'][0]['detail']['summary']
    assert summary['status'] == 'unavailable' and summary['error'] == 'The writer failed.'
    assert summary['update']['failedStage'] == 'writer'
    assert summary['update']['errorCode'] == 'opencode_http_502'
    assert summary['retryEligibility']['failedCooldownActive'] is True
    assert summary['retryEligibility']['retryEligibleAt'] == int((1800000000.0 + 3600) * 1000)


def test_questions_read_the_permanent_history_and_an_unknown_program_is_empty(engine):
    engine.boom.register_program(U, P)
    record = store_question(engine)
    b = boom_bridge.BoomBridge(runner=lambda *a, **k: pytest.fail('A child ran.'), clock=engine.clock)
    code, payload = b.answer(body('questions'))
    assert code == 200 and payload['mode'] == 'questions' and payload['status'] == 'ok'
    assert any(item['runId'] == record['runId'] for item in payload['questions'])
    code, payload = b.answer(body('questions', handle='[ap:ZZZ999]'))
    assert code == 200 and payload['questions'] == []


def test_answer_reads_the_permanent_record_and_touches_once_off_thread(engine, monkeypatch):
    import engine.prog.boom as engine_boom
    question = 'Which evidence remains available?'
    account_key = key(question, tools=True)
    claim(engine, '2' * 32, account_key=account_key, is_standing=False, mode='tools', hint=question, record_id='2' * 32)
    publish(engine, '2' * 32, 'The complete stored question answer.', record_id='2' * 32)
    with engine.store.write('prog') as tx:
        tx.execute('UPDATE prog_boom_accounts SET last_used_at=NULL WHERE account_key=?', (account_key,))
    published_at = dict(engine.store.read(
        "SELECT published_at FROM prog_boom_accounts WHERE account_key=?", (account_key,))[0])['published_at']
    record = store_question(engine, run='2' * 32, question=question)
    calls, threads, seen = [], [], threading.Event()
    real_touch = engine_boom.Boom.touch

    def touch(self, program_uuid, key_, **kwargs):
        calls.append((program_uuid, key_, threading.get_ident()))
        try:
            return real_touch(self, program_uuid, key_, **kwargs)
        finally:
            seen.set()
    monkeypatch.setattr(engine_boom.Boom, 'touch', touch)

    def start(work):
        thread = threading.Thread(target=work, daemon=True)
        threads.append(thread)
        thread.start()

    b = boom_bridge.BoomBridge(runner=lambda *a, **k: pytest.fail('A child ran.'), clock=engine.clock, start=start)
    code, payload = b.answer(body('answer', run=record['runId']))
    assert code == 200 and payload['record']['answer'] == record['answer']
    assert seen.wait(5), 'The explicit answer open did not dispatch its touch.'
    for thread in threads:
        thread.join(5)
    assert len(calls) == 1 and calls[0][:2] == (U, account_key)
    assert calls[0][2] != threading.get_ident()
    row = dict(engine.store.read(
        "SELECT last_used_at, published_at FROM prog_boom_accounts WHERE account_key=?", (account_key,))[0])
    assert row['last_used_at'] == 1800000000.0 and row['published_at'] == published_at
    # A second open inside the hour writes nothing and dispatches nothing.
    assert b.answer(body('answer', run=record['runId']))[0] == 200
    for thread in threads:
        thread.join(5)
    assert len(calls) == 1


def test_program_questions_and_operation_polls_emit_zero_writes(engine):
    claim(engine, '1' * 32, operation_id='operation-standing-1')
    publish(engine, '1' * 32)
    b = boom_bridge.BoomBridge(runner=lambda *a, **k: pytest.fail('A poll spawned a child.'), clock=engine.clock)
    with Store.reader(engine.store.path) as witness:
        version = witness.read('PRAGMA data_version')[0][0]
        for _ in range(2):
            for item in (body('program'), body('questions'), body('operation', operationId='operation-standing-1')):
                assert b.answer(item)[0] == 200
        assert witness.read('PRAGMA data_version')[0][0] == version


def test_operation_reads_the_durable_receipt_and_unknown_ids_are_404(engine):
    claim(engine, '1' * 32, operation_id='operation-1')
    publish(engine, '1' * 32)
    b = boom_bridge.BoomBridge(runner=lambda *a, **k: pytest.fail('A poll spawned a child.'), clock=engine.clock)
    code, payload = b.answer(body('operation', operationId='operation-1'))
    assert code == 200 and payload['state'] == 'done' and payload['runId'] == '1' * 32
    assert payload['result']['code'] == 200 and 'The standing account from SQLite.' in list(values(payload))
    with pytest.raises(boom_bridge.BoomError) as missing:
        b.answer(body('operation', operationId='operation-before-cutover'))
    assert missing.value.code == 404
    with pytest.raises(boom_bridge.BoomError) as foreign:
        b.answer(body('operation', handle='[ap:BBB222]', operationId='operation-1'))
    assert foreign.value.code == 404


def test_operation_poll_immediately_after_202_returns_running_not_404(engine):
    """The 202 → 404 race itself: between the dispatch's 202 and the child's claim_run, SQLite has no row, so the
    in-flight job must answer running (never 404), and the durable row wins as soon as the child commits it."""
    engine.boom.register_program(U, P)
    work, calls = [], []

    def child(argv, cwd, text=None):
        operation = argv[argv.index('--operation-id') + 1]
        calls.append((argv, text))
        if text is None:
            run_id = 'a' * 32
            engine.boom.claim_run(program_uuid=U, program=P, account_key=key(), is_standing=True, mode='summary',
                                  kind='full', config_model=MODEL, config_effort=EFFORT,
                                  config_policy=oc_view_cache.POLICY, operation_id=operation,
                                  refresh='--refresh' in argv, run_id=run_id, now=engine.clock())
        else:
            run_id = 'b' * 32
            engine.boom.claim_run(program_uuid=U, program=P, account_key=key(text, tools=True), is_standing=False,
                                  mode='tools', kind='full', config_model=MODEL, config_effort=EFFORT,
                                  config_policy=oc_view_cache.POLICY, hint=text, detail={'hint': text},
                                  operation_id=operation, run_id=run_id, now=engine.clock())
        return 0, json.dumps(program_update('launching', run=run_id)), ''

    for mode in ('rebuild', 'ask'):
        operation = f'operation-in-flight-{mode}'
        ran = len(calls)
        b = boom_bridge.BoomBridge(runner=child, clock=engine.clock, start=work.append)
        item = body(mode, operationId=operation)
        if mode == 'ask':
            item['question'] = 'What changed while it was starting?'
        assert b.answer(item)[0] == 202 and len(work) == 1 and len(calls) == ran
        code, payload = b.answer(body('operation', operationId=operation))
        assert code == 200, (mode, payload)  # 404 here is the bug: boom.js marks the operation permanently lost
        assert payload['state'] == 'running' and payload['operationId'] == operation and payload['handle'] == P
        assert payload['runId'] is None  # no durable row yet: the answer names the in-flight job, nothing invented
        with pytest.raises(boom_bridge.BoomError) as conflict:
            if mode == 'ask':
                b.answer(body('ask', operationId=operation, question='Different words on the same id.'))
            else:
                b.answer(body('rebuild', handle='[ap:BBB222]', operationId=operation))
        assert conflict.value.code == 400 and len(work) == 1  # refused without a second child
        work.pop()()
        expected_run = 'a' * 32 if mode == 'rebuild' else 'b' * 32
        code, payload = b.answer(body('operation', operationId=operation))
        assert code == 200 and payload['state'] == 'running' and payload['runId'] == expected_run
        restarted = boom_bridge.BoomBridge(
            runner=lambda *a, **k: pytest.fail('A restarted App polled through a child.'), clock=engine.clock)
        again = restarted.answer(body('operation', operationId=operation))
        assert again[0] == 200 and again[1]['runId'] == expected_run  # SQLite alone answers a fresh bridge
    assert len(calls) == 2


def test_preclaim_child_failure_returns_done_502_not_404_and_foreign_or_expired_stays_404(engine):
    """A child that dies before admitting prog_boom_operations leaves ONE bounded, short-lived 502 fault: the poll
    reads done/502 (not 404 → lost), a foreign handle stays 404, and the fault expires on its own TTL."""
    engine.boom.register_program(U, P)
    work = []

    def crash(argv, cwd, text=None):
        return 1, '', 'boom crashed before claim'

    b = boom_bridge.BoomBridge(runner=crash, clock=engine.clock, start=work.append)
    assert b.answer(body('rebuild', operationId='operation-crashed-1'))[0] == 202 and len(work) == 1
    code, payload = b.answer(body('operation', operationId='operation-crashed-1'))
    assert code == 200 and payload['state'] == 'running'  # still in flight, never 404
    work.pop()()
    assert engine.store.read(
        "SELECT * FROM prog_boom_operations WHERE operation_id=?", ('operation-crashed-1',)) == []
    code, payload = b.answer(body('operation', operationId='operation-crashed-1'))
    assert code == 200 and payload['state'] == 'done', payload
    assert payload['result']['code'] == 502
    assert 'boom crashed before claim' in payload['result']['data']['error']
    with pytest.raises(boom_bridge.BoomError) as foreign:
        b.answer(body('operation', handle='[ap:BBB222]', operationId='operation-crashed-1'))
    assert foreign.value.code == 404
    engine.clock.t += boom_bridge.PRECLAIM_FAULT_TTL + 1
    with pytest.raises(boom_bridge.BoomError) as expired:
        b.answer(body('operation', operationId='operation-crashed-1'))
    assert expired.value.code == 404
    assert not hasattr(b, 'kept') and not hasattr(b, 'operations') and not hasattr(boom_bridge, 'REUSE_SECONDS')


def test_the_completed_sequence_rechecks_once_when_the_child_lands_mid_lookup(engine):
    """The narrower race inside the fix: the first SQLite lookup misses because the child commits and leaves
    self.jobs while the poll is between its two reads. The completed sequence then buys ONE re-check, so the poll
    answers the durable row instead of 404."""
    engine.boom.register_program(U, P)
    work = []

    def child(argv, cwd, text=None):
        operation = argv[argv.index('--operation-id') + 1]
        engine.boom.claim_run(program_uuid=U, program=P, account_key=key(), is_standing=True, mode='summary',
                              kind='full', config_model=MODEL, config_effort=EFFORT,
                              config_policy=oc_view_cache.POLICY, operation_id=operation,
                              refresh='--refresh' in argv, run_id='d' * 32, now=engine.clock())
        return 0, json.dumps(program_update('launching', run='d' * 32)), ''

    b = boom_bridge.BoomBridge(runner=child, clock=engine.clock, start=work.append)
    assert b.answer(body('rebuild', operationId='operation-race-1'))[0] == 202
    real, lookups = b._read_operation_row, []

    def racy(operation):
        lookups.append(operation)
        if len(lookups) == 1:
            work.pop()()  # the child commits SQLite and leaves self.jobs inside this first lookup
            return {'ok': False, 'data': None, 'error': {'code': 'not_found', 'message': 'no boom run'}}
        return real(operation)

    b._read_operation_row = racy
    code, payload = b.answer(body('operation', operationId='operation-race-1'))
    assert code == 200 and payload['runId'] == 'd' * 32 and len(lookups) == 2


# ---------------------------------------------------------------------------------------------- the AppRoomHub protocol

class FakeHub:
    """The exact five-read AppRoomHub surface (W5-B.1), with a real read-only Room behind it and call witnesses."""

    def __init__(self, engine):
        from engine.room import Room
        self.room = Room.open(engine.store.path)
        self.calls, self.lock_held = [], False

    def boom_migrated(self):
        self.calls.append('boom_migrated')
        return boom_bridge.Boom.is_migrated(self.room.store)

    def boom_program(self, handle):
        self.calls.append(('boom_program', handle))
        return self.room.boom(handle, include_runs=True, body=True), self.room.program(handle, index_only=True)

    def boom_questions(self, handle):
        self.calls.append(('boom_questions', handle))
        return self.room.boom(handle, include_questions=True)

    def boom_run(self, run_or_op_id):
        self.calls.append(('boom_run', run_or_op_id))
        return self.room.boom_run(run_or_op_id)

    def boom_answer_meta(self, handle, key):
        """SQLite-only metadata under a fake I/O lock, released before this method returns."""
        self.calls.append(('boom_answer_meta', handle, key))
        self.lock_held = True
        try:
            with self.room.store.read_snapshot() as snapshot:
                return boom_bridge.Boom.read_account_meta(snapshot, handle, key)
        finally:
            self.lock_held = False

    def close(self):
        self.room.store.close()


@pytest.fixture
def hub(engine):
    fake = FakeHub(engine)
    yield fake
    fake.close()


def _engine_fds(path):
    """This process's open fds on the engine file (and its -wal/-shm): a leaked reader shows up here."""
    held = []
    for fd in pathlib.Path('/proc/self/fd').iterdir():
        try:
            if str(path) in str(fd.resolve()):
                held.append(fd.name)
        except OSError:
            pass
    return held


def forbid_direct_engine_reads(monkeypatch):
    """The joined Bridge reads only through its AppRoomHub. The deleted standalone path was pane_room.open_room →
    Room.open → Store.reader (pane_room.open_room no longer exists), so either surviving boundary failing proves a
    read went around the injected hub instead of only proving a removed name unused."""
    import engine.room

    def forbidden(*args, **kwargs):
        pytest.fail('BoomBridge read the engine directly instead of through its injected AppRoomHub.')

    monkeypatch.setattr(boom_bridge.Store, 'reader', classmethod(forbidden))
    monkeypatch.setattr(engine.room.Room, 'open', classmethod(forbidden))


def stored_question(engine, *, run='2' * 32, question='Which evidence remains available?'):
    account_key = key(question, tools=True)
    claim(engine, run, account_key=account_key, is_standing=False, mode='tools', hint=question, record_id=run)
    publish(engine, run, 'The complete stored question answer.', record_id=run)
    with engine.store.write('prog') as tx:
        tx.execute('UPDATE prog_boom_accounts SET last_used_at=? WHERE account_key=?',
                   (1800000000.0, account_key))
    return store_question(engine, run=run, question=question)


def test_an_injected_hub_serves_every_read_with_zero_direct_room_opens(engine, hub, monkeypatch):
    claim(engine, '1' * 32, operation_id='operation-hub-1')
    publish(engine, '1' * 32)
    record = stored_question(engine)
    forbid_direct_engine_reads(monkeypatch)
    work = []
    b = boom_bridge.BoomBridge(runner=lambda *a, **k: pytest.fail('A read spawned a child.'),
                               clock=engine.clock, hub=hub, start=work.append)
    assert b.answer(body('program'))[0] == 200
    assert b.answer(body('questions'))[0] == 200
    assert b.answer(body('operation', operationId='operation-hub-1'))[0] == 200
    code, payload = b.answer(body('answer', run=record['runId']))
    assert code == 200 and payload['record']['answer'] == record['answer']
    assert work == []
    assert 'boom_migrated' in hub.calls
    assert ('boom_program', P) in hub.calls and ('boom_questions', P) in hub.calls
    assert ('boom_run', 'operation-hub-1') in hub.calls
    assert ('boom_answer_meta', P, record['runId']) in hub.calls


def test_answer_meta_comes_back_before_the_off_lock_sha_verification(engine, hub, monkeypatch):
    record = stored_question(engine)
    seen = {}
    real = boom_bridge.Boom.verify_and_load_answer

    def verify(meta, **kwargs):
        seen['meta'], seen['lock_held'] = meta, hub.lock_held
        return real(meta, **kwargs)
    monkeypatch.setattr(boom_bridge.Boom, 'verify_and_load_answer', staticmethod(verify))
    b = boom_bridge.BoomBridge(runner=lambda *a, **k: pytest.fail('A read spawned a child.'),
                               clock=engine.clock, hub=hub, start=lambda work: None)
    code, payload = b.answer(body('answer', run=record['runId']))
    assert code == 200 and payload['record']['answer'] == record['answer']
    assert seen['lock_held'] is False  # the hub's store and I/O lock were released before the disk read
    meta = seen['meta']
    for field in ('program_uuid', 'program', 'account_key', 'is_standing', 'key', 'record_id',
                  'published_run_id', 'effective_record_id', 'last_used_at', 'account_row', 'run_row'):
        assert field in meta


def test_a_verified_standing_answer_returns_its_body_and_cut_off_lock(engine, hub):
    claim(engine, '1' * 32)
    publish(engine, '1' * 32, 'The standing account from SQLite.')
    b = boom_bridge.BoomBridge(runner=lambda *a, **k: pytest.fail('A read spawned a child.'),
                               clock=engine.clock, hub=hub, start=lambda work: pytest.fail(
                                   'A standing answer dispatched a touch.'))
    code, payload = b.answer(body('answer', run='1' * 32))
    assert code == 200 and payload['text'] == 'The standing account from SQLite.' and payload['body'] == payload['text']
    assert payload['is_standing'] == 1 and payload['program_uuid'] == U and 'record' not in payload


@pytest.mark.parametrize('raised,status,detail', [
    (lambda: boom_bridge.BoomNotMigrated('Boom cutover pending.'), 503, 'boom_not_migrated'),
    (lambda: boom_bridge.BoomAnswerError('boom_answer_not_found', 'No stored answer.'), 404, 'boom_answer_not_found'),
    (lambda: boom_bridge.BoomAnswerError('ambiguous_boom_answer_key', 'Two accounts match.'), 409,
     'ambiguous_boom_answer_key'),
    (lambda: boom_bridge.BoomAnswerError('blob_missing', 'The blob is gone.'), 502, 'blob_missing'),
    (lambda: boom_bridge.BoomAnswerError('blob_corrupt', 'The blob changed.'), 502, 'blob_corrupt'),
    (lambda: boom_bridge.BoomAnswerError('question_sha_mismatch', 'The answer changed.'), 502,
     'question_sha_mismatch'),
    (lambda: boom_bridge.BoomAnswerError('store_unavailable', 'The store closed.'), 503, 'store_unavailable'),
])
def test_typed_answer_failures_keep_their_http_status_and_detail_code(engine, monkeypatch, raised, status, detail):
    forbid_direct_engine_reads(monkeypatch)

    class BrokenHub:
        def boom_migrated(self):
            return True

        def boom_answer_meta(self, handle, key):
            raise raised()
    b = boom_bridge.BoomBridge(runner=lambda *a, **k: pytest.fail('A read spawned a child.'),
                               clock=engine.clock, hub=BrokenHub())
    with pytest.raises(boom_bridge.BoomError) as caught:
        b.answer(body('answer', run='2' * 32))
    assert caught.value.code == status and caught.value.detail_code == detail


def test_pending_recognizes_both_migration_codes():
    for code in ('boom_migration_pending', 'boom_not_migrated'):
        with pytest.raises(boom_bridge.BoomMigrationPending) as caught:
            boom_bridge.BoomBridge._pending({'ok': False, 'error': {'code': code, 'message': 'not yet'}})
        assert caught.value.code == 503 and caught.value.detail_code == code


def test_a_missing_hub_read_is_a_typed_503_and_never_a_room_fallback(engine, monkeypatch):
    forbid_direct_engine_reads(monkeypatch)

    class Missing:
        def boom_migrated(self):
            return True
    b = boom_bridge.BoomBridge(runner=lambda *a, **k: pytest.fail('A read spawned a child.'),
                               clock=engine.clock, hub=Missing())
    with pytest.raises(boom_bridge.BoomMigrationPending) as caught:
        b.answer(body('program'))
    assert caught.value.code == 503


def test_an_unavailable_hub_is_a_typed_503_and_never_a_room_fallback(engine, monkeypatch):
    class HubUnavailableError(RuntimeError):
        pass
    monkeypatch.setattr(boom_bridge, 'HubUnavailableError', HubUnavailableError)
    forbid_direct_engine_reads(monkeypatch)

    class Unavailable:
        def boom_migrated(self):
            return True

        def boom_questions(self, handle):
            raise HubUnavailableError('the hub is closing')
    b = boom_bridge.BoomBridge(runner=lambda *a, **k: pytest.fail('A read spawned a child.'),
                               clock=engine.clock, hub=Unavailable())
    with pytest.raises(boom_bridge.BoomMigrationPending) as caught:
        b.answer(body('questions'))
    assert caught.value.code == 503


def test_a_broken_hub_error_propagates_instead_of_falling_back_to_room(engine, monkeypatch):
    forbid_direct_engine_reads(monkeypatch)

    class Broken:
        def boom_migrated(self):
            return True

        def boom_program(self, handle):
            raise RuntimeError('hub bug')
    b = boom_bridge.BoomBridge(runner=lambda *a, **k: pytest.fail('A read spawned a child.'),
                               clock=engine.clock, hub=Broken())
    with pytest.raises(RuntimeError):
        b.answer(body('program'))


def test_the_route_answers_the_typed_answer_failures(pane, engine):
    class Ambiguous:
        def boom_migrated(self):
            return True

        def boom_answer_meta(self, handle, key):
            raise boom_bridge.BoomAnswerError('ambiguous_boom_answer_key', 'Two accounts match.')
    pane.boom = boom_bridge.BoomBridge(runner=lambda *a, **k: pytest.fail('A read spawned a child.'),
                                       clock=engine.clock, hub=Ambiguous())
    code, _, payload = request(pane, body('answer', run='2' * 32))
    assert code == 409
    assert payload == {
        'schemaVersion': 1, 'status': 'error', 'ok': False, 'message': 'Two accounts match.',
        'error': {'code': 'error', 'severity': 'error', 'message': 'Two accounts match.', 'details': {}},
    }

    class Unmigrated:
        def boom_migrated(self):
            return True

        def boom_answer_meta(self, handle, key):
            raise boom_bridge.BoomNotMigrated('The cutover stamp is gone.')
    pane.boom = boom_bridge.BoomBridge(runner=lambda *a, **k: pytest.fail('A read spawned a child.'),
                                       clock=engine.clock, hub=Unmigrated())
    code, headers, payload = request(pane, body('answer', run='2' * 32))
    assert code == 503 and headers['Retry-After'] == '5' and payload['code'] == 'boom_not_migrated'
    assert payload == {
        'schemaVersion': 1, 'status': 'error', 'code': 'boom_not_migrated', 'ok': False,
        'message': 'The cutover stamp is gone.',
        'error': {'code': 'boom_not_migrated', 'severity': 'error',
                  'message': 'The cutover stamp is gone.', 'details': {}},
    }


def store_silent(message='database is locked'):
    """Room's non-raising store-failure envelope: ok=True (unknown_coverage), coverage store silent."""
    return {'ok': True, 'as_of': 1800000000.0, 'coverage': {'store': 'silent'}, 'stale': ['store: ' + message],
            'data': {'state': 'unknown'}, 'items': None, 'has_more': False, 'next_cursor': None,
            'error': {'code': 'unknown_coverage', 'message': message}}


def test_pending_maps_answer_and_store_coverage_envelopes():
    with pytest.raises(boom_bridge.BoomError) as typed:
        boom_bridge.BoomBridge._pending({'ok': False, 'error': {'code': 'question_sha_mismatch', 'message': 'x'}})
    assert (typed.value.code, typed.value.detail_code) == (502, 'question_sha_mismatch')
    with pytest.raises(boom_bridge.BoomError) as silent:
        boom_bridge.BoomBridge._pending(store_silent())
    assert (silent.value.code, silent.value.detail_code) == (503, 'store_unavailable')
    assert boom_bridge.BoomBridge._pending(
        {'ok': True, 'coverage': {'store': 'restore_pending'},
         'error': {'code': 'unknown_coverage', 'message': 'restoring'}}) is None


def test_program_and_questions_fail_closed_on_a_silent_store_envelope(engine):
    class Silent:
        def boom_migrated(self):
            return True

        def boom_program(self, handle):
            return store_silent(), {'ok': True, 'data': {'name': P}}

        def boom_questions(self, handle):
            return store_silent()
    b = boom_bridge.BoomBridge(runner=lambda *a, **k: pytest.fail('A read spawned a child.'),
                               clock=engine.clock, hub=Silent(), start=lambda work: None)
    for item in (body('program'), body('questions')):
        with pytest.raises(boom_bridge.BoomError) as caught:
            b.answer(item)
        assert (caught.value.code, caught.value.detail_code) == (503, 'store_unavailable')


def test_program_keeps_a_typed_blob_envelope_instead_of_a_generic_502(engine):
    class Corrupt:
        def boom_migrated(self):
            return True

        def boom_program(self, handle):
            return ({'ok': False, 'coverage': {'prog': 'ok'},
                     'error': {'code': 'blob_corrupt', 'message': 'The stored body changed.'}}, {'ok': False})
    b = boom_bridge.BoomBridge(runner=lambda *a, **k: pytest.fail('A read spawned a child.'),
                               clock=engine.clock, hub=Corrupt())
    with pytest.raises(boom_bridge.BoomError) as caught:
        b.answer(body('program'))
    assert (caught.value.code, caught.value.detail_code) == (502, 'blob_corrupt')


@pytest.mark.parametrize('envelope', [
    lambda: store_silent(),
    lambda: {'ok': False, 'coverage': {'store': 'silent'},
             'error': {'code': 'store_unavailable', 'message': 'The store closed.'}},
])
def test_operation_and_dispatch_fail_closed_on_a_store_error_envelope(engine, envelope):
    class Unreadable:
        def boom_migrated(self):
            return True

        def boom_run(self, run_or_op_id):
            return envelope()
    work = []
    b = boom_bridge.BoomBridge(runner=lambda *a, **k: pytest.fail('A store error started a child.'),
                               clock=engine.clock, hub=Unreadable(), start=work.append)
    for item in (body('operation', operationId='operation-unreadable'),
                 body('rebuild', operationId='operation-unreadable')):
        with pytest.raises(boom_bridge.BoomError) as caught:
            b.answer(item)
        assert (caught.value.code, caught.value.detail_code) == (503, 'store_unavailable')
    assert work == []


def test_only_a_real_not_found_continues_operation_and_dispatch(engine):
    class Missing:
        def boom_migrated(self):
            return True

        def boom_run(self, run_or_op_id):
            return {'ok': False, 'coverage': {'prog': 'ok'},
                    'error': {'code': 'not_found', 'message': 'no boom run'}}
    work = []
    b = boom_bridge.BoomBridge(runner=lambda *a, **k: pytest.fail('A dispatch runs its child through start().'),
                               clock=engine.clock, hub=Missing(), start=work.append)
    with pytest.raises(boom_bridge.BoomError) as missing:
        b.answer(body('operation', operationId='operation-genuine-miss'))
    assert missing.value.code == 404
    assert b.answer(body('rebuild', operationId='operation-genuine-miss'))[0] == 202 and len(work) == 1


def test_a_real_app_room_hub_serves_every_read_off_lock_and_leaves_no_engine_fd(engine, app_hub, monkeypatch):
    """The joined reader end to end: the production AppRoomHub, not a fake, serves all five Boom reads through
    BoomBridge. Metadata is resolved under the Hub's I/O lock, every body/cut/question SHA check runs after the Hub
    released its reader and lock, and no engine fd survives a read (the fixture writer is closed before checking)."""
    claim(engine, '1' * 32, operation_id='operation-real-hub')
    publish(engine, '1' * 32, 'The standing account from SQLite.',
            cut={'state': 'ready', 'account': 'The standing cut.'})
    record = stored_question(engine)
    engine.store.close()  # the fixture writer is gone: any engine fd left now is a reader the App leaked

    calls, checks = [], []
    for name in ('boom_migrated', 'boom_program', 'boom_questions', 'boom_run', 'boom_answer_meta'):
        original = getattr(app_hub, name)

        def witness(*args, _name=name, _original=original):
            calls.append(_name)
            return _original(*args)

        monkeypatch.setattr(app_hub, name, witness)
    real_verify = boom_bridge.Boom.verify_and_load_answer

    def verified(meta, **kwargs):
        checks.append(('body/cut', app_hub._io_lock.locked(), app_hub._in_hub_io.active, _engine_fds(app_hub.path)))
        return real_verify(meta, **kwargs)

    monkeypatch.setattr(boom_bridge.Boom, 'verify_and_load_answer', staticmethod(verified))
    import engine.prog.boom as boom_store
    import engine.room as engine_room
    real_question = engine_room.verify_question_record

    def question_checked(item):
        checks.append(('question', app_hub._io_lock.locked(), app_hub._in_hub_io.active, _engine_fds(app_hub.path)))
        return real_question(item)

    monkeypatch.setattr(engine_room, 'verify_question_record', question_checked)
    monkeypatch.setattr(boom_store, 'verify_question_record', question_checked)

    b = boom_bridge.BoomBridge(runner=lambda *a, **k: pytest.fail('A read spawned a child.'),
                               clock=engine.clock, hub=app_hub)

    code, payload = b.answer(body('program'))
    assert code == 200 and payload['entries'][0]['detail']['summary']['text'] == 'The standing account from SQLite.'
    assert _engine_fds(app_hub.path) == [] and not app_hub._io_lock.locked()

    code, payload = b.answer(body('questions'))
    assert code == 200 and any(item['runId'] == record['runId'] and item['answer'] == record['answer']
                                for item in payload['questions'])
    assert _engine_fds(app_hub.path) == [] and not app_hub._io_lock.locked()

    code, payload = b.answer(body('answer', run=record['runId']))
    assert code == 200 and payload['record']['answer'] == record['answer']
    assert _engine_fds(app_hub.path) == [] and not app_hub._io_lock.locked()

    code, payload = b.answer(body('answer', run='1' * 32))
    assert code == 200 and payload['text'] == 'The standing account from SQLite.'
    assert payload['cut'] == {'state': 'ready', 'account': 'The standing cut.'}
    assert _engine_fds(app_hub.path) == [] and not app_hub._io_lock.locked()

    code, payload = b.answer(body('operation', operationId='operation-real-hub'))
    assert code == 200 and payload['state'] == 'done' and payload['runId'] == '1' * 32
    assert payload['result']['data']['entries'][0]['detail']['summary']['status'] == 'ready'
    assert _engine_fds(app_hub.path) == [] and not app_hub._io_lock.locked()

    assert set(calls) == {'boom_migrated', 'boom_program', 'boom_questions', 'boom_run', 'boom_answer_meta'}
    assert any(kind == 'question' for kind, *_ in checks), checks  # the permanent question passed its SHA-256 check
    assert all(locked is False and active is False and fds == [] for _, locked, active, fds in checks), checks
    assert app_hub._thread is None  # no permanent reader: the Hub never started its lap thread


@pytest.mark.parametrize('damage,detail', [('missing', 'blob_missing'), ('tampered', 'blob_corrupt'),
                                           ('malformed', 'blob_corrupt')])
def test_program_reports_a_missing_or_corrupt_standing_cut_as_its_typed_error(engine, app_hub, damage, detail):
    """A standing account whose cut cannot be verified fails mode=program closed with its exact typed code: the Hub
    verifies body and cut after releasing its reader, and the Bridge keeps blob_missing/blob_corrupt, never an
    untyped 502."""
    claim(engine, '1' * 32)
    publish(engine, '1' * 32, 'The standing account from SQLite.', cut={'state': 'ready'})
    cut = pathlib.Path(engine.root) / U / 'blobs' / f'{"1" * 32}.cut.json'
    assert cut.is_file()
    if damage == 'missing':
        cut.unlink()
    elif damage == 'tampered':
        cut.write_bytes(b'{"state": "tampered"}')
    else:
        cut.write_bytes(b'not json')
        with engine.store.write('prog') as tx:
            tx.execute('UPDATE prog_boom_accounts SET cut_sha256=? WHERE program_uuid=?',
                       (hashlib.sha256(b'not json').hexdigest(), U))
    b = boom_bridge.BoomBridge(runner=lambda *a, **k: pytest.fail('A program read spawned a child.'),
                               clock=engine.clock, hub=app_hub)
    with pytest.raises(boom_bridge.BoomError) as caught:
        b.answer(body('program'))
    assert (caught.value.code, caught.value.detail_code) == (502, detail)


def test_an_absent_hub_fails_closed_for_every_read_and_opens_no_engine_reader(engine, monkeypatch):
    """hub=None is the joined Bridge's absent-Hub case: the cutover gate answers typed 503 before any mode, no child
    starts, and the deleted standalone reader can never stand in (a direct Room/Store reader would fail the test)."""
    claim(engine, '1' * 32)
    publish(engine, '1' * 32)
    record = stored_question(engine)
    forbid_direct_engine_reads(monkeypatch)
    work = []
    b = boom_bridge.BoomBridge(runner=lambda *a, **k: pytest.fail('An absent hub started a child.'),
                               clock=engine.clock, hub=None, start=work.append)
    for item in (body('program'), body('questions'), body('answer', run=record['runId']),
                 body('answer', run='1' * 32), body('operation', operationId='operation-no-hub'),
                 body('rebuild', operationId='operation-no-hub')):
        with pytest.raises(boom_bridge.BoomMigrationPending) as caught:
            b.answer(item)
        assert (caught.value.code, caught.value.detail_code) == (503, 'boom_migration_pending')
        assert 'no boom_migrated()' in str(caught.value)
    assert work == []


# ---------------------------------------------------------------------------------------------- deliberate builds

def test_rebuild_runs_one_child_and_a_restarted_bridge_reads_the_operation(engine):
    engine.boom.register_program(U, P)
    work, calls, activity = [], [], server.PaneActivity()

    def child(argv, cwd, text=None):
        assert '--operation-id' in argv and activity.snapshot()['quiet'] is False
        operation = argv[argv.index('--operation-id') + 1]
        calls.append((argv, text))
        engine.boom.claim_run(program_uuid=U, program=P, account_key=key(), is_standing=True, mode='summary',
                              kind='full', config_model=MODEL, config_effort=EFFORT, config_policy=oc_view_cache.POLICY,
                              operation_id=operation, refresh='--refresh' in argv, run_id='a' * 32, now=engine.clock())
        return 0, json.dumps({'schemaVersion': 1, 'mode': 'program', 'status': 'ok',
                              'asOf': int(engine.clock() * 1000),
                              'entries': [{'handle': P, 'title': P,
                                           'detail': {'summary': {'status': 'skipped',
                                                                  'update': {'runId': 'a' * 32,
                                                                             'state': 'launching'}}}}]}), ''

    first = boom_bridge.BoomBridge(runner=child, clock=engine.clock, activity=activity, start=work.append)
    rebuild = body('rebuild', operationId='operation-restart-99')
    assert first.answer(rebuild)[0] == 202 and len(work) == 1 and calls == []
    work.pop()()
    assert len(calls) == 1 and activity.snapshot()['quiet'] is True
    operation = dict(engine.store.read(
        "SELECT * FROM prog_boom_operations WHERE operation_id=?", ('operation-restart-99',))[0])
    assert operation['run_id'] == 'a' * 32
    second = boom_bridge.BoomBridge(runner=lambda *a, **k: pytest.fail('A restarted App polled through a child.'),
                                    clock=engine.clock)
    code, payload = second.answer(body('operation', operationId='operation-restart-99'))
    assert code == 200 and operation['run_id'] in list(values(payload))
    assert second.answer(rebuild)[0] == 202
    with pytest.raises(boom_bridge.BoomError) as conflict:
        second.answer(body('ask', operationId='operation-restart-99', question='Changed request fields.'))
    assert conflict.value.code == 400
    with pytest.raises(boom_bridge.BoomError) as missing:
        second.answer(body('operation', operationId='operation-before-cutover'))
    assert missing.value.code == 404


def test_ask_pipes_the_question_and_polls_the_durable_receipt(engine):
    engine.boom.register_program(U, P)
    work, calls = [], []

    def child(argv, cwd, text=None):
        operation = argv[argv.index('--operation-id') + 1]
        calls.append((argv, text))
        engine.boom.claim_run(program_uuid=U, program=P, account_key=key(text, tools=True), is_standing=False,
                              mode='tools', kind='full', config_model=MODEL, config_effort=EFFORT,
                              config_policy=oc_view_cache.POLICY, hint=text, detail={'hint': text},
                              operation_id=operation, run_id='b' * 32, now=engine.clock())
        return 0, json.dumps(program_update('launching', run='b' * 32)), ''

    b = boom_bridge.BoomBridge(runner=child, clock=engine.clock, start=work.append)
    question = 'A long question\nwith “quotes” 😀\n'
    assert b.answer(body('ask', operationId='op-1', question=question))[0] == 202
    assert len(work) == 1 and calls == []
    work.pop()()
    assert calls[0][1] == question
    assert calls[0][0][2:] == ['view', '--json', '-v', P, '--hint-file', '-', '--operation-id', 'op-1']
    code, payload = b.answer(body('operation', operationId='op-1'))
    assert code == 200 and payload['state'] == 'running' and payload['runId'] == 'b' * 32
    publish(engine, 'b' * 32, record_id='b' * 32)
    assert b.answer(body('operation', operationId='op-1'))[1]['state'] == 'done'
    with pytest.raises(boom_bridge.BoomError) as conflict:
        b.answer(body('ask', operationId='op-1', question='Different words on the same id'))
    assert conflict.value.code == 400


def test_the_same_operation_id_with_a_different_cast_is_refused(engine, monkeypatch, tmp_path):
    fake_agents(monkeypatch, tmp_path)
    clean_cast_env(monkeypatch)
    engine.boom.register_program(U, P)
    calls = []

    def child(argv, cwd, text=None):
        operation = argv[argv.index('--operation-id') + 1]
        calls.append(argv)
        hint = text
        detail = {'hint': hint}
        if '--answer-agent' in argv:
            detail['answerAgent'] = argv[argv.index('--answer-agent') + 1]
        if '--research-agent' in argv:
            detail['researchAgent'] = argv[argv.index('--research-agent') + 1]
        engine.boom.claim_run(program_uuid=U, program=P, account_key=key(hint, tools=True), is_standing=False,
                              mode='tools', kind='full', config_model=MODEL, config_effort=EFFORT,
                              config_policy=oc_view_cache.POLICY, hint=hint, operation_id=operation,
                              detail=detail, run_id='c' * 32, now=engine.clock())
        return 0, json.dumps(program_update('launching', run='c' * 32)), ''

    b = boom_bridge.BoomBridge(runner=child, clock=engine.clock, start=inline)
    ask = body('ask', operationId='op-id', question='Same words', researchAgent='quick-grok-xhigh')
    assert b.answer(ask)[0] == 202 and len(calls) == 1
    with pytest.raises(boom_bridge.BoomError) as caught:
        b.answer(body('ask', operationId='op-id', question='Same words', researchAgent='quick-alpha-xhigh'))
    assert caught.value.code == 400 and len(calls) == 1


def test_company_flag_uses_the_cli_identity_rule_only_on_build_modes(engine):
    engine.boom.register_program(U2, '[ap:SWSMP1]')
    calls = []

    def run(argv, cwd, text=None):
        calls.append(argv)
        operation = argv[argv.index('--operation-id') + 1]
        engine.boom.claim_run(program_uuid=U2, program='[ap:SWSMP1]', account_key=oc_view_cache.account_key(U2, None),
                              is_standing=True, mode='tools' if '--hint-file' in argv else 'summary', kind='full',
                              config_model=MODEL, config_effort=EFFORT, config_policy=oc_view_cache.POLICY,
                              operation_id=operation, run_id='d' * 32, now=engine.clock())
        return 0, json.dumps({'schemaVersion': 1, 'mode': 'program', 'status': 'ok',
                              'asOf': int(engine.clock() * 1000),
                              'entries': [{'handle': '[ap:SWSMP1]', 'title': 'Sample Swarm',
                                           'detail': {'summary': {'status': 'skipped'}}}]}), ''

    b = bridge(run, engine.clock)
    for mode in ('rebuild', 'ask'):
        item = {'schemaVersion': 1, 'mode': mode, 'handle': '[ap:SWSMP1]', 'operationId': 'company-' + mode}
        if mode == 'ask':
            item['question'] = 'What is next?'
        assert b.answer(item)[0] == 202
        assert calls[-1][-1] == '--no-chinese'
    before = len(calls)
    assert b.answer({'schemaVersion': 1, 'mode': 'program', 'handle': '[ap:SWSMP1]'})[0] == 200
    assert len(calls) == before  # program mode is in-process now: no child, so no --no-chinese flag either


# ---------------------------------------------------------------------------------------------- list, the one list child

def test_fixed_argv_and_cwd_for_list_all_since():
    runner = Runner([(0, json.dumps(ENVELOPES['list']), '')] * 4)
    b = bridge(runner)
    assert b.answer(body('list', since='48h', all=False, refresh=False))[0] == 200
    b.answer(body('list'))
    b.answer(body('list', all=True))
    b.answer(body('list', since='6H', all=True, refresh=True))
    assert [c[0] for c in runner.calls] == [
        ['bash', OC_SH, 'view', '--json'], ['bash', OC_SH, 'view', '--json'], ['bash', OC_SH, 'view', '--json', '--all'],
        ['bash', OC_SH, 'view', '--json', '--since', '6h', '--all']]
    assert {c[1] for c in runner.calls} == {str(REPO)} and OC_SH == str(REPO / 'scripts' / 'oc.sh')


@pytest.mark.parametrize('item', [
    None, [], {}, {'schemaVersion': True, 'mode': 'list'}, {'schemaVersion': 2, 'mode': 'list'},
    {'schemaVersion': 1, 'mode': 'sessions'},
    {'schemaVersion': 1, 'mode': 'list', 'argv': ['--records']},
    {'schemaVersion': 1, 'mode': 'list', 'since': '48h; rm -rf'},
    {'schemaVersion': 1, 'mode': 'list', 'since': '--all'},
    {'schemaVersion': 1, 'mode': 'list', 'all': 'yes'},
    {'schemaVersion': 1, 'mode': 'list', 'refresh': 1},
    {'schemaVersion': 1, 'mode': 'list', 'model': 'claude-opus-5-5'},
    {'schemaVersion': 1, 'mode': 'program'},
    {'schemaVersion': 1, 'mode': 'program', 'handle': 'ABC123'},
    {'schemaVersion': 1, 'mode': 'program', 'handle': '[ap:ABC12]'},
    {'schemaVersion': 1, 'mode': 'program', 'handle': '[ap:ABC123] --all'},
    {'schemaVersion': 1, 'mode': 'program', 'handle': '[ap:ABC123]', 'all': True},
    {'schemaVersion': 1, 'mode': 'program', 'handle': '[ap:ABC123]', 'summaryModel': 'x'},
])
def test_bad_bodies_are_refused_before_any_child(item):
    runner = Runner()
    with pytest.raises(boom_bridge.BoomError) as caught:
        bridge(runner).answer(item)
    assert caught.value.code == 400 and runner.calls == []


def test_the_list_is_never_cached_and_lists_never_run_verbose():
    runner = Runner([(0, json.dumps(ENVELOPES['list']), '')] * 3)
    b = bridge(runner)
    for _ in range(3):
        assert b.answer(body('list'))[1]['cacheHit'] is False
    assert len(runner.calls) == 3 and all('-v' not in c[0] for c in runner.calls)


def test_unusable_list_children_are_a_plain_502_never_an_empty_list():
    cases = [(2, '', 'view: error: unrecognized arguments: --json'), (0, 'NOW · active in the last 48h · 1 running', ''),
             (0, json.dumps({'schemaVersion': 2, 'mode': 'list', 'status': 'ok', 'entries': []}), ''),
             (1, json.dumps(ENVELOPES['list'])[:-9], 'Traceback: boom'),
             (0, json.dumps(ENVELOPES['list']) + '\nwake: oc_seat.sh wait', '')]
    for case in cases:
        runner = Runner([case, (0, json.dumps(ENVELOPES['list']), '')])
        b = bridge(runner)
        code, payload = b.answer(body('list'))
        assert code == 502, case
        assert payload['status'] == 'error' and payload['mode'] == 'list' and payload['cacheHit'] is False and 'entries' not in payload
        assert f'(exit {case[0]})' in payload['error']
        assert b.answer(body('list'))[0] == 200 and len(runner.calls) == 2
    assert 'unrecognized arguments: --json' in bridge(Runner([cases[0]])).answer(body('list'))[1]['error']


def test_exit_2_partial_is_data_and_a_cli_status_error_is_a_502_with_its_envelope():
    partial = env('listPartial')
    code, payload = bridge(Runner([(2, json.dumps(partial), 'claude host: connection refused')])).answer(body('list'))
    assert code == 200 and payload['status'] == 'partial' and payload['sourceStatus']['claude'] == 'unavailable'
    failed = env('list', status='error', entries=[], error='no usable view: both sources unavailable')
    code, payload = bridge(Runner([(2, json.dumps(failed), '')])).answer(body('list'))
    assert code == 502 and payload['error'] == 'no usable view: both sources unavailable'


@pytest.mark.parametrize('source_status,message', [
    ({'opencode': 'ok', 'claude': 'unavailable'}, 'Core observation incomplete: claude unavailable'),
    ({'opencode': 'ok', 'claude': 'ok'}, 'Some Conductor history or handoff evidence is unavailable'),
], ids=['missing-source', 'history-errors'])
def test_route_exit_2_partial_keeps_entries_and_the_certified_structured_warning(pane, engine, source_status, message):
    """A real HTTP 200 partial reply keeps its data while the existing serializer wraps the child's warning."""
    partial = env('listPartial', sourceStatus=source_status, error=message)
    before = copy.deepcopy(partial)
    runner = Runner([(2, json.dumps(partial), 'partial observation')])
    pane.boom = bridge(runner, engine.clock)
    code, headers, payload = request(pane, body('list'))
    assert code == 200 and headers['Cache-Control'] == 'no-store'
    assert payload['status'] == 'partial' and payload['entries'] == partial['entries']
    assert payload == {
        **partial, 'servedAt': 1800000000000, 'cacheHit': False, 'ok': False, 'message': message,
        'error': {'code': 'partial', 'severity': 'error', 'message': message, 'details': {}},
    }
    assert partial == before
    assert runner.calls == [(['bash', OC_SH, 'view', '--json'], str(REPO))]


def test_identical_requests_share_one_child_and_unrelated_lists_never_wait():
    release = {'48h': threading.Event(), '6h': threading.Event()}
    started = []

    def window_of(argv):
        return argv[argv.index('--since') + 1] if '--since' in argv else '48h'

    def gate(argv):
        started.append(window_of(argv))
        release[window_of(argv)].wait(5)

    def reply(argv):
        data = copy.deepcopy(ENVELOPES['list'])
        data['since'] = window_of(argv)
        return 0, json.dumps(data), ''
    runner = Runner([reply] * 4, gate=gate)
    b = boom_bridge.BoomBridge(runner=runner, clock=Clock())
    out = {}

    def ask(name, since, refresh=False):
        out[name] = b.answer(body('list', since=since, refresh=refresh), wait=0.01)
    threads = [threading.Thread(target=ask, args=('a1', '48h')),
               threading.Thread(target=ask, args=('a2', '48h', True))]
    threads[0].start()
    deadline = time.monotonic() + 5
    while not started and time.monotonic() < deadline:
        time.sleep(0.01)
    threads[1].start()  # identical request: joins the child already collecting
    other = threading.Thread(target=ask, args=('b', '6h'))
    other.start()
    while len(started) < 2 and time.monotonic() < deadline:
        time.sleep(0.01)
    assert sorted(started) == ['48h', '6h'], 'the 6h list started while 48h was still running'
    release['6h'].set()
    other.join(5)
    assert out['b'][0] == 200 and 'a1' not in out and 'a2' not in out, 'the 6h list answered while 48h still waits'
    release['48h'].set()
    for thread in threads:
        thread.join(5)
    assert out['a1'][0] == out['a2'][0] == 200 and out['a1'][1]['asOf'] == out['a2'][1]['asOf'] and len(runner.calls) == 2
    assert b.jobs == {}


def test_a_gone_page_stops_waiting_while_its_child_finishes():
    release = threading.Event()
    runner = Runner([(0, json.dumps(ENVELOPES['list']), '')], gate=lambda argv: release.wait(5))
    b = boom_bridge.BoomBridge(runner=runner, clock=Clock())
    assert b.answer(body('list'), gone=lambda: True, wait=0.01) is None
    release.set()
    deadline = time.monotonic() + 5
    while b.jobs and time.monotonic() < deadline:
        time.sleep(0.01)
    code, payload = b.answer(body('list'))
    assert code == 200 and payload['cacheHit'] is False and len(runner.calls) == 2


def test_a_running_list_child_holds_the_quiet_restart():
    activity = server.PaneActivity()
    seen = []
    runner = Runner([(0, json.dumps(ENVELOPES['list']), '')], gate=lambda argv: seen.append(activity.snapshot()))
    bridge(runner, Clock(), activity=activity).answer(body('list'))
    assert seen == [{'quiet': False, 'busy': ['/api/boom request in flight']}] and activity.snapshot() == {'quiet': True, 'busy': []}

    def boom(argv, cwd):
        raise OSError('bash missing')
    code, payload = bridge(boom, Clock(), activity=activity).answer(body('list'))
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


def test_run_child_passes_unicode_stdin_without_shell_interpolation(tmp_path):
    script = tmp_path / 'echo-input.sh'
    script.write_text('cat\n')
    text = 'A question with $HOME, "quotes", and 😀\n'
    assert boom_bridge.run_child(['bash', str(script)], tmp_path, text) == (0, text, '')


# ---------------------------------------------------------------------------------------------- the route

def test_route_answers_the_list_and_the_in_process_program(pane, engine):
    claim(engine, '1' * 32)
    publish(engine, '1' * 32)
    code, headers, payload = request(pane, body('list', since='48h', all=False, refresh=False))
    assert code == 200 and headers['Cache-Control'] == 'no-store' and 'Access-Control-Allow-Origin' not in headers
    assert payload['cacheHit'] is False and payload['servedAt'] == 1800000000000
    assert {k: v for k, v in payload.items() if k not in ('servedAt', 'cacheHit')} == ENVELOPES['list']
    code, _, payload = request(pane, body('program'))
    assert code == 200 and payload['entries'][0]['detail']['summary']['status'] == 'ready'
    assert [c[0][-1] for c in pane.boom.runner.calls] == ['--json']  # only the list used a child


def test_route_refuses_bad_methods_types_queries_bodies_and_preflight(pane, monkeypatch):
    monkeypatch.setattr(boom_bridge, 'BODY_LIMIT', 4096)  # exercise the route's bound without an 8 MiB fixture
    good = body('list')
    assert request(pane, method='GET', data=None)[0] == 405
    assert request(pane, good, headers=[('Content-Type', 'text/plain')])[0] == 403
    assert request(pane, good, path='/api/boom?mode=list')[0] == 403
    assert request(pane, raw=b'{"schemaVersion":1,"mode":')[0] == 400
    assert request(pane, raw=b'{"schemaVersion":1,"mode":"list","pad":"' + b'x' * 5000 + b'"}')[0] == 413
    code, _, payload = request(pane, {'schemaVersion': 1, 'mode': 'program', 'handle': 'rm -rf /'})
    assert code == 400
    assert payload == {
        'schemaVersion': 1, 'status': 'error', 'ok': False, 'message': 'a Boom program handle is [ap:CORE]',
        'error': {'code': 'error', 'severity': 'error', 'message': 'a Boom program handle is [ap:CORE]',
                  'details': {}},
    }
    assert request(pane, method='OPTIONS', data=None)[0] == 403
    assert pane.boom.runner.calls == []


def test_route_keeps_the_loopback_and_configured_serve_origin_policy(pane, tmp_path):
    good = body('list')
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


def test_route_502_carries_a_plain_error_envelope(pane, engine):
    """The HTTP error is structured; its plain message and bridge timing fields survive unchanged."""
    pane.boom = bridge(Runner([(2, '', 'view: error: unrecognized arguments: --json')]), engine.clock)
    code, _, payload = request(pane, body('list'))
    message = 'oc.sh view --json gave no output (exit 2): view: error: unrecognized arguments: --json'
    assert code == 502
    assert payload == {
        'schemaVersion': 1, 'mode': 'list', 'status': 'error', 'ok': False, 'message': message,
        'error': {'code': 'error', 'severity': 'error', 'message': message, 'details': {}},
        'servedAt': 1800000000000, 'cacheHit': False,
    }


def test_the_production_bridge_reaches_the_dispatch_and_is_counted_in_the_one_activity():
    assert isinstance(server._boom, boom_bridge.BoomBridge) and server._boom.activity is server._activity
    assert server._boom.oc_sh == boom_bridge.OC_SH and server._boom.runner is boom_bridge.run_child


def test_question_routes_share_the_existing_origin_guard_and_async_receipt(pane, engine):
    engine.boom.register_program(U, P)

    def child(argv, cwd, text=None):
        operation = argv[argv.index('--operation-id') + 1]
        engine.boom.claim_run(program_uuid=U, program=P, account_key=key(text, tools=True), is_standing=False,
                              mode='tools', kind='full', config_model=MODEL, config_effort=EFFORT,
                              config_policy=oc_view_cache.POLICY, hint=text, operation_id=operation,
                              run_id='e' * 32, now=engine.clock())
        return 0, json.dumps(program_update('launching', run='e' * 32)), ''
    pane.boom = bridge(child, engine.clock)
    ask = body('ask', operationId='http-question', question='What changed?')
    assert request(pane, ask, headers=[('Origin', 'http://foreign.invalid')])[0] == 403
    assert request(pane, ask)[0] == 202
    code, _, data = request(pane, body('operation', operationId='http-question'))
    assert code == 200 and data['state'] == 'running' and data['runId'] == 'e' * 32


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


FIXTURE_STATUS = {
    # The retired alias and the GPT-6.2 entries carry the catalog's own status and its reason, never a description marker.
    'quick-glm53-flashx': ('retired', 'retired: use quick-glm53-openrouter-flashx. Kept so existing prompts that name '
                                      'this alias still launch.'),
    'quick-sol62-xhigh': ('not_for_use', 'GPT-6.2 launch ruling [ap:TP7NN2]'),
    'quick-sol62-fast-high': ('not_for_use', 'GPT-6.2 launch ruling [ap:TP7NN2]'),
    'quick-astra62-high': ('not_for_use', 'GPT-6.2 launch ruling [ap:TP7NN2]'),
}


def fixture_spec(name, description, model):
    """One catalog AgentSpec in the shape config/agents.toml yields: the bare model, the effort split out."""
    base, _, effort = model.partition('#')
    backend = ('antigravity' if base.startswith('antigravity/')
               else 'claude-code' if base.startswith('anthropic/') else 'opencode')
    status, status_reason = FIXTURE_STATUS.get(name, ('active', None))
    return agent_catalog.AgentSpec(
        name=name, mode='subagent', backend=backend, install_in_opencode=backend == 'opencode', model=base,
        effort=effort or None, model_ref=model, family=None, permission_profile='worker',
        body_template='quick_worker', status=status, status_reason=status_reason, twin_agent=None,
        launch_modes=(), description=description.strip("'\""))


def fake_agents(monkeypatch, tmp_path):
    """Point every catalog reader at an explicit AgentSpec fixture instead of config/agents.toml."""
    specs = {name: fixture_spec(name, description, model) for name, (description, model) in AGENTS.items()}
    for name, entry in agent_catalog.native_quick_workers_projection().items():
        model = f"{entry['backend']}/{entry['model']}"
        specs[name] = agent_catalog.AgentSpec(
            name=name, mode='subagent', backend=entry['backend'], install_in_opencode=False, model=model,
            effort=entry['effort'], model_ref=f"{model}#{entry['effort']}", family=entry.get('family'),
            permission_profile='worker', body_template='quick_worker', status='active', status_reason=None,
            twin_agent=None, launch_modes=tuple(entry.get('launch') or ()),
            description=f'{name}, the host-only native quick worker')
    catalog = MappingProxyType(specs)
    monkeypatch.setattr(agent_catalog, 'load_catalog', lambda: catalog)
    monkeypatch.setattr(agent_catalog, 'get_agent', lambda name: catalog.get(name))

    def permitted(name):
        spec = catalog.get(name)
        if spec is None:
            return False, f'unknown agent {name!r}'
        if spec.status == 'active':
            return True, None
        return False, spec.status_reason or spec.status

    monkeypatch.setattr(agent_catalog, 'is_permitted_status', permitted)
    return catalog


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
    code, payload = b.answer(body('cast', handle='[ap:abc123]'))
    assert code == 200 and payload['handle'] == '[ap:ABC123]' and payload['companyFacing'] is False
    by_agent = {row['agent']: row for row in payload['entries']}
    assert not {'quick-sol62-xhigh', 'quick-sol62-fast-high', 'quick-astra62-high', 'quick-glm53-flashx'} & set(by_agent)
    assert {'quick-opus55-xhigh', 'quick-grok47sub-xhigh', 'quick-alpha-xhigh', 'quick-grok-xhigh',
            'quick-beta-max', 'quick-glm53-openrouter-flashx', 'quick-sol61-xhigh', 'quick-sol61-fast-high',
            'quick-astra-high'} <= set(by_agent)
    assert by_agent['quick-alpha-xhigh'] == {'agent': 'quick-alpha-xhigh', 'model': 'anthropic/claude-opus-5-5',
                                             'level': 'xhigh', 'nonChinese': True}
    assert by_agent['quick-beta-max']['nonChinese'] is False and by_agent['quick-beta-max']['level'] == 'max'
    assert not hasattr(b, 'kept') and not hasattr(b, 'operations')
    assert b.answer(body('cast'))[0] == 200
    answerer, gatherer = payload['defaults']['answerer'], payload['defaults']['gatherer']
    assert answerer == {'agent': 'quick-opus55-xhigh', 'model': 'anthropic/claude-opus-5-5', 'level': 'xhigh',
                        'nonChinese': True, 'runnable': True, 'reason': None}
    assert gatherer['agent'] == 'quick-grok47sub-xhigh' and gatherer['runnable'] is True and gatherer['reason'] is None


def test_cast_defaults_follow_the_typed_overlay_and_keep_the_company_facing_rule(monkeypatch, tmp_path):
    """The typed boom overlay supplies defaults; retired JSON does not, company restrictions remain and environment
    overrides still win."""
    import claude_crunch
    fake_agents(monkeypatch, tmp_path)
    clean_cast_env(monkeypatch)
    monkeypatch.setattr(claude_crunch, '_read', lambda: {'seat_ladders': {
        'boom_answerers': {'preferred': ['sol61-fast-high']}}})
    monkeypatch.setattr(claude_crunch, '_boom_ladders', lambda: {
        'boom_answerers': {'preferred': ['sol61-xhigh']}, 'boom_gatherers': {'preferred': ['beta-max']}})
    payload = bridge(loud_runner()).answer(body('cast'))[1]
    answerer, gatherer = payload['defaults']['answerer'], payload['defaults']['gatherer']
    assert answerer['agent'] == 'quick-sol61-xhigh' and answerer['runnable'] is True and answerer['nonChinese'] is True
    assert gatherer['agent'] == 'quick-beta-max' and gatherer['runnable'] is True
    company = bridge(loud_runner()).answer(body('cast', handle='[ap:swsmp1]'))[1]
    assert company['defaults']['answerer']['agent'] == 'quick-sol61-xhigh'      # Sol is allow-listed
    assert company['defaults']['gatherer']['agent'] == 'quick-grok47sub-xhigh'  # the page's own company order
    monkeypatch.setenv('OC_VIEW_ANSWER_AGENT', 'quick-alpha-xhigh')
    again = bridge(loud_runner()).answer(body('cast'))[1]
    assert again['defaults']['answerer']['agent'] == 'quick-alpha-xhigh'


def test_cast_for_a_company_facing_program_offers_no_chinese_entry(monkeypatch, tmp_path):
    fake_agents(monkeypatch, tmp_path)
    clean_cast_env(monkeypatch)
    payload = bridge(loud_runner()).answer(body('cast', handle='[ap:swsmp1]'))[1]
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
    payload = bridge(loud_runner()).answer(body('cast'))[1]
    answerer, gatherer = payload['defaults']['answerer'], payload['defaults']['gatherer']
    assert answerer['agent'] == 'quick-sol62-xhigh' and answerer['runnable'] is False
    assert 'GPT-6.2' in answerer['reason'] and 'gpt-6.1-sol' in answerer['reason'] and 'any role, period' in answerer['reason']
    assert gatherer['agent'] == 'quick-glm53-flashx' and gatherer['runnable'] is False
    assert 'retired' in gatherer['reason'] and 'quick-glm53-openrouter-flashx' in gatherer['reason']
    # An omitted (Default) role is refused with the explanation and no child; a permitted explicit choice proceeds
    # even while the other role's environment default is forbidden.
    runner = Runner([(0, json.dumps(program_update('ready')), '')])
    b = bridge(runner)
    plain = body('ask', question='What changed?', operationId='op-def')
    with pytest.raises(boom_bridge.BoomError) as caught:
        b.answer(plain)
    assert caught.value.code == 400 and 'default resolves to quick-sol62-xhigh' in str(caught.value) and runner.calls == []
    both = {**plain, 'operationId': 'op-exp', 'answerAgent': 'quick-alpha-xhigh', 'researchAgent': 'quick-grok-xhigh'}
    assert b.answer(both)[0] == 202
    assert runner.calls[0][0][2:] == ['view', '--json', '-v', P, '--answer-agent', 'quick-alpha-xhigh',
                                     '--research-agent', 'quick-grok-xhigh', '--hint-file', '-', '--operation-id', 'op-exp']


@pytest.mark.parametrize('field,agent', [(f, a) for f in ('answerAgent', 'researchAgent') for a in (
    'quick-sol62-xhigh', 'quick-sol62-fast-high', 'quick-astra62-high', 'quick-glm53-flashx')])
def test_gpt62_and_retired_aliases_are_neither_offered_nor_accepted_on_any_program(field, agent, monkeypatch, tmp_path):
    fake_agents(monkeypatch, tmp_path)
    clean_cast_env(monkeypatch)
    offered = bridge(loud_runner()).answer(body('cast'))[1]
    assert agent not in {row['agent'] for row in offered['entries']}
    for handle in (P, '[ap:SWSMP1]'):
        runner = Runner()
        item = body('ask', handle=handle, question='What?', operationId='op-x', **{field: agent})
        with pytest.raises(boom_bridge.BoomError) as caught:
            bridge(runner).answer(item)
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
        item = body('ask', question='What?', operationId='op-x', **{field: value})
        with pytest.raises(boom_bridge.BoomError) as caught:
            bridge(runner).answer(item)
        assert caught.value.code == 400 and (role in str(caught.value) or field in str(caught.value)) and runner.calls == []


def test_ask_defaults_send_exactly_leg1_argv_and_choices_send_exactly_the_two_flag_pairs(monkeypatch, tmp_path):
    fake_agents(monkeypatch, tmp_path)
    clean_cast_env(monkeypatch)
    runner = Runner([(0, json.dumps(program_update('ready')), '')] * 2)
    b = bridge(runner)
    b.answer(body('ask', question='Q1', operationId='op-plain'))
    assert runner.calls[0][0][2:] == ['view', '--json', '-v', P, '--hint-file', '-', '--operation-id', 'op-plain']
    b.answer(body('ask', question='Q2', operationId='op-cast',
                  answerAgent='quick-alpha-xhigh', researchAgent='quick-grok-xhigh'))
    assert runner.calls[1][0][2:] == ['view', '--json', '-v', P, '--answer-agent', 'quick-alpha-xhigh',
                                     '--research-agent', 'quick-grok-xhigh', '--hint-file', '-', '--operation-id', 'op-cast']


def test_a_chinese_agent_for_sample_swarm_is_refused_and_the_ask_still_carries_no_chinese(monkeypatch, tmp_path):
    fake_agents(monkeypatch, tmp_path)
    clean_cast_env(monkeypatch)
    runner = Runner([(0, json.dumps(program_update('ready', handle='[ap:SWSMP1]')), '')])
    b = bridge(runner)
    item = body('ask', handle='[ap:swsmp1]', question='What next?', operationId='op-cn',
                researchAgent='quick-beta-max')
    with pytest.raises(boom_bridge.BoomError) as caught:
        b.answer(item)
    assert caught.value.code == 400 and 'no-Chinese' in str(caught.value) and runner.calls == []
    assert b.answer({**item, 'researchAgent': 'quick-alpha-xhigh'})[0] == 202
    argv = runner.calls[0][0]
    assert argv[-1] == '--no-chinese' and argv[argv.index('--research-agent') + 1] == 'quick-alpha-xhigh'


@pytest.mark.parametrize('mode,extra', [('questions', {}), ('answer', {'run': 'abc123'})])
def test_history_modes_reject_cast_fields(mode, extra):
    runner = Runner()
    with pytest.raises(boom_bridge.BoomError) as caught:
        bridge(runner).answer(body(mode, answerAgent='quick-alpha-xhigh', **extra))
    assert caught.value.code == 400 and runner.calls == []


def test_the_real_catalog_offers_no_gpt62_or_retired_agent_and_the_twins_are_there():
    # Against the real config/agents.toml at this pin: every GPT-6.2 agent and every retired or not-for-use
    # catalog entry is left out, and the permitted twins are offered. No child, no environment, no launch.
    from gpt62_launch_guard import gpt61_twin
    payload = boom_bridge.BoomBridge(runner=loud_runner(), clock=Clock()).answer(body('cast'))[1]
    agents = {row['agent'] for row in payload['entries']}
    assert isinstance(payload['defaults']['answerer']['runnable'], bool)
    for name, spec in agent_catalog.load_catalog().items():
        if not re.fullmatch(r'quick-[a-zA-Z0-9-]+', name):
            continue
        if spec.status != 'active' or not spec.model or gpt61_twin(spec.model) is not None:
            assert name not in agents, name
    assert {'quick-sol61-xhigh', 'quick-sol61-fast-high', 'quick-astra-high',
            'quick-glm53-openrouter-flashx'} <= agents


def test_the_route_answers_cast_and_refuses_its_bad_bodies(pane, monkeypatch, tmp_path):
    fake_agents(monkeypatch, tmp_path)
    clean_cast_env(monkeypatch)
    code, _, payload = request(pane, body('cast'))
    assert code == 200 and payload['mode'] == 'cast' and payload['status'] == 'ok'
    assert payload['servedAt'] == 1800000000000 and payload['cacheHit'] is False
    assert isinstance(payload['entries'], list) and set(payload['defaults']) == {'answerer', 'gatherer'}
    assert pane.boom.runner.calls == []  # the listing runs no child, ever
    assert request(pane, {'schemaVersion': 1, 'mode': 'cast'})[0] == 400
    assert request(pane, body('cast', refresh=True))[0] == 400
    assert request(pane, body('cast', answerAgent='x'))[0] == 400
    assert pane.boom.runner.calls == []


def test_host_only_neon_is_offered_validated_and_permitted_for_company_facing(monkeypatch, tmp_path):
    fake_agents(monkeypatch, tmp_path)
    clean_cast_env(monkeypatch)
    # Cast lists host-only quick-neon-xhigh (an Antigravity catalog alias with no OpenCode install) without
    # SystemExit, including on company-facing Sample Swarm.
    for handle, company in ((P, False), ('[ap:SWSMP1]', True)):
        payload = bridge(loud_runner()).answer(body('cast', handle=handle))[1]
        by_agent = {row['agent']: row for row in payload['entries']}
        assert by_agent['quick-neon-xhigh'] == {
            'agent': 'quick-neon-xhigh', 'model': 'antigravity/gemini-4-neon', 'level': 'xhigh', 'nonChinese': True}
        assert payload['companyFacing'] is company
    # Environment override pointing at host-only quick-neon-xhigh is runnable without an OpenCode agent file.
    monkeypatch.setenv('OC_VIEW_RESEARCH_AGENT', 'quick-neon-xhigh')
    payload = bridge(loud_runner()).answer(body('cast', handle='[ap:SWSMP1]'))[1]
    assert payload['defaults']['gatherer'] == {
        'agent': 'quick-neon-xhigh', 'model': 'antigravity/gemini-4-neon', 'level': 'xhigh',
        'nonChinese': True, 'runnable': True, 'reason': None}
    # Explicit ask choosing quick-neon-xhigh on Sample Swarm succeeds and passes both flags.
    runner = Runner([(0, json.dumps(program_update('ready', handle='[ap:SWSMP1]')), '')])
    b = bridge(runner)
    code, _ = b.answer(body('ask', handle='[ap:SWSMP1]', question='What next?', operationId='op-neon',
                            researchAgent='quick-neon-xhigh'))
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
    assert b.answer(body('cast'))[0] == 200
    assert b.answer(body('ask', question='Status?', operationId='op-defer'))[0] == 202
    assert runner.calls[0][0][2:] == ['view', '--json', '-v', P, '--hint-file', '-', '--operation-id', 'op-defer']
