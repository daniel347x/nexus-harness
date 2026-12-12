"""C1b: only the model's MCP payloads shrink; shared host evidence stays lossless."""
import copy
import json
from types import SimpleNamespace
import uuid

import pytest

import agy_context_mcp
from claude_headless import agy_context, agy_reads
from claude_headless.agy_context import Transcript, context_report
from claude_headless.agy_delivery import Delivery
from claude_headless.store import Store
from test_agy_context import model_row, record_at, source_at


def encoded(value):
    return json.dumps(value, ensure_ascii=False).encode('utf-8')


def mcp_result(report, *, use_client=False, monkeypatch=None):
    bound = {'execution_id': report.get('execution_id', 'agy-fixture'),
             'generation': report.get('generation', 1), 'binding': 'private fixture binding'}
    calls = []

    def call(method, **params):
        calls.append((method, params))
        return report

    if use_client:
        monkeypatch.setattr(agy_context_mcp, 'Client', lambda socket: SimpleNamespace(call=call))
    answer = agy_context_mcp.handle(
        {'id': 1, 'method': 'tools/call', 'params': {'name': 'context_status', 'arguments': {}}},
        bound, '/unused', call=None if use_client else call)
    assert 'error' not in answer, answer
    assert calls == [('antigravity', {'operation': 'context', **bound,
                                     **({'connect_wait': True} if use_client else {})})]
    result = answer['result']
    assert json.loads(result['content'][0]['text']) == result['structuredContent']
    assert result['isError'] is (not report.get('ok', False))
    return result


@pytest.fixture
def host_case(tmp_path, monkeypatch):
    """Real Store/report functions, with deterministic diagnostic paths and clocks for byte measurements."""
    store = Store(tmp_path / 'store')
    record = record_at(tmp_path, native='00000000-0000-4000-8000-000000000002')
    record.update(host_uuid='00000000-0000-4000-8000-000000000001',
                  execution_id='agy-00000000-0000-4000-8000-000000000001')
    try:
        payload = source_at(tmp_path, record, [model_row()])
        source = Transcript(store, record).observe(payload, arrival=900)
        native_root = '/home/fixture/.gemini/antigravity/brain/' + record['native_session_id']
        capture_root = ('/home/fixture/.local/state/opencode-companion/claude-headless/antigravity/' +
                        record['host_uuid'] + '/generation-1')
        source.update(path=native_root + '/.system_generated/logs/transcript_full.jsonl',
                      artifact_root=native_root, capture_path=capture_root + '/transcript.bin',
                      file_identity={'st_dev': 1, 'st_ino': 2}, reconciled=True,
                      reconciled_through_step=1)
        store.agy_put('source', record['host_uuid'], source, record['generation'])
        monkeypatch.setattr(agy_context, 'time', SimpleNamespace(time=lambda: 1000))
        yield store, record, Delivery(store, record, create=False)
    finally:
        store.db.close()


def put_results(store, record, *, delivered=32, retained=0, pending=False):
    for i in range(delivered + retained):
        state = 'delivered' if i < delivered else 'retained'
        result = {
            'result_id': str(uuid.UUID(int=i + 1)), 'tool_call_id': f'call-{i:02d}',
            'tool_name': 'mcp_workflowy_node', 'required': True, 'state': state,
            'reason': 'native result consumption proved' if state == 'delivered' else 'awaiting native insertion',
            'source_bytes': 6000, 'source_sha256': 'c' * 64, 'completion_cursor': i,
            'batch_id': 'fixture latest batch', 'generation': record['generation'],
            'native_session_id': record['native_session_id'], 'context_epoch': 0,
            'observation_pending': pending, 'original_error': {'state': 'unknown', 'native_error': ''},
            'proof': {'accepted': state == 'delivered', 'delivered': state == 'delivered',
                      'range_occurrences': [{'index': 0, 'count': 1, 'cursors': ['fixture range']}]},
        }
        if pending:
            result['observation_reason'] = 'native parallel tool batch is still running'
        store.agy_put('result', record['host_uuid'], result, result['result_id'])
    if pending:
        source = store.agy_get('source', record['host_uuid'], record['generation'])
        source.update(ok=False, pending=True, reason='native parallel tool batch is still running')
        store.agy_put('source', record['host_uuid'], source, record['generation'])


@pytest.mark.parametrize('pending,retained', [(False, 0), (True, 2)], ids=['settled', 'mid-batch'])
def test_c1b_mcp_bytes_and_host_views_unchanged(host_case, pending, retained, record_property):
    store, record, delivery = host_case
    put_results(store, record, pending=pending, retained=retained)
    host_report = context_report(store, record, delivery)
    original = copy.deepcopy(host_report)
    before_text = encoded(host_report)
    before_compact = encoded(delivery.report(compact=True))
    before_full = encoded(delivery.report(compact=False))
    before_card = encoded(agy_reads.card_body(store, record))
    before_page = encoded(agy_reads.delivery_page(store.db, record['execution_id'], None, 100))
    store.db.execute('INSERT INTO agy_cards(host_uuid, version, body) VALUES (?, ?, ?)',
                     (record['host_uuid'], 1, before_card.decode('utf-8')))
    store.db.commit()
    before_store = list(store.db.iterdump())
    writes = store.db.total_changes

    result = mcp_result(host_report)
    projected = result['structuredContent']
    text = result['content'][0]['text'].encode('utf-8')
    structured = encoded(projected)
    assert text == structured
    assert len(text) < len(before_text)
    # Every top-level value except the two explicitly projected objects is exact.
    assert {k: v for k, v in projected.items() if k not in ('source', 'delivery')} == {
        k: v for k, v in original.items() if k not in ('source', 'delivery')}
    omitted = {'path', 'artifact_root', 'capture_path', 'file_identity', 'prefix_sha256', 'tail_sha256',
               'native_session_id', 'generation', 'context_epoch', 'last_model_invocation_json'}
    assert not omitted.intersection(projected['source'])
    assert projected['source'] == {k: v for k, v in original['source'].items() if k not in omitted}
    d = projected['delivery']
    assert {k: v for k, v in d.items() if k not in ('results', 'incomplete_result_ids', 'required_incomplete')} == {
        k: v for k, v in original['delivery'].items()
        if k not in ('results', 'incomplete_result_ids', 'required_incomplete')}
    assert len(d['results']) == retained
    assert [row['state'] for row in d['results']] == ['retained'] * retained
    assert d['incomplete_result_ids'] == [row['result_id'] for row in d['results']]
    assert d['required_incomplete'] is bool(retained)
    assert d['observation_pending'] is pending and d['complete'] is (not pending)
    assert d['total_results'] == 32 + retained and d['latest_batch_count'] == 32 + retained
    assert d['states'] == ({'delivered': 32, 'retained': 2} if pending else {'delivered': 32})
    if pending:
        assert d['observation_reason'] == 'native parallel tool batch is still running'
        assert len(original['delivery']['results']) == 34

    # Neither the argument nor any host/operator report, published card or Store row changes.
    assert host_report == original and encoded(host_report) == before_text
    assert encoded(context_report(store, record, delivery)) == before_text
    assert encoded(delivery.report(compact=True)) == before_compact
    assert encoded(delivery.report(compact=False)) == before_full
    assert encoded(agy_reads.card_body(store, record)) == before_card
    assert encoded(agy_reads.delivery_page(store.db, record['execution_id'], None, 100)) == before_page
    assert list(store.db.iterdump()) == before_store and store.db.total_changes == writes
    for name, value in (
            ('before_text_bytes', len(before_text)), ('after_text_bytes', len(text)),
            ('before_structured_bytes', len(before_text)), ('after_structured_bytes', len(structured))):
        record_property(name, value)
    print(json.dumps({'case': 'mid-batch' if pending else 'settled',
                      'before_text_bytes': len(before_text), 'after_text_bytes': len(text),
                      'before_structured_bytes': len(before_text), 'after_structured_bytes': len(structured)}))


@pytest.mark.parametrize('state', ['retained', 'injected', 'incomplete', 'incomplete metadata',
                                  'unknown', 'unverified', 'compacted', 'error', 'delivered'])
def test_c1b_keeps_every_defect_or_original_error(state):
    row = {'result_id': 'required row', 'state': state, 'observation_pending': True,
           'reason': 'whole qualification ' * 100, 'tool_name': None, 'source_bytes': None}
    if state == 'delivered':
        row['original_error'] = {'state': 'error', 'native_error': 'complete original error ' * 100}
    report = {'ok': False, 'delivery': {
        'results': [row], 'incomplete_result_ids': [row['result_id']], 'required_incomplete': True,
        'complete': False, 'observation_pending': True, 'observation_reason': 'still running',
        'hook_coverage_known': False}}
    original = copy.deepcopy(report)
    assert mcp_result(report)['structuredContent'] == original
    assert report == original


def test_c1b_delivered_pending_only_keeps_global_incompleteness_and_missing_ids():
    dropped = {'result_id': 'delivered row', 'state': 'delivered', 'observation_pending': True}
    kept = {'result_id': 'retained row', 'state': 'retained', 'observation_pending': True}
    delivery = {'results': [dropped, kept, None, {'state': 'unknown'}],
                'incomplete_result_ids': ['delivered row', 'retained row', 'missing row'],
                'required_incomplete': True, 'observation_pending': True,
                'observation_reason': 'still running', 'complete': False, 'hook_coverage_known': False}
    report = {'ok': False, 'delivery': delivery}
    projected = mcp_result(report)['structuredContent']['delivery']
    assert projected['results'] == [kept, None, {'state': 'unknown'}]
    assert projected['incomplete_result_ids'] == ['retained row', 'missing row']
    assert projected['required_incomplete'] and not projected['complete']
    # All rows delivered: the global observation still remains unfinished.
    report['delivery'] = {**delivery, 'results': [dropped], 'incomplete_result_ids': ['delivered row']}
    projected = mcp_result(report)['structuredContent']['delivery']
    assert projected['results'] == [] and projected['incomplete_result_ids'] == []
    assert not projected['required_incomplete'] and projected['observation_pending'] and not projected['complete']
    # An id whose row is entirely absent remains unresolved.
    report['delivery'] = {**delivery, 'results': [], 'incomplete_result_ids': ['missing row']}
    assert mcp_result(report)['structuredContent']['delivery']['incomplete_result_ids'] == ['missing row']
    # A delivered row without the pending qualifier is not this reduction's target.
    report['delivery'] = {**delivery, 'results': [{**dropped, 'observation_pending': False}],
                          'incomplete_result_ids': ['delivered row']}
    assert mcp_result(report)['structuredContent']['delivery']['results'] == report['delivery']['results']


def test_c1b_source_drops_only_internal_fields_and_equal_duplicates():
    report = {'ok': False, 'generation': 2, 'native_session_id': 'current native', 'context_epoch': 3,
              'source': {'generation': 1, 'native_session_id': 'prior native', 'context_epoch': 2,
                         'ok': False, 'pending': True, 'reason': 'unavailable source', 'reconciled': False,
                         'inline_awaiting_invocation': ['pending row'], 'offset': 9, 'observed_at': 100,
                         'prefix_ok': True, 'last_step': 4, 'reconciled_through_step': 3, 'path': '/private'}}
    original = copy.deepcopy(report)
    projected = mcp_result(report)['structuredContent']
    assert projected['source'] == {k: v for k, v in original['source'].items() if k != 'path'}
    assert report == original


@pytest.mark.parametrize('report', [{'ok': False}, {'ok': False, 'source': None, 'delivery': None},
                                  {'ok': False, 'source': 'unavailable', 'delivery': 'unavailable'}])
def test_c1b_absent_or_unavailable_views_stay_unchanged(report):
    assert mcp_result(report)['structuredContent'] == report


def test_c1b_projects_the_real_client_path_too(host_case, monkeypatch):
    store, record, delivery = host_case
    report = context_report(store, record, delivery)
    answer = mcp_result(report, use_client=True, monkeypatch=monkeypatch)
    assert 'path' not in answer['structuredContent']['source']
    assert 'path' in report['source']
