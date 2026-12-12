"""P1 bound context and source-continuity checks; no native inference or account access."""
import copy
import hashlib
import json
from pathlib import Path
import uuid

import pytest

from claude_headless.agy_context import Transcript, context_report
from claude_headless.agy_delivery import Delivery
from claude_headless.store import Store, private_dir
import agy_context_mcp


def record_at(tmp_path, *, generation=1, native=None):
    sid = str(uuid.uuid4())
    native = native or str(uuid.uuid4())
    run = private_dir(tmp_path / 'runs' / sid)
    return {'host_uuid': sid, 'execution_id': 'agy-' + sid, 'generation': generation,
            'native_session_id': native, 'run_dir': str(run), 'model': 'gemini-4-neon',
            'effort': 'xhigh', 'owner': 'owned', 'durability': 'verified',
            'context_epoch': 0, 'choices': {'verified': True, 'native_model_id': 'gemini-4-neon-xhigh'},
            'hook_coverage': {'state': 'observed', 'counts': {}},
            'reported_window': 1048576, 'reported_window_cursor': 'fixture usage update',
            'context_target': .90}


def model_row(step=1, **changes):
    return {'step_index': step, 'status': 'DONE', 'source': 'MODEL', 'type': 'PLANNER_RESPONSE',
            'model': 'gemini-4-neon-xhigh', 'input_tokens': 100, 'cache_read_tokens': 20,
            'output_tokens': 7, 'created_at': '2026-12-05T06:00:00Z', 'content': 'fixture answer', **changes}


def source_at(tmp_path, record, rows):
    root = tmp_path / 'native' / record['native_session_id']
    path = root / '.system_generated/logs/transcript_full.jsonl'
    path.parent.mkdir(parents=True, exist_ok=True)
    # Construct a complete synthetic prefix, not a cropped model-only log.
    if rows and rows[0]['step_index'] == 1:
        rows = [{'step_index': 0, 'status': 'DONE', 'source': 'USER_EXPLICIT',
                 'type': 'USER_INPUT', 'content': 'synthetic fixture input'}, *rows]
    path.write_bytes(b''.join((json.dumps(row, ensure_ascii=False) + '\n').encode() for row in rows))
    return {'conversationId': record['native_session_id'], 'artifactDirectoryPath': str(root),
            'transcriptPath': str(path), 'modelName': 'gemini-4-neon-xhigh'}


def background_rows():
    """Sanitized steps 0 through 21 of the settled Desk-207 reproduction.

    Only native row structure and background/completion framing are retained.
    Task text, arguments, outputs, timestamps, paths and conversation identity
    are neutral placeholders; token counts are synthetic, not usage evidence.
    """
    path = Path(__file__).parent / 'fixtures' / 'agy_background_completion.jsonl'
    return [json.loads(line) for line in path.read_text().splitlines()]


def test_real_background_completion_advances_frontier(tmp_path):
    store = Store(tmp_path / 'store')
    try:
        rows = background_rows()
        record = record_at(tmp_path, native='00000000-0000-4000-8000-000000000001')
        observer = Transcript(store, record)
        payload = source_at(tmp_path, record, rows[:17])
        assert observer.observe(payload)['last_step'] == 16
        source_at(tmp_path, record, rows[:18])
        pending = observer.observe(payload)
        assert pending['pending'] and pending['last_step'] == 16
        assert context_report(store, record, Delivery(store, record))['occupancy'] is None
        source_at(tmp_path, record, rows)
        completed = observer.observe(payload)
        assert completed['ok'] and not completed['pending'] and completed['last_step'] == 21
        assert observer.rows()[17]['status'] == 'RUNNING'  # Native facts are never rewritten.
        assert observer.rows()[17]['content_texts'] == [rows[17]['content']]
        entry = next(entry for entry in store.agy_records('native', record['host_uuid'])
                     if entry['normalized']['step_index'] == 17)
        completion = entry['background_settlement']
        assert completion['task_id'] == record['native_session_id'] + '/task-17'
        assert completion['kind'] == 'native async start' and completion['step_index'] == 18
        assert completion['cursor'] == observer.rows()[18]['cursor']
        assert context_report(store, record, Delivery(store, record))['occupancy'] == 120
        retained = Path(completed['capture_path']).read_bytes()
        assert retained == Path(payload['transcriptPath']).read_bytes()
        assert hashlib.sha256(retained).hexdigest() == completed['prefix_sha256']
    finally:
        store.db.close()


def test_async_start_seals_before_task_completion_with_later_committed_steps(tmp_path):
    store = Store(tmp_path / 'store')
    try:
        rows = background_rows()[:20]  # No completion SYSTEM_MESSAGE exists yet.
        record = record_at(tmp_path, native='00000000-0000-4000-8000-000000000001')
        payload = source_at(tmp_path, record, rows[:18])
        observer = Transcript(store, record)
        assert observer.observe(payload)['pending']  # The async start alone is not enough.
        source_at(tmp_path, record, rows)
        source = observer.observe(payload)
        assert source['ok'] and not source['pending'] and source['last_step'] == 19
        assert observer.rows()[17]['status'] == 'RUNNING'
        assert context_report(store, record, Delivery(store, record))['occupancy'] == 120
    finally:
        store.db.close()


@pytest.mark.parametrize('fault', ['no marker', 'foreign conversation'])
def test_unfinished_async_start_requires_this_conversation_marker(tmp_path, fault):
    store = Store(tmp_path / 'store')
    try:
        rows = background_rows()[:20]
        record = record_at(tmp_path, native='00000000-0000-4000-8000-000000000001')
        if fault == 'no marker':
            rows[17]['content'] = 'An ordinary mutable tool result.'
        else:
            rows[17]['content'] = rows[17]['content'].replace(record['native_session_id'], 'foreign-native')
        payload = source_at(tmp_path, record, rows)
        observer = Transcript(store, record)
        pending = observer.observe(payload)
        assert pending['pending'] and pending['last_step'] == 16
        assert observer.rows()[-1]['step_index'] == 16
        assert context_report(store, record, Delivery(store, record))['occupancy'] is None
    finally:
        store.db.close()


@pytest.mark.parametrize('fault', [
    'ordinary running', 'wrong start step', 'foreign start', 'foreign completion',
    'wrong completion task', 'wrong sender', 'wrong type', 'wrong source',
    'running completion', 'cropped completion', 'partial completion',
    'quoted completion', 'missing wrapper', 'step gap', 'reordered step',
])
def test_background_frontier_requires_exact_native_completion(tmp_path, fault):
    store = Store(tmp_path / 'store')
    try:
        rows = background_rows()
        record = record_at(tmp_path, native='00000000-0000-4000-8000-000000000001')
        if fault not in ('ordinary running', 'wrong start step', 'foreign start'):
            # Isolate terminal matching from the independent async sealing route.
            rows[18].update(status='RUNNING', content='An ordinary mutable tool result.')
        if fault == 'ordinary running':
            rows[17]['content'] = 'An ordinary tool is still mutable.'
        elif fault == 'wrong start step':
            rows[17]['content'] = rows[17]['content'].replace('/task-17', '/task-16')
        elif fault == 'foreign start':
            rows[17]['content'] = rows[17]['content'].replace(record['native_session_id'], 'foreign-native')
        elif fault == 'foreign completion':
            rows[20]['content'] = rows[20]['content'].replace(record['native_session_id'], 'foreign-native')
        elif fault == 'wrong completion task':
            rows[20]['content'] = rows[20]['content'].replace('/task-17', '/task-18')
        elif fault == 'wrong sender':
            rows[20]['content'] = rows[20]['content'].replace(
                'sender=' + record['native_session_id'] + '/task-17', 'sender=foreign-native/task-17')
        elif fault == 'wrong type':
            rows[20]['type'] = 'GENERIC'
        elif fault == 'wrong source':
            rows[20]['source'] = 'MODEL'
        elif fault == 'running completion':
            rows[20]['status'] = 'RUNNING'
        elif fault == 'cropped completion':
            rows[20]['content_truncated'] = True
        elif fault == 'quoted completion':
            rows[20]['content'] = 'Quoted tool output:\n' + rows[20]['content']
        elif fault == 'missing wrapper':
            rows[20]['content'] = rows[20]['content'].removesuffix('</SYSTEM_MESSAGE>')
        elif fault == 'step gap':
            del rows[19]
        elif fault == 'reordered step':
            rows[19]['step_index'] = 18
        payload = source_at(tmp_path, record, rows)
        if fault == 'partial completion':
            path = Path(payload['transcriptPath'])
            lines = path.read_bytes().splitlines(keepends=True)
            path.write_bytes(b''.join(lines[:20]) + lines[20][:-2])
        observer = Transcript(store, record)
        source = observer.observe(payload)
        assert source['pending'] and source['prefix_ok'] and source['last_step'] == 16
        assert observer.rows()[-1]['step_index'] == 16
        assert context_report(store, record, Delivery(store, record))['occupancy'] is None
    finally:
        store.db.close()


@pytest.mark.parametrize('outcome', ['still running', 'finished', 'was canceled'])
def test_background_admission_keeps_strict_prefix_continuity(tmp_path, outcome):
    store = Store(tmp_path / 'store')
    try:
        rows = background_rows()
        if outcome == 'still running':
            rows = rows[:20]
        else:
            rows[20]['content'] = rows[20]['content'].replace('finished with result:', outcome + ' with result:')
        record = record_at(tmp_path, native='00000000-0000-4000-8000-000000000001')
        payload = source_at(tmp_path, record, rows)
        observer = Transcript(store, record)
        assert observer.observe(payload)['ok']
        # Even a plausible native rewrite from RUNNING to DONE is forbidden once pinned.
        rows[17].update(status='DONE', content='A longer rewritten native tool result.')
        source_at(tmp_path, record, rows)
        lost = observer.observe(payload)
        assert lost['continuity_lost'] and not lost['ok']
        assert 'prefix continuity' in lost['reason']
        assert observer.rows() == []  # An invalid live prefix never falls back to copied native bodies.
        source_at(tmp_path, record, background_rows())
        assert observer.observe(payload)['continuity_lost']  # No silent new parse origin.
    finally:
        store.db.close()


def test_background_completion_does_not_bridge_an_ordinary_mutable_gap(tmp_path):
    store = Store(tmp_path / 'store')
    try:
        rows = background_rows()
        rows[18].update(status='RUNNING', content='An ordinary mutable tool result.')
        record = record_at(tmp_path, native='00000000-0000-4000-8000-000000000001')
        payload = source_at(tmp_path, record, rows)
        observer = Transcript(store, record)
        pending = observer.observe(payload)
        assert pending['pending'] and pending['last_step'] == 17
        assert [row['step_index'] for row in observer.rows()] == list(range(18))
        entry = next(entry for entry in store.agy_records('native', record['host_uuid'])
                     if entry['normalized']['step_index'] == 17)
        assert entry['background_settlement']['kind'] == 'matching task completion'
        assert entry['background_settlement']['step_index'] == 20
        # Only the ordinary uncommitted suffix may now change length and status.
        rows[18].update(status='DONE', content='A much longer completed ordinary tool result.')
        source_at(tmp_path, record, rows)
        resumed = observer.observe(payload)
        assert resumed['ok'] and resumed['last_step'] == 21
    finally:
        store.db.close()


def test_contiguous_async_starts_can_share_later_complete_progress(tmp_path):
    store = Store(tmp_path / 'store')
    try:
        rows = background_rows()[:20]
        rows[18] = {**rows[17], 'step_index': 18,
                    'content': rows[17]['content'].replace('/task-17', '/task-18')}
        record = record_at(tmp_path, native='00000000-0000-4000-8000-000000000001')
        payload = source_at(tmp_path, record, rows)
        observer = Transcript(store, record)
        assert observer.observe(payload)['ok']
        assert [row['status'] for row in observer.rows()[17:19]] == ['RUNNING', 'RUNNING']
        entries = [entry for entry in store.agy_records('native', record['host_uuid'])
                   if entry.get('background_settlement')]
        assert len(entries) == 2
        assert all(entry['background_settlement']['step_index'] == 19 for entry in entries)
    finally:
        store.db.close()


def test_unmatched_background_start_stays_mutable_until_native_rewrites_it(tmp_path):
    store = Store(tmp_path / 'store')
    try:
        rows = background_rows()[:18]
        record = record_at(tmp_path, native='00000000-0000-4000-8000-000000000001')
        payload = source_at(tmp_path, record, rows)
        observer = Transcript(store, record)
        pending = observer.observe(payload)
        assert pending['pending'] and pending['last_step'] == 16
        rows[17].update(status='DONE', content='A much longer in-place native completion.')
        source_at(tmp_path, record, rows)
        resumed = observer.observe(payload)
        assert resumed['ok'] and not resumed.get('continuity_lost') and resumed['last_step'] == 17
    finally:
        store.db.close()


def test_bound_context_and_delivery_visibility(tmp_path):
    store = Store(tmp_path / 'store')
    try:
        a, b = record_at(tmp_path), record_at(tmp_path, generation=2)
        for record in (a, b):
            store.agy_put('execution', record['host_uuid'], record)
        delivery = Delivery(store, a)
        before = context_report(store, a, delivery, now=1000)
        assert before['occupancy'] is None and not before['ok']
        assert before['delivery']['results'] == []
        assert before['delivery']['latest_batch_count'] == 0
        coverage = a.pop('hook_coverage')
        unknown = context_report(store, a, delivery, now=1000)['delivery']
        assert unknown['results'] == [] and not unknown['complete']
        a['hook_coverage'] = coverage
        payload = source_at(tmp_path, a, [model_row()])
        source = Transcript(store, a).observe(payload, arrival=900)
        assert source['ok']
        report = context_report(store, a, delivery, now=1000)
        assert report['ok'] and report['occupancy'] == 120
        assert report['output_tokens'] == 7 and report['occupancy'] != 127
        assert report['reported_window'] == 1048576
        assert report['planning_reference']['tokens'] == 498303
        assert report['advisory']['target_tokens'] == int(498303 * .90)
        assert report['age_seconds'] == 100
        assert report['source_timestamp'] == '2026-12-05T06:00:00Z'
        assert report['clock']['utc'] != report['source_timestamp']
        assert report['clock']['new_york'].endswith('-05:00')
        assert report['effective_compaction_threshold'] is None
        assert context_report(store, b, Delivery(store, b))['occupancy'] is None
        assert report['generation'] == 1 and report['native_session_id'] == a['native_session_id']
        delivery.failure({'conversationId': a['native_session_id'],
                          'toolCall': {'name': 'mcp_workflowy_node', 'id': 'call missing'}},
                         'missing native original', 1)
        pending = context_report(store, a, delivery)
        assert not pending['delivery']['complete']
        assert pending['delivery']['results'][0]['state'] == 'incomplete'
        assert pending['delivery']['required_incomplete']
        assert set(pending['delivery']['results'][0]) == {
            'result_id', 'tool_call_id', 'tool_name', 'state', 'reason',
            'source_bytes', 'observation_pending'}
        failed = delivery.results()[0]
        failed.update(state='delivered', proof={'delivered': True, 'range_occurrences': []})
        delivery.put(failed)
        settled = context_report(store, a, delivery)['delivery']
        assert settled['results'] == [] and settled['complete']
        assert settled['latest_batch_count'] == 1 and settled['total_results'] == 1
        assert delivery.report()['results'][0]['proof']['delivered']
        a.pop('reported_window')
        assert context_report(store, a, delivery)['reported_window'] is None
    finally:
        store.db.close()


@pytest.mark.parametrize('fault', ['partial', 'prefix', 'replacement', 'foreign', 'cropped',
                                   'model', 'negative', 'missing usage', 'old generation', 'step gap'])
def test_unavailable_sources_never_zero_or_foreign(tmp_path, fault):
    store = Store(tmp_path / 'store')
    try:
        record = record_at(tmp_path)
        payload = source_at(tmp_path, record, [model_row()])
        observer = Transcript(store, record)
        assert observer.observe(payload)['ok']
        path = Path(payload['transcriptPath'])
        original = path.read_bytes()
        if fault == 'partial':
            with path.open('ab') as file:
                file.write(b'{"step_index":2')
        elif fault == 'prefix':
            path.write_bytes(path.read_bytes().replace(b'fixture answer', b'changed answer'))
        elif fault == 'replacement':
            other = path.with_suffix('.new')
            other.write_bytes(path.read_bytes())
            other.replace(path)
        elif fault == 'foreign':
            payload['conversationId'] = str(uuid.uuid4())
        elif fault == 'cropped':
            payload['transcriptPath'] = str(path.with_name('transcript.jsonl'))
        elif fault in ('model', 'negative', 'missing usage', 'step gap'):
            row = model_row(3 if fault == 'step gap' else 2)
            if fault == 'model':
                row['model'] = 'another native model'
            elif fault == 'negative':
                row['input_tokens'] = -1
            else:
                row.pop('cache_read_tokens')
            with path.open('ab') as file:
                file.write((json.dumps(row) + '\n').encode())
        elif fault == 'old generation':
            record['generation'] = 2
            observer = Transcript(store, record)
            # A new generation has no copied native usage, even with the same native id.
            assert context_report(store, record, Delivery(store, record))['occupancy'] is None
            return
        observer.observe(payload)
        result = context_report(store, record, Delivery(store, record))
        assert result['ok'] is False and result['occupancy'] is None
        assert result['reason'] and result['input_tokens'] is None
        if fault == 'model':
            from claude_headless.antigravity import work_status
            assert record['native_model_mismatch']['actual'] == 'another native model'
            # H2.1-wire: P2 §3.3 unknown-turn/work rules precede the model-mismatch fault (rule 10).
            assert work_status(record, Delivery(store, record).report())['phase'] == 'unknown'
        if fault == 'prefix':
            path.write_bytes(original)
            assert observer.observe(payload)['continuity_lost']
            assert context_report(store, record, Delivery(store, record))['occupancy'] is None
    finally:
        store.db.close()


def test_checkpoint_changes_epoch_and_never_claims_old_residency(tmp_path):
    store = Store(tmp_path / 'store')
    try:
        record = record_at(tmp_path)
        payload = source_at(tmp_path, record, [model_row(), {
            'step_index': 2, 'status': 'DONE', 'source': 'SYSTEM', 'type': 'CHECKPOINT',
            'content': 'native summary'}])
        source = Transcript(store, record).observe(payload)
        assert source['ok'] and record['context_epoch'] == 1
        result = context_report(store, record, Delivery(store, record))
        assert result['occupancy'] is None and 'epoch' in result['reason']
    finally:
        store.db.close()


def test_context_adapter_empty_schema_and_private_generation(tmp_path):
    seen = []
    bound = {'execution_id': 'agy-' + str(uuid.uuid4()), 'generation': 3, 'binding': 'secret fixture token'}
    initialized = agy_context_mcp.handle({'id': 0, 'method': 'initialize',
                                        'params': {'protocolVersion': '2025-03-26'}}, bound, '/unused')
    assert initialized['result']['protocolVersion'] == '2025-03-26'

    def call(method, **params):
        seen.append((method, params))
        return {'ok': False, 'reason': 'first invocation unavailable', 'delivery': {'results': []}}

    tools = agy_context_mcp.handle({'id': 1, 'method': 'tools/list'}, bound, '/unused')
    assert tools['result']['tools'][0]['inputSchema'] == {
        'type': 'object', 'properties': {}, 'additionalProperties': False}
    good = {'id': 2, 'method': 'tools/call', 'params': {'name': 'context_status', 'arguments': {}}}
    answer = agy_context_mcp.handle(good, bound, '/unused', call=call)
    assert seen == [('antigravity', {'operation': 'context', **bound})]
    assert answer['result']['structuredContent']['delivery']['results'] == []
    for args in ({'session': 'another'}, {'threshold': .2}, None, [], 'anything'):
        bad = copy.deepcopy(good)
        bad['params']['arguments'] = args
        assert 'error' in agy_context_mcp.handle(bad, bound, '/unused', call=call)
    assert len(seen) == 1


def test_completed_generic_error_is_a_tool_fact_not_a_model_usage_call(tmp_path):
    store = Store(tmp_path / 'store')
    try:
        record = record_at(tmp_path)
        rows = [model_row(), {'step_index': 2, 'status': 'ERROR', 'source': 'MODEL',
                             'type': 'GENERIC', 'content': 'synthetic ordinary tool error',
                             'input_tokens': 999999, 'cache_read_tokens': 999999, 'output_tokens': 999999}]
        payload = source_at(tmp_path, record, rows)
        observer = Transcript(store, record)
        source = observer.observe(payload)
        assert source['ok'] and not source['pending'] and source['last_step'] == 2
        assert observer.rows()[-1]['status'] == 'ERROR'
        assert observer.rows()[-1]['content_texts'] == ['synthetic ordinary tool error']
        report = context_report(store, record, Delivery(store, record))
        assert report['ok'] and report['occupancy'] == 120
        assert report['invocation']['step_index'] == 1
        with Path(payload['transcriptPath']).open('ab') as file:
            file.write((json.dumps(model_row(3, input_tokens=200)) + '\n').encode())
        assert observer.observe(payload)['last_step'] == 3
        assert context_report(store, record, Delivery(store, record))['occupancy'] == 220
        # ERROR on a model response must not become a completed usage invocation.
        with Path(payload['transcriptPath']).open('ab') as file:
            file.write((json.dumps(model_row(4, status='ERROR')) + '\n').encode())
        bad = observer.observe(payload)
        # W1-F3 P2a: a MODEL ERROR is a terminal tool fact, admitted without becoming a usage call.
        assert bad['ok'] and not bad['pending']
        assert context_report(store, record, Delivery(store, record))['occupancy'] == 220
        assert observer.rows()[-1]['step_index'] == 4
    finally:
        store.db.close()


@pytest.mark.parametrize('tail', ['RUNNING', 'partial JSON'])
def test_pending_frontier_commits_only_stable_rows_and_resumes_without_a_gap(tmp_path, tail):
    store = Store(tmp_path / 'store')
    try:
        record = record_at(tmp_path)
        payload = source_at(tmp_path, record, [model_row()])
        observer = Transcript(store, record)
        assert observer.observe(payload)['ok']
        path = Path(payload['transcriptPath'])
        stable = {'step_index': 2, 'status': 'DONE', 'type': 'GENERIC',
                  'source': 'MODEL', 'content': 'synthetic completed tool result'}
        running = {**stable, 'step_index': 3, 'status': 'RUNNING', 'content': 'mutable'}
        with path.open('ab') as file:
            file.write((json.dumps(stable) + '\n').encode())
            if tail == 'RUNNING':
                file.write((json.dumps(running) + '\n' + json.dumps(model_row(4)) + '\n').encode())
            else:
                file.write(b'{"step_index":3')
        pending = observer.observe(payload)
        assert not pending['ok'] and pending['pending'] and pending['prefix_ok']
        assert not pending.get('continuity_lost') and pending['last_step'] == 2
        assert [row['step_index'] for row in observer.rows()] == [0, 1, 2]
        retained = Path(pending['capture_path']).read_bytes()
        assert retained == path.read_bytes()[:pending['offset']]
        assert hashlib.sha256(retained).hexdigest() == pending['prefix_sha256']
        assert context_report(store, record, Delivery(store, record))['occupancy'] is None
        # Native completion may rewrite every uncommitted byte and its offsets.
        completed = {**running, 'status': 'DONE', 'content': 'a longer completed native tool result'}
        path.write_bytes(retained + (json.dumps(completed) + '\n' +
                                    json.dumps(model_row(4, input_tokens=200)) + '\n').encode())
        resumed = observer.observe(payload)
        assert resumed['ok'] and not resumed['pending'] and resumed['last_step'] == 4
        assert [row['step_index'] for row in observer.rows()] == [0, 1, 2, 3, 4]
        assert context_report(store, record, Delivery(store, record))['occupancy'] == 220
        assert Path(resumed['capture_path']).read_bytes() == path.read_bytes()
    finally:
        store.db.close()


def test_unavailable_continuity_lost_is_typed_not_word_matched(tmp_path):
    store = Store(tmp_path / 'store')
    try:
        record = record_at(tmp_path)
        observer = Transcript(store, record)
        # Words in reason alone never set continuity_lost when typed flag is False.
        not_lost = observer.unavailable(
            'prefix continuity file was replaced repeat or reorder capture differs step gap',
            continuity_lost=False)
        assert not not_lost.get('continuity_lost')
        assert not not_lost.get('committed_prefix_intact')

        # Typed continuity_lost=True sets the flag regardless of reason wording.
        lost = observer.unavailable(
            'arbitrary internal reason', continuity_lost=True,
            committed_prefix_intact=True, committed_last_step=5)
        assert lost['continuity_lost'] is True
        assert lost['committed_prefix_intact'] is True
        assert lost['committed_last_step'] == 5
    finally:
        store.db.close()


def test_background_task_and_settlement_typed_fields_beat_text_fallback(tmp_path):
    store = Store(tmp_path / 'store')
    try:
        native = '00000000-0000-4000-8000-000000000001'
        record = record_at(tmp_path, native=native)
        observer = Transcript(store, record)
        expected_task = native + '/task-17'

        # Typed task_id on GENERIC RUNNING matches even when content wording changed completely.
        rows = background_rows()
        rows[17] = {**rows[17], 'task_id': expected_task, 'content': 'Completely reworded async notice.'}
        rows[18].update(status='RUNNING', content='An ordinary mutable tool result.')
        # Typed task_id + outcome on SYSTEM_MESSAGE DONE settles even with reworded content.
        rows[20] = {**rows[20], 'task_id': expected_task, 'outcome': 'cancelled',
                    'content': 'Completely reworded task completion.'}
        payload = source_at(tmp_path, record, rows)
        pending = observer.observe(payload)
        assert pending['pending'] and pending['last_step'] == 17
        entry = next(e for e in store.agy_records('native', record['host_uuid'])
                     if e['normalized']['step_index'] == 17)
        assert entry['background_settlement']['kind'] == 'matching task completion'
        assert entry['background_settlement']['outcome'] == 'was canceled'
        assert entry['background_settlement']['step_index'] == 20

        # Mismatched typed task_id never falls through to legacy text.
        bad_start = {**background_rows()[17], 'task_id': 'foreign/task-17'}
        assert observer.background_task(bad_start) is None

        # Mismatched typed completion task_id or non-terminal outcome never falls through to legacy text.
        store2 = Store(tmp_path / 'store2')
        try:
            record2 = record_at(tmp_path, native=native)
            observer2 = Transcript(store2, record2)
            rows2 = background_rows()
            rows2[18].update(status='RUNNING', content='An ordinary mutable tool result.')
            rows2[20] = {**rows2[20], 'task_id': 'foreign/task-17', 'outcome': 'finished'}
            payload2 = source_at(tmp_path / 'other', record2, rows2)
            pending2 = observer2.observe(payload2)
            assert pending2['pending'] and pending2['last_step'] == 16
        finally:
            store2.db.close()
    finally:
        store.db.close()


def test_p22_system_message_task_completion_persisted_on_native_entries(tmp_path):
    store = Store(tmp_path / 'store')
    try:
        native = '00000000-0000-4000-8000-000000000001'
        record = record_at(tmp_path, native=native)
        observer = Transcript(store, record)
        rows = background_rows()
        payload = source_at(tmp_path, record, rows)
        assert observer.observe(payload)['ok']
        comp_entry = next(e for e in store.agy_records('native', record['host_uuid'])
                          if e['normalized']['step_index'] == 20)
        assert comp_entry['task_completion'] == {
            'task_id': native + '/task-17',
            'outcome': 'finished',
            'step_index': 20,
            'cursor': comp_entry['normalized']['cursor'],
        }
        # Non-completion rows have no task_completion field
        start_entry = next(e for e in store.agy_records('native', record['host_uuid'])
                           if e['normalized']['step_index'] == 17)
        assert 'task_completion' not in start_entry
    finally:
        store.db.close()
