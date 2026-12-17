"""POST /api/boom served by the one core: Room's reads at the request, Boom's own acts, Unit 8's enqueue seam.

Every store, Room, CLI child and producer here is a test-named double; nothing opens a live store, engine, socket or
child, and the deleted worker-thread machinery is asserted gone.
"""
import json
from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / 'scripts'))
import boom_bridge
from boom_bridge import BoomBridge, BoomError, BoomMigrationPending, plan

HANDLE = '[ap:PROGAA]'
RUN = {'run_id': 'run-1', 'runId': 'run-1', 'program': HANDLE, 'program_uuid': 'u-1', 'account_key': 'acct',
       'state': 'ready', 'mode': 'summary', 'is_standing': True, 'error_detail': None,
       'failed_stage': None, 'error_code': None, 'gatherer_state': None, 'writer_state': None,
       'publication_state': None}


class Room:
    """A Room double with only the methods the bridge calls, answering Room's envelope shape."""

    def __init__(self, boom=None, program=None, questions=None, answer=None, run=None, resolved=None):
        self.booms, self.programs, self.answers, self.runs = boom or {}, program or {}, answer or {}, run or {}
        self.resolved = resolved or {'program_uuid': 'u-1', 'program': HANDLE}
        self.calls = []

    def boom(self, handle, *, include_runs=False, body=False):
        self.calls.append(('boom', handle, include_runs, body))
        answer = self.booms.get(handle)
        return answer if answer is not None else {'ok': False, 'code': 'not_found', 'message': f'no boom program {handle}'}

    def program(self, handle, *, live=True):
        self.calls.append(('program', handle, live))
        answer = self.programs.get(handle)
        return answer if answer is not None else {'ok': False, 'code': 'not_found', 'message': 'no program'}

    def resolve_boom_program(self, handle):
        self.calls.append(('resolve_boom_program', handle))
        return {'ok': True, 'data': self.resolved}

    def boom_answer(self, program, key):
        self.calls.append(('boom_answer', program, key))
        answer = self.answers.get((program, key))
        return answer if answer is not None else {'ok': False, 'code': 'boom_answer_not_found', 'message': 'none'}

    def boom_run(self, ident):
        self.calls.append(('boom_run', ident))
        answer = self.runs.get(ident)
        return answer if answer is not None else {'ok': False, 'code': 'not_found', 'message': 'no run'}


class Boom:
    """Boom's own acts, doubled: touch records; enqueue_run exists only when the test says Unit 8 has landed."""

    instances = []
    enqueue_result = {'run_id': 'run-9'}

    def __init__(self, store, *, clock=None):
        self.store, self.touched = store, []
        Boom.instances.append(self)

    def touch(self, program_uuid, account_key, *, at=None):
        self.touched.append((program_uuid, account_key, at))
        return True

    def enqueue_run(self, **kwargs):
        return dict(Boom.enqueue_result, **{'request': kwargs})


class NoEnqueueBoom(Boom):
    enqueue_run = None


@pytest.fixture(autouse=True)
def doubles(monkeypatch, tmp_path):
    Boom.instances = []
    monkeypatch.setattr(boom_bridge, 'Boom', Boom)
    return tmp_path


def bridge(room=None, runner=None, **kwargs):
    return BoomBridge(room=lambda: room or Room(), store=lambda: object(), runner=runner or (lambda *a, **k: (0, '', '')), **kwargs)


# ------------------------------------------------------------------------------------------------ the request plan

def test_plan_keeps_every_mode_and_refuses_bad_bodies():
    key, argv, mode, refresh = plan({'schemaVersion': 1, 'mode': 'list', 'since': '6h', 'all': True})
    assert key == ('list', '6h', True) and argv == ['view', '--json', '--since', '6h', '--all'] and refresh is False
    assert plan({'schemaVersion': 1, 'mode': 'program', 'handle': '[ap:abc123]'})[0] == ('program', '[ap:ABC123]')
    assert plan({'schemaVersion': 1, 'mode': 'answer', 'handle': HANDLE, 'run': 'run-1'})[0] == ('answer', HANDLE, 'run-1')
    assert plan({'schemaVersion': 1, 'mode': 'ask', 'handle': HANDLE, 'question': 'why', 'operationId': 'op-1',
                 'answerAgent': 'quick-kimi-k2-flash'})[0] == ('ask', HANDLE, 'op-1')
    for body in ({'schemaVersion': 2, 'mode': 'list'}, {'schemaVersion': 1, 'mode': 'nope'},
                 {'schemaVersion': 1, 'mode': 'answer', 'handle': HANDLE, 'run': '../x'},
                 {'schemaVersion': 1, 'mode': 'ask', 'handle': HANDLE, 'question': 'why'},
                 {'schemaVersion': 1, 'mode': 'list', 'since': 'soon'}):
        with pytest.raises(BoomError) as error:
            plan(body)
        assert error.value.code == 400


# ------------------------------------------------------------------------------------------------ the list (one read child)

def test_list_runs_one_synchronous_read_child_and_never_a_thread(doubles):
    seen = []

    def runner(argv, cwd, input_text=None):
        seen.append((argv, str(cwd)))
        return 0, json.dumps({'schemaVersion': 1, 'mode': 'list', 'status': 'ok', 'entries': []}), ''

    code, payload = bridge(runner=runner).answer({'schemaVersion': 1, 'mode': 'list'})
    assert code == 200 and payload['entries'] == [] and payload['cacheHit'] is False
    assert len(seen) == 1 and seen[0][0][:3] == ['bash', str(boom_bridge.OC_SH), 'view']
    assert not hasattr(boom_bridge, 'ACTIVITY') and not hasattr(boom_bridge, '_Job')


def test_an_unusable_list_child_is_a_plain_502_never_an_empty_list(doubles):
    code, payload = bridge(runner=lambda *a, **k: (1, 'not json', 'boom exploded')).answer({'schemaVersion': 1, 'mode': 'list'})
    assert code == 502 and 'boom exploded' in payload['error']


# ------------------------------------------------------------------------------------------------ the program (Room)

def program_bom(account=None, latest=None, body='the answer', retry=None):
    return {'ok': True, 'data': {'program_uuid': 'u-1', 'program': HANDLE,
                                 'account': account, 'latest_run': latest, 'retry_eligibility': retry,
                                 **({'body': body} if body is not None else {})}}


def test_a_published_standing_account_reads_ready_with_its_verified_body(doubles):
    room = Room(boom={HANDLE: program_bom(
                          account={'published_run_id': 'run-1', 'published_at': 1_700_000_000,
                                   'published_model': 'm', 'published_effort': 'high', 'published_seconds': 12},
                          latest=RUN,
                          retry={'automatic_eligible': False, 'retry_eligible_at': 1_700_000_100,
                                 'failed_cooldown_active': False, 'explicit_refresh_allowed': True})},
                program={HANDLE: {'ok': True, 'data': {'id': HANDLE, 'title': 'Program A'}}})
    code, payload = bridge(room).answer({'schemaVersion': 1, 'mode': 'program', 'handle': HANDLE})
    entry = payload['entries'][0]
    assert code == 200 and (entry['handle'], entry['title']) == (HANDLE, 'Program A')
    summary = entry['detail']['summary']
    assert (summary['status'], summary['text'], summary['cached'], summary['model']) == ('ready', 'the answer', True, 'm')
    assert summary['retryEligibility']['explicitRefreshAllowed'] is True
    assert ('program', HANDLE, False) in room.calls, 'the title read asks Room for no live engine read'


def test_an_unpublished_account_is_skipped_and_a_failed_latest_run_is_unavailable(doubles):
    failed = dict(RUN, state='failed', error_detail='boom failed', failed_stage='gather')
    room = Room(boom={HANDLE: program_bom(account=None, latest=failed, body=None)})
    summary = bridge(room).answer({'schemaVersion': 1, 'mode': 'program', 'handle': HANDLE})[1]['entries'][0]['detail']['summary']
    assert summary['status'] == 'unavailable' and summary['error'] == 'boom failed'
    assert summary['update'] == {'runId': 'run-1', 'state': 'failed', 'error': 'boom failed', 'failedStage': 'gather'}
    room = Room(boom={HANDLE: program_bom(account=None, latest=None, body=None)})
    assert bridge(room).answer({'schemaVersion': 1, 'mode': 'program', 'handle': HANDLE})[1]['entries'][0]['detail']['summary']['status'] == 'skipped'


def test_an_unknown_program_is_404_and_a_store_failure_is_503_by_name(doubles):
    with pytest.raises(BoomError) as error:
        bridge(Room()).answer({'schemaVersion': 1, 'mode': 'program', 'handle': HANDLE})
    assert error.value.code == 404
    room = Room(boom={HANDLE: {'ok': False, 'code': 'unknown_coverage', 'message': 'no prog_boom tables'}})
    with pytest.raises(BoomError) as error:
        bridge(room).answer({'schemaVersion': 1, 'mode': 'program', 'handle': HANDLE})
    assert (error.value.code, error.value.detail_code) == (503, 'store_unavailable')


# ------------------------------------------------------------------------------------------------ questions (one owner)

def test_questions_read_the_permanent_history_through_its_owner(doubles, monkeypatch):
    seen = []

    class Cache:
        def __init__(self, program_uuid):
            seen.append(program_uuid)

        def questions(self):
            return [{'runId': 'q-1'}]

    monkeypatch.setattr(boom_bridge.oc_view_cache, 'Cache', Cache)
    room = Room(boom={HANDLE: {'ok': True, 'data': {'program_uuid': 'u-1'}}})
    payload = bridge(room).answer({'schemaVersion': 1, 'mode': 'questions', 'handle': HANDLE})[1]
    assert payload['questions'] == [{'runId': 'q-1'}] and seen == ['u-1']


def test_an_unknown_program_has_an_empty_question_history(doubles):
    payload = bridge(Room(), clock=lambda: 1234.0).answer({'schemaVersion': 1, 'mode': 'questions', 'handle': HANDLE})[1]
    assert payload == {'schemaVersion': 1, 'mode': 'questions', 'status': 'ok', 'questions': [],
                       'servedAt': 1234000, 'cacheHit': False}


# ------------------------------------------------------------------------------------------------ one answer + its touch

def answer_data(**extra):
    return {'ok': True, 'data': {'program_uuid': 'u-1', 'program': HANDLE, 'account_key': 'acct', 'is_standing': 0,
                                 'key': 'run-1', 'run_id': 'run-1', 'text': 'the answer', 'last_used_at': 1, **extra}}


def test_a_non_standing_answer_open_records_one_touch_through_boom_itself(doubles):
    room = Room(answer={(HANDLE, 'run-1'): answer_data()})
    payload = bridge(room).answer({'schemaVersion': 1, 'mode': 'answer', 'handle': HANDLE, 'run': 'run-1'})[1]
    assert payload['text'] == 'the answer'
    assert len(Boom.instances) == 1
    touched = Boom.instances[0].touched
    assert len(touched) == 1 and touched[0][:2] == ('u-1', 'acct')


def test_a_standing_answer_is_not_touched_and_a_failed_touch_is_named(doubles, monkeypatch):
    room = Room(answer={(HANDLE, 'run-1'): answer_data(is_standing=1)})
    bridge(room).answer({'schemaVersion': 1, 'mode': 'answer', 'handle': HANDLE, 'run': 'run-1'})
    assert Boom.instances == []

    def broken(self, *args, **kwargs):
        raise RuntimeError('disk full')

    monkeypatch.setattr(Boom, 'touch', broken)
    room = Room(answer={(HANDLE, 'run-1'): answer_data()})
    with pytest.raises(BoomError) as error:
        bridge(room).answer({'schemaVersion': 1, 'mode': 'answer', 'handle': HANDLE, 'run': 'run-1'})
    assert error.value.code == 502 and 'disk full' in str(error.value)


# ------------------------------------------------------------------------------------------------ one run by its id

def test_operation_reads_the_durable_run_and_an_unknown_id_is_404(doubles):
    room = Room(run={'op-1': {'ok': True, 'data': dict(RUN, state='running')}})
    code, payload = bridge(room).answer({'schemaVersion': 1, 'mode': 'operation', 'handle': HANDLE, 'operationId': 'op-1'})
    assert (code, payload['state'], payload['runState']) == (200, 'running', 'running')
    with pytest.raises(BoomError) as error:
        bridge(Room()).answer({'schemaVersion': 1, 'mode': 'operation', 'handle': HANDLE, 'operationId': 'op-2'})
    assert error.value.code == 404
    with pytest.raises(BoomError) as error:
        bridge(Room(run={'op-1': {'ok': True, 'data': dict(RUN, program='[ap:OTHER1]')}})).answer(
            {'schemaVersion': 1, 'mode': 'operation', 'handle': HANDLE, 'operationId': 'op-1'})
    assert error.value.code == 404


def test_a_ready_operation_payload_carries_the_program_and_a_failed_one_its_reason(doubles):
    room = Room(run={'op-1': {'ok': True, 'data': RUN}},
                boom={HANDLE: program_bom(account={'published_run_id': 'run-1'}, latest=RUN)})
    code, payload = bridge(room).answer({'schemaVersion': 1, 'mode': 'operation', 'handle': HANDLE, 'operationId': 'op-1'})
    assert payload['state'] == 'done' and payload['runState'] == 'ready' and payload['result']['code'] == 200
    assert payload['result']['data']['entries'][0]['handle'] == HANDLE
    failed = dict(RUN, state='failed', error_detail='crashed')
    room = Room(run={'op-2': {'ok': True, 'data': failed}})
    payload = bridge(room).answer({'schemaVersion': 1, 'mode': 'operation', 'handle': HANDLE, 'operationId': 'op-2'})[1]
    assert payload['result']['code'] == 502 and 'crashed' in payload['result']['data']['error']


# ------------------------------------------------------------------------------------------------ the press (enqueue seam)

@pytest.mark.parametrize('mode,extra', [('ask', {'question': 'why does it wobble'}), ('rebuild', {})])
def test_an_absent_enqueue_run_refuses_by_name_and_starts_nothing(doubles, monkeypatch, mode, extra):
    monkeypatch.setattr(boom_bridge, 'Boom', NoEnqueueBoom)
    body = {'schemaVersion': 1, 'mode': mode, 'handle': HANDLE, 'operationId': 'op-7', **extra}
    with pytest.raises(BoomError) as error:
        bridge(Room()).answer(body)
    assert (error.value.code, error.value.detail_code) == (503, 'boom_enqueue_unavailable')
    assert 'Boom.enqueue_run' in str(error.value) and 'Unit 8' in str(error.value)


def test_a_present_enqueue_run_queues_in_the_request_and_answers_the_owners_state(doubles, monkeypatch):
    monkeypatch.setattr(boom_bridge, 'Boom', Boom)
    Boom.enqueue_result = {'run_id': 'run-9'}
    room = Room(run={'run-9': {'ok': True, 'data': dict(RUN, state='queued')}})
    code, payload = bridge(room).answer({'schemaVersion': 1, 'mode': 'ask', 'handle': HANDLE, 'operationId': 'op-7',
                                         'question': 'why does it wobble'})
    assert code == 202 and (payload['runId'], payload['state']) == ('run-9', 'queued')   # the owner's row, read back
    assert ('boom_run', 'run-9') in room.calls
    assert Boom.instances[0].touched == []
    assert ('resolve_boom_program', HANDLE) in room.calls


def test_an_enqueued_run_with_no_owner_state_anywhere_reads_not_known_never_running(doubles, monkeypatch):
    monkeypatch.setattr(boom_bridge, 'Boom', Boom)
    Boom.enqueue_result = {'run_id': 'run-9'}
    room = Room()                                      # no run row yet: Room holds nothing to quote
    code, payload = bridge(room).answer({'schemaVersion': 1, 'mode': 'rebuild', 'handle': HANDLE, 'operationId': 'op-8'})
    assert code == 202 and payload['state'] == 'not known'
    assert ('boom_run', 'run-9') in room.calls


def test_an_enqueue_run_that_answers_its_own_row_is_quoted_verbatim(doubles, monkeypatch):
    monkeypatch.setattr(boom_bridge, 'Boom', Boom)
    Boom.enqueue_result = {'run_id': 'run-9', 'state': 'running'}
    code, payload = bridge(Room()).answer({'schemaVersion': 1, 'mode': 'ask', 'handle': HANDLE, 'operationId': 'op-9',
                                           'question': 'why'})
    assert code == 202 and payload['state'] == 'running'


# ------------------------------------------------------------------------------------------------ the cast (display only)

def test_the_cast_is_computed_per_request_from_the_one_catalog_and_retired_members(doubles, monkeypatch):
    import types
    import oc_backend
    import oc_view_research
    monkeypatch.setattr(boom_bridge.agent_catalog, 'load_catalog',
                        lambda: {'quick-fixture': types.SimpleNamespace(name='quick-fixture'),
                                 'other': types.SimpleNamespace(name='other')})
    monkeypatch.setattr(oc_backend, 'native_quick_workers', lambda: frozenset())
    monkeypatch.setattr(oc_view_research, '_registered_quick', lambda agent: agent == 'quick-fixture')
    monkeypatch.setattr(boom_bridge, '_agent_spec', lambda agent: ('claude/fixture-model', 'high'))
    monkeypatch.setattr(boom_bridge, '_cast_problem', lambda agent: None)
    first = bridge(Room()).answer({'schemaVersion': 1, 'mode': 'cast', 'handle': HANDLE})[1]
    second = bridge(Room()).answer({'schemaVersion': 1, 'mode': 'cast', 'handle': HANDLE})[1]
    assert first['status'] == 'ok' and first['entries'] == second['entries']
    assert [row['agent'] for row in first['entries']] == ['quick-fixture']
    assert first['entries'][0]['runnable'] is True and first['entries'][0]['model'] == 'claude/fixture-model'
    assert sorted(first['defaults']) == ['answerer', 'gatherer']
    for role, default in (('answerer', oc_view_research.STAGE_LADDERS['answerer'][2]),
                          ('gatherer', oc_view_research.STAGE_LADDERS['gatherer'][2])):
        assert first['defaults'][role]['agent'] == default
        assert first['defaults'][role]['runnable'] is True
    assert first['companyFacing'] is None


# ------------------------------------------------------------------------------------------------ the deleted machinery

def test_no_thread_detached_owner_preclaim_cache_poll_loop_or_deadline_remains():
    source = Path(boom_bridge.__file__).read_text()
    for needle in ('threading', 'boom-child', 'PRECLAIM_FAULT_TTL', 'TOUCH_SECONDS', '_preclaim_faults',
                   'completed_seq', 'job.done', 'DEADLINE', 'company_facing(None,'):
        assert needle not in source, needle
    assert hasattr(boom_bridge, 'BoomMigrationPending') and not hasattr(boom_bridge, '_Job')
