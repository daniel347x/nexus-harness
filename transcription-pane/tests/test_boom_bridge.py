"""Read-only Boom HTTP adapter over private real Store, Room, Boom and permanent content.

Only the list child and controlled storage faults are substituted. No live store, provider or migrating live read.
The full T17 cases are authored here but belong to G4's joined v4 proof, not G3's independent preservation claim.
"""
import json
import os
from pathlib import Path
import sys
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / 'scripts'))
import boom_bridge
from boom_bridge import BoomBridge, BoomError, plan
from engine.prog import ensure as ensure_prog
from engine.prog.boom import Boom
from engine.room import Room
from engine.state import programs, schema as state_schema
from engine.state.process import capture_witness
from engine.store import SCHEMA_CODE_VERSIONS, Store
import oc_view_cache

HANDLE = '[ap:PROGAA]'
PROGRAM_UUID = '11111111-2222-4333-8444-555555555555'


@pytest.fixture
def lab(tmp_path, monkeypatch):
    monkeypatch.setattr(oc_view_cache, 'ROOT', tmp_path / 'answers')
    store = Store.open(tmp_path / 'engine.sqlite3', create=True)
    state_schema.ensure(store)
    ensure_prog(store)
    caller = 'ses_boom_fixture'
    with store.write('state') as tx:
        tx.execute("INSERT INTO sessions (id, engine, role, program_kind, close_on_done, holds_seat, covered_seq, started_at) "
                   "VALUES (?, 'opencode', 'conductor', 'freestanding', 0, 0, 0, 100)", (caller,))
        programs.birth(tx, id=HANDLE, kind='full', title='Private program', started_by=caller,
                       excluded_families=[], env={'OPENCODE_SESSION_ID': caller}, now=100)
    clock = lambda: 20_000.0
    room = Room.over(store, clock=clock)
    boom = Boom(store, clock=clock)
    boom.register_program(PROGRAM_UUID, HANDLE, now=100)
    cache = oc_view_cache.Cache(PROGRAM_UUID)
    children = []

    def runner(argv, cwd):
        children.append((argv, str(cwd)))
        return 0, json.dumps({'schemaVersion': 1, 'mode': 'list', 'status': 'ok', 'entries': []}), ''

    bridge = BoomBridge(room=room, store=store, runner=runner, clock=clock)
    fixture = SimpleNamespace(store=store, room=room, boom=boom, cache=cache, bridge=bridge,
                              children=children, tmp=tmp_path, witness=capture_witness(os.getpid()))
    yield fixture
    store.close()


def read(lab, mode, **fields):
    code, result = lab.bridge.answer({'schemaVersion': 1, 'mode': mode, **fields})
    assert code == 200 and result['schemaVersion'] == 1 and result['cacheHit'] is False
    return result


def publish(lab, run, text, *, question=None, at=1000):
    """Real enqueue, own-process claim, durable content publication and owner-fenced commit."""
    key = oc_view_cache.account_key(PROGRAM_UUID, question)
    lab.boom.enqueue_run(program_uuid=PROGRAM_UUID, program=HANDLE, account_key=key,
                         is_standing=question is None, mode='summary' if question is None else 'tools',
                         kind='full', hint=question, record_id=None if question is None else run,
                         config_model='anthropic/claude-opus-4-6', config_effort='high',
                         config_policy='standard', run_id=run, room=lab.room, now=at, refresh=True)
    assert lab.boom.claim_run(run, lab.witness, now=at)['status'] == 'claimed'
    path, digest = lab.cache.write_body_blob(run, text)
    if question is not None:
        lab.cache.save_question({'runId': run, 'key': key, 'question': question, 'answer': text, 'answeredAt': at,
                                 'sha256': digest, 'nodes': [{'parent': '[ap:KEEPAA]', 'node': '[ap:ANSWER]'}]})
    result = lab.boom.publish_account(run, owner_witness=lab.witness, body_path=path, body_sha256=digest,
                                      record_id=None if question is None else run,
                                      now=at + 1)
    assert result['published'] is True
    return key


def test_plan_keeps_read_modes_and_refuses_bad_bodies():
    assert plan({'schemaVersion': 1, 'mode': 'list', 'since': '6h', 'all': True}) == (
        ('list', '6h', True), ['view', '--json', '--since', '6h', '--all'], 'list', False)
    assert plan({'schemaVersion': 1, 'mode': 'program', 'handle': '[ap:abc123]'})[0] == ('program', '[ap:ABC123]')
    assert plan({'schemaVersion': 1, 'mode': 'questions', 'handle': HANDLE})[0] == ('questions', HANDLE)
    assert plan({'schemaVersion': 1, 'mode': 'answer', 'handle': HANDLE, 'run': 'run-1'})[0] == ('answer', HANDLE, 'run-1')
    for body in ({'schemaVersion': 2, 'mode': 'list'}, {'schemaVersion': 1, 'mode': 'nope'},
                 {'schemaVersion': 1, 'mode': 'answer', 'handle': HANDLE, 'run': '../x'},
                 {'schemaVersion': 1, 'mode': 'list', 'since': 'soon'},
                 {'schemaVersion': 1, 'mode': 'list', 'all': 1},
                 {'schemaVersion': 1, 'mode': 'program', 'handle': HANDLE, 'argv': ['--refresh']}):
        with pytest.raises(BoomError) as error:
            plan(body)
        assert error.value.code == 400


@pytest.mark.parametrize('mode', ['ask', 'rebuild', 'operation', 'cast'])
def test_action_modes_are_absent(lab, monkeypatch, mode):
    def forbidden(*args, **kwargs):
        pytest.fail('A removed action reached an owner or child.')
    monkeypatch.setattr(Boom, 'enqueue_run', forbidden)
    lab.bridge.runner = forbidden
    fields = {} if mode == 'cast' else {'operationId': 'removed-action'}
    if mode == 'ask':
        fields['question'] = 'Why?'
    with pytest.raises(BoomError) as error:
        lab.bridge.answer({'schemaVersion': 1, 'mode': mode, 'handle': HANDLE, **fields})
    assert error.value.code == 400
    for name in ('_enqueue', '_operation', '_operation_payload', '_cast'):
        assert not hasattr(BoomBridge, name)
    for name in ('_cast_problem', '_agent_spec', '_ask_agent', '_cast_pair', '_description_pointer'):
        assert not hasattr(boom_bridge, name)


def test_read_only_modes_preserve_existing_room_shapes(lab):
    """Independent T17: unchanged-owner standing/default, ordinary question, missing content, failures and touch."""
    listing = read(lab, 'list')
    assert listing['entries'] == [] and len(lab.children) == 1
    assert lab.children[0][0] == ['bash', str(boom_bridge.OC_SH), 'view', '--json']
    empty = read(lab, 'program', handle=HANDLE)['entries'][0]
    assert empty['title'] == 'Private program' and empty['detail']['summary']['status'] == 'skipped'
    standing_key = publish(lab, 'standing-one', 'Standing body\n😀')
    standing = read(lab, 'program', handle=HANDLE)['entries'][0]['detail']['summary']
    assert standing['text'] == 'Standing body\n😀' and standing['status'] == 'ready'
    assert standing['at'] == 1_001_000 and standing['cached'] is True
    standing_answer = read(lab, 'answer', handle=HANDLE, run='standing-one')
    assert standing_answer['body'] == standing_answer['text'] == 'Standing body\n😀'
    assert lab.room.boom(HANDLE)['data']['account']['last_used_at'] is None
    question_key = publish(lab, 'question-one', 'Exact saved answer\n😀', question='Why?', at=2000)
    questions = read(lab, 'questions', handle=HANDLE)['questions']
    assert [row['runId'] for row in questions] == ['question-one']
    answer = read(lab, 'answer', handle=HANDLE, run=questions[0]['runId'])
    assert answer['record']['answer'] == 'Exact saved answer\n😀' and not answer['is_standing']
    assert answer['record']['nodes'][0]['node'] == '[ap:ANSWER]'
    touched = lab.store.read('SELECT last_used_at FROM prog_boom_accounts WHERE account_key = ?', (question_key,))[0]
    assert touched['last_used_at'] == 20_000
    assert lab.store.read('SELECT last_used_at FROM prog_boom_accounts WHERE account_key = ?', (standing_key,))[0]['last_used_at'] is None
    assert read(lab, 'program', handle=HANDLE)['entries'][0]['detail']['summary']['text'] == 'Standing body\n😀'
    assert len(lab.children) == 1, 'Only the list read starts a child.'
    with pytest.raises(BoomError) as error:
        read(lab, 'answer', handle=HANDLE, run='missing-record')
    assert (error.value.code, error.value.detail_code) == (404, 'boom_answer_not_found')
    Path(lab.cache.question_path('question-one')).unlink()
    with pytest.raises(BoomError) as error:
        read(lab, 'answer', handle=HANDLE, run='question-one')
    assert (error.value.code, error.value.detail_code) == (502, 'blob_missing')


def test_core_only_program_read_is_empty_without_registering_boom(lab):
    with lab.store.write('prog') as tx:
        tx.execute('DELETE FROM prog_boom_aliases WHERE program_uuid = ?', (PROGRAM_UUID,))
        tx.execute('DELETE FROM prog_boom_programs WHERE program_uuid = ?', (PROGRAM_UUID,))
    entry = read(lab, 'program', handle=HANDLE)['entries'][0]
    assert entry['title'] == 'Private program' and entry['detail']['summary']['status'] == 'skipped'
    assert lab.store.read('SELECT * FROM prog_boom_programs') == []
    assert lab.children == []


@pytest.mark.parametrize('case', ['older_same_words', 'pruned_record'])
def test_read_only_modes_use_real_room_and_permanent_content(lab, case):
    """Full joined T17, intentionally not an independent G3 pass."""
    assert SCHEMA_CODE_VERSIONS['prog.boom'] == (4, 'kept'), 'Joined proof requires the actual v4 owner.'
    publish(lab, 'older-answer', 'The older exact answer.', question='Same words', at=1000)
    publish(lab, 'newer-answer', 'The newer exact answer.', question='Same words', at=2000)
    if case == 'pruned_record':
        with lab.store.write('prog') as tx:
            tx.execute('DELETE FROM prog_boom_accounts WHERE program_uuid = ?', (PROGRAM_UUID,))
            tx.execute('DELETE FROM prog_boom_runs WHERE program_uuid = ?', (PROGRAM_UUID,))
    rows = read(lab, 'questions', handle=HANDLE)['questions']
    assert {row['runId'] for row in rows} == {'older-answer', 'newer-answer'}
    old = read(lab, 'answer', handle=HANDLE, run='older-answer')
    assert old['record']['runId'] == 'older-answer'
    assert old['record']['answer'] == 'The older exact answer.'
    assert old['record']['nodes'][0]['node'] == '[ap:ANSWER]'
    assert read(lab, 'answer', handle=HANDLE, run='newer-answer')['record']['answer'] == 'The newer exact answer.'


@pytest.mark.parametrize('kind', ['json', 'checksum', 'standing'])
def test_corruption_keeps_its_actual_meaning(lab, kind):
    publish(lab, 'answer-record', 'Verified body.', question=None if kind == 'standing' else 'Why?')
    if kind == 'standing':
        meta = lab.room.boom_answer(HANDLE, 'answer-record')['data']
        Path(meta['body_path']).write_text('Tampered body.', encoding='utf-8')
        expected = 'blob_corrupt'
    else:
        path = lab.cache.question_path('answer-record')
        if kind == 'json':
            path.write_text('not JSON', encoding='utf-8')
            expected = 'blob_corrupt'
        else:
            record = json.loads(path.read_text(encoding='utf-8'))
            path.write_text(json.dumps({**record, 'answer': 'Tampered answer.'}), encoding='utf-8')
            expected = 'question_sha_mismatch'
    with pytest.raises(BoomError) as error:
        read(lab, 'answer', handle=HANDLE, run='answer-record')
    assert error.value.code == 502 and error.value.detail_code == expected
    if kind != 'standing':
        with pytest.raises(BoomError) as error:
            read(lab, 'questions', handle=HANDLE)
        assert error.value.detail_code == expected


def test_failed_touch_is_named_and_store_failure_is_not_empty_success(lab, monkeypatch):
    publish(lab, 'question-one', 'Answer.', question='Why?')
    with monkeypatch.context() as patch:
        def failed_touch(*args, **kwargs):
            raise OSError('Private fixture disk fault.')
        patch.setattr(Boom, 'touch', failed_touch)
        with pytest.raises(BoomError, match='Boom.touch failed'):
            read(lab, 'answer', handle=HANDLE, run='question-one')
    lab.store.close()
    for mode in ('program', 'questions', 'answer'):
        with pytest.raises(BoomError) as error:
            read(lab, mode, handle=HANDLE, **({'run': 'question-one'} if mode == 'answer' else {}))
        assert error.value.code in (502, 503)


def test_unusable_list_is_not_an_empty_success_and_partial_data_survives(lab):
    lab.bridge.runner = lambda *args: (1, 'not JSON', 'Private child failure.')
    code, result = lab.bridge.answer({'schemaVersion': 1, 'mode': 'list'})
    assert code == 502 and 'Private child failure.' in result['error']
    lab.bridge.runner = lambda *args: (2, json.dumps(
        {'schemaVersion': 1, 'mode': 'list', 'status': 'partial', 'entries': [], 'error': 'Source unavailable.'}), '')
    assert read(lab, 'list')['status'] == 'partial'
