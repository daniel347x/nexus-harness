"""P1 local artifact, callback, queue and crash-commit ownership tests.

The tiny injected pure seam in the owner test is deliberately a recording fake,
not a production codec or verifier. The separate actual-P3 test runs only when
the Conductor has integrated P3's modules into this worktree.
"""
import copy
import hashlib
import json
from pathlib import Path
import sys
import types

import pytest

from claude_headless.agy_context import Transcript
from claude_headless.agy_delivery import Delivery, canonical, retained_reference, sha, workflowy_call
from claude_headless.store import Store
from test_agy_context import model_row, record_at, source_at


def post(tmp_path, record, body=b'alpha', *, call='call alpha', step=2, notice=''):
    root = tmp_path / 'native' / record['native_session_id']
    path = root / '.system_generated' / 'steps' / str(step) / 'output.txt'
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(body)
    banner = ("The tool's output was truncated due to being too long. You can find the full output "
              f"in a file at {path.as_uri()}.\n\nHere is a preview with the middle of the output truncated:\n"
              "preview only")
    return {'hookEventName': 'PostToolUse', 'conversationId': record['native_session_id'],
            'artifactDirectoryPath': str(root), 'transcriptPath': str(root / '.system_generated/logs/transcript_full.jsonl'),
            'toolCall': {'id': call, 'name': 'mcp_workflowy_node', 'args': {'verb': 'read', 'params': {}}},
            'stepIdx': step, 'error': '', 'result': notice + banner}


@pytest.fixture
def recording_pure(monkeypatch):
    codec, evidence = types.ModuleType('codec recording fake'), types.ModuleType('evidence recording fake')
    calls = []

    def partition(raw, budget=6000):
        assert raw in (b'alpha', b'bravo', b'late', b'changed')
        return [{'index': 0, 'start': 0, 'end': len(raw), 'sha256': sha(raw), 'text': raw.decode()}]

    def render(origin, chunks):
        calls.append(('render', copy.deepcopy(origin)))
        return ['recording fake envelope: ' + origin['result_id'] + ': ' + c['text'] for c in chunks]

    state = {'state': 'accepted', 'accepted': True, 'delivered': False,
             'reason': 'recording fake acceptance', 'range_occurrences': [], 'native_order': [],
             'next_invocation': None, 'intervening_checkpoint': None,
             'reconstructed_bytes': 5, 'reconstructed_sha256': sha(b'alpha')}

    def verify(origin, chunks, rows, after_step):
        calls.append(('verify', copy.deepcopy(origin), after_step))
        return copy.deepcopy(state)

    codec.partition_utf8, codec.render_chunks = partition, render
    evidence.verify_native_delivery = verify
    monkeypatch.setitem(sys.modules, 'claude_headless.agy_result_codec', codec)
    monkeypatch.setitem(sys.modules, 'claude_headless.agy_delivery_evidence', evidence)
    return calls, state


def test_commit_boundaries_and_multiple_results(tmp_path, recording_pure):
    calls, proof = recording_pure
    root = tmp_path / 'store'
    store = Store(root)
    record = record_at(tmp_path)
    owner = Delivery(store, record)
    alpha, bravo = post(tmp_path, record), post(tmp_path, record, b'bravo', call='call bravo', step=3)
    try:
        pointer = owner.retain(alpha, 10)
        assert 'retained, not yet delivered' in pointer['overwriteResult']
        assert owner.retain(alpha, 11) == pointer
        owner.retain(bravo, 12)
        assert len(owner.results()) == 2
        assert all(r['state'] == 'retained' for r in owner.results())
        assert all(Path(r['artifact_path']).read_bytes() in (b'alpha', b'bravo') for r in owner.results())
        # Crash after source retention: the same Store reopens and adopts both records.
        store.db.close()
        store = Store(root)
        owner = Delivery(store, record)
        callback = {'conversationId': record['native_session_id'], 'initialNumSteps': 4, 'invocationNum': 1}
        response = owner.prepare(callback, 'callback one', continuity={'ok': True, 'offset': 100}, watermark=12)
        assert len(response['injectSteps']) == 2
        batch = store.agy_get('batch', record['host_uuid'], 'callback one')
        assert [store.agy_get('result', record['host_uuid'], rid)['tool_call_id'] for rid in batch['result_ids']] == [
            'call alpha', 'call bravo']
        assert batch['response'] == response
        # Crash after plan: exact duplicate callback uses that response, not another batch.
        store.db.close()
        store = Store(root)
        owner = Delivery(store, record)
        assert owner.prepare(callback, 'callback one', continuity={'ok': True}, watermark=99) == response
        assert len(store.agy_records('batch', record['host_uuid'])) == 1
        assert all(r['state'] == 'prepared' for r in owner.results())
        owner.emitted('callback one', sha(canonical(response).encode()), 1000)
        assert all(r['state'] == 'emitted' for r in owner.results())
        assert all(not r.get('delivered_at_invocation') for r in owner.results())
        # A late completion is not added to the previous boundary.
        owner.retain(post(tmp_path, record, b'late', call='call late', step=4), 13)
        assert owner.prepare(callback, 'callback one', continuity={'ok': True}, watermark=99) == response
        later = owner.prepare({**callback, 'initialNumSteps': 5, 'invocationNum': 2},
                              'callback two', continuity={'ok': True}, watermark=13)
        assert len(later['injectSteps']) == 1
        # Acceptance has no consuming invocation and therefore is never delivered.
        owner.reconcile([], {'ok': True})
        assert all(r['state'] == 'accepted' for r in owner.results())
        assert not owner.report()['complete']
        proof.update(state='delivered', delivered=True, next_invocation={'cursor': 'native proof',
                     'step_index': 20, 'model': 'gemini-4-neon-xhigh'}, reason='recording fake consumed boundary')
        owner.reconcile([], {'ok': True})
        historical = copy.deepcopy(owner.results()[0]['delivered_at_invocation'])
        assert owner.report()['complete']
        # Later compaction changes current residency without erasing historical delivery.
        owner.reconcile([{'type': 'CHECKPOINT', 'step_index': 21}], {'ok': True})
        assert all(r['state'] == 'compacted' for r in owner.results())
        assert owner.results()[0]['delivered_at_invocation'] == historical
        owner.reconcile([], {'ok': False, 'reason': 'lost prefix continuity'})
        assert all(r['state'] == 'unknown' for r in owner.results())
        assert owner.results()[0]['delivered_at_invocation'] == historical
        assert calls
    finally:
        store.db.close()


def test_reference_notice_missing_original_error_and_foreign_paths(tmp_path):
    store = Store(tmp_path / 'store')
    record = record_at(tmp_path)
    try:
        owner = Delivery(store, record)
        payload = post(tmp_path, record, notice='Note: Tool arguments were modified: params.\n\n')
        assert retained_reference(payload)[0].read_bytes() == b'alpha'
        assert not workflowy_call({'name': 'mcp_diagnostic_get_fixture', 'args': {}})
        assert workflowy_call({'name': 'call_mcp_tool', 'args': {'ServerName': 'workflowy', 'ToolName': 'node'}})
        assert not workflowy_call({'name': 'call_mcp_tool', 'args': {'ServerName': 'other'}})
        payload.pop('error')
        payload['result'] = 'small complete error text'
        owner.retain(payload, 1)
        assert owner.results()[0]['original_error'] == {'state': 'unknown', 'native_error': None}
        bad = post(tmp_path, record, call='missing source', step=3)
        retained_reference(bad)[0].unlink()
        assert owner.retain(bad, 2) == {}
        assert owner.results()[-1]['state'] == 'incomplete'
        wrong = post(tmp_path, record, call='wrong step', step=4)
        wrong['stepIdx'] = 5
        assert owner.retain(wrong, 3) == {}
        assert 'step' in owner.results()[-1]['reason']
        foreign = post(tmp_path, record, call='foreign conversation', step=6)
        foreign['conversationId'] = 'another native identity'
        assert owner.retain(foreign, 4) == {}
        assert owner.results()[-1]['state'] == 'incomplete'
    finally:
        store.db.close()


def test_non_workflowy_outputs_keep_native_behavior(tmp_path):
    store = Store(tmp_path / 'store')
    record = record_at(tmp_path)
    try:
        owner = Delivery(store, record)
        payload = post(tmp_path, record)
        payload['toolCall']['name'] = 'run_command'
        assert owner.retain(payload, 1) == {}
        result = owner.results()[0]
        assert result['route'] == 'native preview' and not result['required']
        assert result['state'] == 'retained' and not result.get('pointer')
        assert owner.report()['complete']  # No whole-text claim is made for this native result.
    finally:
        store.db.close()


def test_same_call_changed_source_is_not_an_overwrite(tmp_path, recording_pure):
    store = Store(tmp_path / 'store')
    record = record_at(tmp_path)
    try:
        owner = Delivery(store, record)
        first = post(tmp_path, record)
        owner.retain(first, 1)
        original = owner.results()[0]
        changed = post(tmp_path, record, b'changed')
        assert owner.retain(changed, 2) == {}
        assert len(owner.results()) == 2
        assert Path(original['artifact_path']).read_bytes() == b'alpha'
        assert owner.results()[0]['state'] == 'unknown'
        assert owner.results()[1]['state'] == 'incomplete'
    finally:
        store.db.close()


def test_actual_p3_boundary(tmp_path):
    """Run after P3 integration; no fake or copied codec substitutes for its actual proof."""
    pytest.importorskip('claude_headless.agy_result_codec', reason='P3 is an independently owned dependency')
    pytest.importorskip('claude_headless.agy_delivery_evidence', reason='P3 is an independently owned dependency')
    from claude_headless.agy_result_codec import render_chunks
    store = Store(tmp_path / 'store')
    record = record_at(tmp_path)
    try:
        owner = Delivery(store, record)
        owner.retain(post(tmp_path, record, b'a' * 14000), 1)
        owner.retain(post(tmp_path, record, ('é\r\n' * 4000).encode(), call='call unicode', step=3), 2)
        response = owner.prepare({'initialNumSteps': 4, 'invocationNum': 1}, 'actual pure batch',
                                 continuity={'ok': True}, watermark=2)
        rows = [{'cursor': f'native:{i}', 'step_index': i, 'type': 'USER_INPUT', 'source': 'SYSTEM_SDK',
                 'content_texts': ['<USER_REQUEST>\n' + item['userMessage'] + '\n</USER_REQUEST>'], 'model': None}
                for i, item in enumerate(response['injectSteps'], 4)]
        rows.append({'cursor': 'consuming invocation', 'step_index': len(rows) + 4,
                     'type': 'PLANNER_RESPONSE', 'source': 'MODEL', 'content_texts': [],
                     'model': 'gemini-4-neon-xhigh'})
        owner.reconcile(rows, {'ok': True})
        assert owner.report()['complete']
        assert all(r['proof']['delivered'] and r['proof']['reconstructed_sha256'] == r['source_sha256']
                   for r in owner.results())
    finally:
        store.db.close()
