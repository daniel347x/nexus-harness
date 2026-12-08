"""Fork delivery classification at a verified prefix with an uncommitted frontier."""
import copy
import uuid

import pytest

from claude_headless.agy_context import Transcript
from claude_headless.agy_delivery import Delivery
from claude_headless.agy_lifecycle import snapshot_fork_provenance
from claude_headless.store import Store
from test_agy_context import model_row, record_at, source_at
from test_agy_delivery import post


@pytest.mark.parametrize('route', ['inline', 'injected'])
def test_post_delivery_checkpoint_keeps_success_with_summary_only_residency(tmp_path, route, monkeypatch):
    """The real proof and lifecycle owners distinguish delivery from current residency."""
    import oc_agy
    from claude_headless.antigravity import phase
    store = Store(tmp_path / 'store')
    try:
        record, owner, observer, _ = pending_delivery(tmp_path, store, route)
        rows = observer.rows()
        receipt = copy.deepcopy(owner.results()[0]['delivered_at_invocation'])
        rows.append({'cursor': 'later native checkpoint', 'step_index': rows[-1]['step_index'] + 1,
                     'type': 'CHECKPOINT', 'source': 'SYSTEM', 'content_texts': [], 'model': None})
        record['context_epoch'] = 1
        owner.reconcile(rows, {'ok': True})
        source = store.agy_get('source', record['host_uuid'], record['generation'])
        source.update(ok=True, pending=False)
        store.agy_put('source', record['host_uuid'], source, record['generation'])
        result = owner.results()[0]
        assert result['state'] == 'delivered' and result['residency'] == 'summary only'
        assert result['delivered_at_invocation'] == receipt
        report = owner.report()
        assert report['complete'] and not report['required_incomplete']
        record.update(own_turn='idle', active_response=None, pending_inputs=[],
                      tasks={'coverage': 'complete', 'items': []}, wake_pending=False, fully_idle=True,
                      final_response={'stopReason': 'end_turn'}, delivery=report)
        record['phase'] = phase(record, report)
        assert record['phase'] == 'done'
        monkeypatch.setattr(oc_agy, 'state', lambda *a: record)
        monkeypatch.setattr(oc_agy, '_owned_watches', lambda _: 0)
        monkeypatch.setattr(oc_agy, 'turn_reply', lambda *a: {'completed': True, 'text': 'The completed report.'})
        assert oc_agy.wait_turn(record['execution_id'], host=object(), max_s=0, out=lambda _: None) == 0
    finally:
        store.db.close()


def test_inline_checkpoint_before_consumption_remains_incomplete(tmp_path):
    store = Store(tmp_path / 'store')
    try:
        record = record_at(tmp_path)
        owner = Delivery(store, record)
        payload = post(tmp_path, record, step=1)
        payload['result'] = 'The complete inline result.'
        owner.retain(payload, 1)
        rows = [
            {'cursor': 'inline boundary', 'step_index': 1, 'type': 'GENERIC', 'source': 'MODEL',
             'content_texts': [payload['result']], 'model': None},
            {'cursor': 'intervening checkpoint', 'step_index': 2, 'type': 'CHECKPOINT', 'source': 'SYSTEM',
             'content_texts': [], 'model': None},
            {'cursor': 'later model', 'step_index': 3, 'type': 'PLANNER_RESPONSE', 'source': 'MODEL',
             'content_texts': [], 'model': 'gemini-4-neon-xhigh'},
        ]
        owner.reconcile(rows, {'ok': True})
        result = owner.results()[0]
        assert result['state'] == 'compacted' and not result.get('delivered_at_invocation')
        assert owner.report()['required_incomplete'] and not owner.report()['complete']
    finally:
        store.db.close()


def pending_delivery(tmp_path, store, route):
    """Use the actual insertion and transcript owners, not an invented delivered flag."""
    record = record_at(tmp_path)
    record['last_input_uuid'] = str(uuid.uuid4())
    owner = Delivery(store, record)
    observer = Transcript(store, record)
    payload = post(tmp_path, record, b'Complete fixture result.', step=1)
    if route == 'inline':
        payload['result'] = 'Complete fixture result.'
    response = owner.retain(payload, 1)
    rows = [
        {'step_index': 0, 'type': 'USER_INPUT', 'source': 'USER_EXPLICIT',
         'status': 'DONE', 'content': 'A bounded fixture task.'},
        {'step_index': 1, 'type': 'GENERIC', 'source': 'MODEL', 'status': 'DONE',
         'content': response.get('overwriteResult', payload['result'])},
    ]
    reference = source_at(tmp_path, record, rows)
    source = observer.observe(reference)
    if route == 'injected':
        insertion = owner.prepare({'initialNumSteps': 2}, 'fixture batch',
                                  continuity=source, watermark=1)
        first_step = len(rows)
        rows.extend({'step_index': first_step + i, 'type': 'USER_INPUT',
                     'source': 'SYSTEM_SDK', 'status': 'DONE', 'content': item['userMessage']}
                    for i, item in enumerate(insertion['injectSteps']))
    rows.append(model_row(len(rows)))
    source_at(tmp_path, record, rows)
    source = observer.observe(reference)
    owner.reconcile(observer.rows(), source)
    assert owner.results()[0]['state'] == 'delivered'
    assert owner.report()['complete']
    rows.append({'step_index': len(rows), 'type': 'GENERIC', 'source': 'MODEL',
                 'status': 'RUNNING', 'content': 'The creating command is still running.'})
    source_at(tmp_path, record, rows)
    source = observer.observe(reference)
    owner.reconcile(observer.rows(), source)
    assert source['pending'] and source['prefix_ok'] and not source['ok']
    assert not source.get('continuity_lost')
    result = owner.results()[0]
    assert result['state'] == 'delivered' and result['observation_pending']
    assert owner.report()['required_incomplete']  # Current residency is still qualified.
    return record, owner, observer, source


@pytest.mark.parametrize('route', ['inline', 'injected'])
def test_fork_keeps_delivery_proven_inside_pending_prefix(tmp_path, route):
    store = Store(tmp_path / 'store')
    try:
        record, owner, _, source = pending_delivery(tmp_path, store, route)
        before = copy.deepcopy(owner.results())
        provenance, unresolved = snapshot_fork_provenance(store, record, str(uuid.uuid4()))
        assert provenance['inherited_delivered_count'] == 1
        assert unresolved == []
        assert provenance['source_continuity_ok'] is False
        assert provenance['source_prefix_ok'] is True
        assert provenance['source_observation_pending'] is True
        summary = provenance['inherited_delivered_results'][0]
        assert summary['observation_pending_at_fork'] is True
        assert summary['inheritance_basis'] == 'delivery proved inside the committed native prefix'
        assert summary['delivered_at_invocation']['step_index'] <= source['last_step']
        assert owner.results() == before  # The snapshot never changes parent facts.
        assert owner.report()['required_incomplete']  # No false parent completion either.
    finally:
        store.db.close()


@pytest.mark.parametrize('fault', [
    'unknown', 'incomplete', 'compacted', 'retained', 'missing consuming receipt',
    'foreign invocation', 'wrong conversation', 'wrong epoch', 'unverified prefix',
    'lost continuity',
])
def test_pending_fork_does_not_qualify_unproved_delivery(tmp_path, fault):
    store = Store(tmp_path / 'store')
    try:
        record, owner, _, source = pending_delivery(tmp_path, store, 'inline')
        result = owner.results()[0]
        if fault in ('unknown', 'incomplete', 'compacted', 'retained'):
            result['state'] = fault
        elif fault == 'missing consuming receipt':
            result.pop('delivered_at_invocation')
        elif fault == 'foreign invocation':
            result['delivered_at_invocation']['cursor'] += '-not-the-committed-row'
        elif fault == 'wrong conversation':
            result['native_session_id'] = str(uuid.uuid4())
        elif fault == 'wrong epoch':
            result['context_epoch'] += 1
        elif fault == 'unverified prefix':
            source['prefix_ok'] = False
        elif fault == 'lost continuity':
            source['continuity_lost'] = True
        owner.put(result)
        store.agy_put('source', record['host_uuid'], source, record['generation'])
        before = copy.deepcopy(owner.results())
        provenance, unresolved = snapshot_fork_provenance(store, record, str(uuid.uuid4()))
        assert provenance['inherited_delivered_count'] == 0
        assert unresolved and all(item['required'] for item in unresolved)
        assert unresolved[0]['state'] == ('compacted' if fault == 'compacted' else 'unknown')
        assert owner.results() == before
    finally:
        store.db.close()


def test_fresh_child_unknown_remains_required_after_qualified_inheritance(tmp_path):
    store = Store(tmp_path / 'store')
    try:
        parent, _, _, _ = pending_delivery(tmp_path, store, 'injected')
        child = record_at(tmp_path / 'child')
        provenance, unresolved = snapshot_fork_provenance(store, parent, child['host_uuid'])
        assert provenance['inherited_delivered_count'] == 1 and not unresolved
        owner = Delivery(store, child)
        owner.put({'result_id': 'fresh required result', 'state': 'unknown',
                   'required': True, 'reason': 'Fresh native delivery is unproved.'})
        report = owner.report()
        assert report['required_incomplete']
        assert report['incomplete_result_ids'] == ['fresh required result']
        assert not report['complete']
    finally:
        store.db.close()
