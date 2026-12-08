"""Stored Neon tool-step contract: synthetic native admission, hooks and retained originals.

No native process, account, production Store, browser or transcript reread is used
by the projection. The rig is also the integration fixture for the App consumer.
"""
import asyncio
import copy
import inspect
import json
from pathlib import Path
import sys
from types import SimpleNamespace
import uuid

import pytest

from claude_headless import agy_reads, lexical, reader
from claude_headless.agy_context import Transcript
from claude_headless.agy_delivery import Delivery, canonical, sha
from claude_headless.agy_result_codec import partition_utf8, render_chunks
from claude_headless.antigravity import Runtime
from claude_headless.host import Host
from claude_headless.store import Store
from test_agy_context import model_row, record_at, source_at
from test_agy_delivery import post


STAMP = '2026-12-06T06:00:00Z'
HUMAN = 'Please inspect the recorded tool activity.'
INTERMEDIATE = 'I will inspect these records first.'
FOLLOW_UP = 'One more tool request.'
FINAL = 'The recorded inspection is complete.'
INPUT_PROVENANCE = (
    'original tool arguments from the retained PreToolUse callback, canonical JSON '
    '(not native bytes or key order)')
ORIGINAL_PROVENANCE = (
    'retained original tool result; SHA-256 and size verified against its retention record; '
    'model receipt is not asserted')
HOST_CALL_FIELDS = {
    'block', 'id', 'name', 'nativeCallId', 'inputBytes', 'previewData',
    'status', 'outputBytes', 'outputSource'}
SNAPSHOT_FIELDS = {
    'schema_version', 'epoch', 'execution_id', 'host_uuid', 'execution_generation',
    'uuid', 'generation', 'native_session_id', 'step_index', 'time', 'recordSha256',
    'call', 'bodyLimit', 'input', 'inputProvenance', 'output', 'outputProvenance', 'outputFailure'}


def put_hook(rig, step, event, *, generation=1, tool_call=None):
    """Write the retained callback shape without starting a native hook owner."""
    payload = {
        'hookEventName': event, 'conversationId': rig.native, 'stepIdx': step,
        'toolCall': copy.deepcopy(rig.calls[step] if tool_call is None else tool_call)}
    if event == 'PostToolUse':
        payload['result'] = 'Synthetic callback result.'
    cursor = rig.store.agy_event(rig.sid, generation, 'native hook', {'event': event})
    raw = canonical(payload)
    key = sha(canonical([generation, cursor, raw]).encode())
    hook = {
        'callback_id': key, 'instance_id': 'synthetic callback', 'raw_sha256': sha(raw.encode()),
        'generation': generation, 'event': event, 'payload': payload, 'cursor': cursor,
        'state': 'observed', 'response_text': '{}'}
    rig.store.agy_put('hook', rig.sid, hook, key)
    return hook


def save_hook(rig, hook):
    rig.store.agy_put('hook', rig.sid, hook, hook['callback_id'])


def read_step(rig, step=2, **params):
    return agy_reads.tool_step_read(
        rig.store.db, rig.eid, native_session_id=rig.native, step_index=step, block=0, **params)


def page_step(rig, step=2):
    return next(row for row in agy_reads.events_page(rig.store.db, rig.eid)['rows']
                if row['native_session_id'] == rig.native and row['step_index'] == step)


def build_tool_rig(tmp_path):
    """Admit a real contiguous prefix, including a permuted batch and a sealed async start."""
    store = Store(tmp_path / 'tool-store')
    record = record_at(tmp_path)
    record.update(role='Manager', labels={'manager_session': '366-synthetic'},
                  first_launched_at=1796536800.0, recency=1796536800.0)
    store.agy_put('execution', record['host_uuid'], record)
    rig = SimpleNamespace(store=store, record=record, sid=record['host_uuid'],
                          eid=record['execution_id'], native=record['native_session_id'])
    rig.runtime = Runtime(SimpleNamespace(store=store))
    repeated = {'verb': 'read', 'params': {'node_handle': 'synthetic record', 'limit': 8}}
    rig.calls = {
        2: {'id': 'native-call-2', 'name': 'mcp_workflowy_node', 'args': repeated},
        3: {'id': 'native-call-3', 'name': 'mcp_workflowy_node', 'args': repeated},
        4: {'id': 'native-call-4', 'name': 'mcp_context_context_status', 'args': {}},
        5: {'id': 'native-call-5', 'name': 'run_command',
            'args': {'CommandLine': 'printf synthetic', 'Cwd': '/synthetic workspace'}},
        6: {'id': 'native-call-6', 'name': 'run_command',
            'args': {'CommandLine': 'synthetic background job', 'WaitMsBeforeAsync': 1, 'IsDaemon': False}},
        7: {'id': 'native-call-7', 'name': 'read_file', 'args': {'path': '/synthetic missing file'}},
    }
    # There is no running owner in this stored-only rig. Use the documented
    # retained shape, including real journal cursors, rather than a second hook handler.
    rig.hooks = {}
    for step in (7, 3, 2, 6, 5, 4):
        for event in ('PreToolUse', 'PostToolUse'):
            rig.hooks[step, event] = put_hook(rig, step, event)
    # PostToolUse may carry rewritten arguments. It must never supply Inspect input.
    changed = rig.hooks[5, 'PostToolUse']
    changed['payload']['toolCall']['args'] = {'CommandLine': 'rewritten shell invocation'}
    save_hook(rig, changed)

    rig.original = ('Synthetic original result. α\n' * 3).encode('utf-8')
    payload = post(tmp_path, record, rig.original, call='native-call-2', step=2)
    payload['toolCall'] = copy.deepcopy(rig.calls[2])
    rig.delivery = Delivery(store, record)
    pointer = rig.delivery.retain(payload, rig.hooks[2, 'PostToolUse']['cursor'])
    rig.retained = store.agy_records('result', rig.sid)[0]
    chunks = partition_utf8(rig.original, budget=len(rig.original) // 3)
    assert len(chunks) == 3
    rig.frames = render_chunks(rig.delivery.origin(rig.retained), chunks)
    rig.outputs = {
        2: pointer['overwriteResult'], 3: 'Repeated Workflowy inline output.',
        4: 'Synthetic context report.', 5: 'Synthetic completed command output.',
        6: 'Synthetic sealed background start.', 7: 'Synthetic tool error.',
        12: 'Synthetic invalid schema error.'}

    def tool(step, status='DONE', **extra):
        return {'step_index': step, 'status': status, 'type': 'GENERIC', 'source': 'MODEL',
                'content': rig.outputs[step], 'created_at': STAMP, **extra}

    rows = [
        {'step_index': 0, 'status': 'DONE', 'type': 'USER_INPUT', 'source': 'USER_EXPLICIT',
         'content': '<USER_REQUEST>\n' + HUMAN + '\n</USER_REQUEST>\nNative metadata.',
         'created_at': STAMP},
        model_row(1, content=INTERMEDIATE, created_at=STAMP,
                  thinking='Synthetic private planner thinking.',
                  tool_calls=[{'name': call['name'], 'args': call['args']}
                              for call in reversed(list(rig.calls.values()))]),
        # A complete native parallel permutation is admitted and then projected in step order.
        tool(4), tool(2), tool(5), tool(3),
        tool(6, 'RUNNING', task_id=rig.native + '/task-6'), tool(7, 'ERROR'),
        *[{'step_index': 8 + index, 'status': 'DONE', 'type': 'USER_INPUT', 'source': 'SYSTEM_SDK',
           'content': '<USER_REQUEST>\n' + frame + '\n</USER_REQUEST>', 'created_at': STAMP}
          for index, frame in enumerate(rig.frames)],
        model_row(11, content=FOLLOW_UP, created_at=STAMP,
                  tool_calls=[{'name': 'never infer this tool', 'args': repeated}]),
        tool(12, 'INVALID'),
        model_row(13, content=FINAL, created_at=STAMP),
        {'step_index': 14, 'status': 'DONE', 'type': 'SYSTEM_MESSAGE', 'source': 'SYSTEM',
         'task_id': rig.native + '/task-6', 'outcome': 'finished',
         'content': 'Synthetic later task completion.', 'created_at': STAMP},
        {'step_index': 15, 'status': 'DONE', 'type': 'THINKING', 'source': 'MODEL',
         'content': 'Synthetic private thinking row.', 'created_at': STAMP},
        {'step_index': 16, 'status': 'DONE', 'type': 'GENERIC', 'source': 'SYSTEM',
         'content': 'Synthetic system observation.', 'created_at': STAMP},
        {'step_index': 17, 'status': 'DONE', 'type': 'CHECKPOINT', 'source': 'SYSTEM',
         'content': 'Synthetic checkpoint.', 'created_at': STAMP},
    ]
    rig.source = source_at(tmp_path, record, rows)
    rig.transcript = Transcript(store, record)
    observed = rig.transcript.observe(rig.source)
    assert observed['ok'] and observed['last_step'] == 17, observed
    rig.raw_rows = rows

    def call(method, **params):
        assert method == 'antigravity'
        operation = params.pop('operation')
        return agy_reads.answer(store.db, operation, **params)
    rig.call = call
    return rig


@pytest.fixture
def tool_rig(tmp_path):
    rig = build_tool_rig(tmp_path)
    try:
        yield rig
    finally:
        rig.store.db.close()


def test_tool_steps_project_one_call_each(tool_rig):
    rig = tool_rig
    page = agy_reads.events_page(rig.store.db, rig.eid)
    carriers = [row for row in page['rows'] if row['calls']]
    assert len(carriers) == 7
    assert [row['step_index'] for row in carriers] == [2, 3, 4, 5, 6, 7, 12]
    assert page['schema_version'] == 2
    assert page['epoch'].startswith('agy-rows/2:' + rig.store.identity + ':' + rig.sid + ':')
    assert page['total'] == 18
    for row in carriers:
        step = row['step_index']
        assert row['kind'] == 'assistant' and not row['isMeta']
        assert row['text'] == '' and row['textBytes'] == 0
        assert len(row['calls']) == 1
        call = row['calls'][0]
        assert set(call) == HOST_CALL_FIELDS
        assert call['id'] == 'agy-step-' + str(step) and call['block'] == 0
        assert call['status'] == ('error' if step in (7, 12) else 'stored')
        if step != 12:
            original = rig.calls[step]
            encoded = canonical(original['args']).encode()
            assert call['name'] == original['name'] and call['nativeCallId'] == original['id']
            assert call['inputBytes'] == len(encoded)
            assert call['previewData'] == lexical.preview_data(*lexical.parse_record(encoded))
        else:
            assert call['name'] == 'unknown tool' and call['nativeCallId'] is None
            assert call['inputBytes'] is call['previewData'] is None
        assert call['outputSource'] == ('retained-original' if step == 2 else 'committed-step')
        assert call['outputBytes'] == len(rig.original if step == 2 else rig.outputs[step].encode())
    assert carriers[0]['calls'][0]['name'] == carriers[1]['calls'][0]['name']
    assert carriers[0]['uuid'] != carriers[1]['uuid']
    assert carriers[0]['calls'][0]['id'] != carriers[1]['calls'][0]['id']
    for step, kind in ((0, 'user'), (1, 'assistant'), (11, 'assistant'), (13, 'assistant')):
        row = page['rows'][step]
        assert row['kind'] == kind and not row['isMeta'] and row['calls'] == []
    assert page['rows'][0]['text'] == HUMAN
    for index, frame in enumerate(rig.frames, 8):
        row = page['rows'][index]
        assert row['text'] == '<USER_REQUEST>\n' + frame + '\n</USER_REQUEST>'
        assert row['textBytes'] == len(row['text'].encode())
        assert row['kind'] == 'meta' and row['isMeta'] and row['calls'] == []
    assert all(row['kind'] == 'meta' and row['isMeta'] and row['calls'] == []
               for row in page['rows'][14:])


@pytest.mark.parametrize('fault', [
    'name disagreement', 'id disagreement', 'missing id', 'empty name', 'malformed member',
    'argument disagreement', 'missing arguments', 'post only', 'other generation only',
    'equal arguments reordered', 'later generation reobservation'])
def test_evidence_is_first_source_generation_and_agreeing(tool_rig, fault):
    rig = tool_rig
    before = agy_reads.events_page(rig.store.db, rig.eid)
    hook = copy.deepcopy(rig.hooks[3, 'PreToolUse'])
    if fault == 'name disagreement':
        hook['payload']['toolCall']['name'] = 'a different tool'
    elif fault == 'id disagreement':
        hook['payload']['toolCall']['id'] = 'another-native-call'
    elif fault == 'missing id':
        del hook['payload']['toolCall']['id']
    elif fault == 'empty name':
        hook['payload']['toolCall']['name'] = ''
    elif fault == 'malformed member':
        hook['payload']['toolCall'] = []
    elif fault == 'argument disagreement':
        put_hook(rig, 3, 'PreToolUse', tool_call={**rig.calls[3], 'args': {'different': True}})
    elif fault == 'missing arguments':
        del hook['payload']['toolCall']['args']
    elif fault in ('post only', 'other generation only'):
        hook['generation'] = 2
        if fault == 'other generation only':
            post_hook = copy.deepcopy(rig.hooks[3, 'PostToolUse'])
            post_hook['generation'] = 2
            save_hook(rig, post_hook)
    elif fault == 'equal arguments reordered':
        args = rig.calls[3]['args']
        put_hook(rig, 3, 'PreToolUse', tool_call={
            **rig.calls[3], 'args': {'params': dict(reversed(list(args['params'].items()))), 'verb': 'read'}})
    elif fault == 'later generation reobservation':
        entry = next(entry for entry in rig.store.agy_records('native', rig.sid)
                     if entry['normalized']['step_index'] == 3)
        entry.update(generation=2, status='ERROR')
        entry['normalized'].update(cursor='2:0:1:' + sha(b'later native row'),
                                   content_texts=['A later body cannot replace the first source.'], status='ERROR')
        rig.store.agy_put('native', rig.sid, entry, entry['normalized']['cursor'])
        for event in ('PreToolUse', 'PostToolUse'):
            put_hook(rig, 3, event, generation=2, tool_call={
                'id': 'later-native-call', 'name': 'different tool', 'args': {'later': True}})
    save_hook(rig, hook)
    row = page_step(rig, 3)
    call = row['calls'][0]
    unproved = fault in (
        'name disagreement', 'id disagreement', 'missing id', 'empty name',
        'malformed member', 'other generation only')
    assert call['name'] == ('unknown tool' if unproved else rig.calls[3]['name'])
    assert call['nativeCallId'] == (None if unproved else rig.calls[3]['id'])
    body = read_step(rig, 3)
    missing = unproved or fault in ('argument disagreement', 'post only', 'missing arguments')
    assert body['input'] == (None if missing else canonical(rig.calls[3]['args']))
    assert call['inputBytes'] == (None if missing else len(body['input'].encode()))
    assert call['status'] == 'stored' and body['output'] == rig.outputs[3]
    assert {key: row[key] for key in ('uuid', 'seq', 'generation', 'text', 'native_status')} == {
        key: before['rows'][3][key] for key in ('uuid', 'seq', 'generation', 'text', 'native_status')}
    assert read_step(rig, 5)['input'] == canonical(rig.calls[5]['args'])


@pytest.mark.parametrize('fault', [
    'none', 'conflicting originals', 'missing file', 'wrong size', 'wrong digest', 'not UTF-8',
    'inline record', 'other generation', 'foreign conversation', 'other step', 'other call',
    'unlinked cursor', 'state unknown'])
def test_typed_original_selection_and_conflicts(tool_rig, fault):
    rig = tool_rig
    retained = copy.deepcopy(rig.retained)
    if fault == 'conflicting originals':
        payload = post(Path(rig.record['run_dir']).parents[1], rig.record,
                       b'A different retained original.', call='native-call-2', step=2)
        payload['toolCall'] = copy.deepcopy(rig.calls[2])
        rig.delivery.retain(payload, rig.hooks[2, 'PostToolUse']['cursor'])
    elif fault == 'missing file':
        Path(retained['artifact_path']).unlink()
    elif fault == 'wrong size':
        Path(retained['artifact_path']).write_bytes(b'short')
    elif fault == 'wrong digest':
        Path(retained['artifact_path']).write_bytes(b'x' * retained['source_bytes'])
    elif fault == 'not UTF-8':
        raw = b'\xff' * retained['source_bytes']
        Path(retained['artifact_path']).write_bytes(raw)
        retained['source_sha256'] = sha(raw)
    elif fault == 'inline record':
        retained['route'] = 'inline'  # verify_without_post_hook cannot provide typed originals.
    elif fault == 'other generation':
        retained['generation'] = 2
    elif fault == 'foreign conversation':
        retained['native_session_id'] = str(uuid.uuid4())
    elif fault == 'other step':
        retained['native_step_index'] = 3
    elif fault == 'other call':
        retained['tool_call_id'] = 'unrelated-native-call'
    elif fault == 'unlinked cursor':
        retained['completion_cursor'] = -1
    elif fault == 'state unknown':
        retained.update(state='unknown', residency='unknown', reason='lost observation',
                        proof={'delivered': False}, conflicting_boundary={'different': True},
                        delivered_at_invocation={'step_index': 999})
    rig.store.agy_put('result', rig.sid, retained, retained['result_id'])
    page_call = page_step(rig)['calls'][0]
    damaged = fault in ('missing file', 'wrong size', 'wrong digest', 'not UTF-8')
    selected = fault in ('none', 'state unknown') or damaged
    assert page_call['outputSource'] == ('retained-original' if selected else 'committed-step')
    assert page_call['outputBytes'] == (retained['source_bytes'] if selected else len(rig.outputs[2].encode()))
    result = read_step(rig)
    verified = fault in ('none', 'state unknown')
    assert result['call']['name'] == rig.calls[2]['name']
    assert result['input'] == canonical(rig.calls[2]['args'])
    assert result['output'] == (rig.original.decode() if verified else rig.outputs[2])
    assert result['outputProvenance'] == (ORIGINAL_PROVENANCE if verified else 'committed native tool step')
    assert result['call']['outputSource'] == ('retained-original' if verified else 'committed-step')
    assert result['call']['outputBytes'] == len(result['output'].encode())
    assert bool(result['outputFailure']) is damaged


def test_fixed_fields_survive_late_evidence_and_mutable_observations(tool_rig):
    rig = tool_rig
    # Remove enrichment from this first-source generation, not the visible step.
    for event in ('PreToolUse', 'PostToolUse'):
        hook = copy.deepcopy(rig.hooks[2, event])
        hook['generation'] = 2
        save_hook(rig, hook)
    first, first_body = page_step(rig), read_step(rig)
    assert first['calls'][0]['name'] == 'unknown tool'
    for event in ('PreToolUse', 'PostToolUse'):
        save_hook(rig, rig.hooks[2, event])
    enriched, enriched_body = page_step(rig), read_step(rig)
    assert enriched['calls'][0]['name'] == 'mcp_workflowy_node'
    assert enriched_body['output'] == rig.original.decode()
    rig.store.agy_put('call', rig.sid, {
        'tool_call_id': 'native-call-2', 'tool_name': 'invented observation',
        'tool_args': {'rewritten': True}, 'native_status': 'failed',
        'native_update': {'rawOutput': 'An unrelated observation.'}}, 'native-call-2')
    retained = copy.deepcopy(rig.retained)
    retained.update(state='unknown', residency='summary only', proof={'accepted': False},
                    reason='Changed mutable observation.', conflicting_identity={'call': 'wrong'},
                    delivered_at_invocation={'step_index': 99})
    rig.store.agy_put('result', rig.sid, retained, retained['result_id'])
    assert page_step(rig) == enriched and read_step(rig) == enriched_body
    put_hook(rig, 2, 'PostToolUse', tool_call={**rig.calls[2], 'id': 'conflicting-call'})
    withdrawn, withdrawn_body = page_step(rig), read_step(rig)
    assert withdrawn['calls'][0]['name'] == 'unknown tool'
    assert withdrawn_body['input'] is None and withdrawn_body['output'] == rig.outputs[2]
    for row in (enriched, withdrawn):
        assert {key: row[key] for key in ('uuid', 'seq', 'generation', 'native_status', 'text')} == {
            key: first[key] for key in ('uuid', 'seq', 'generation', 'native_status', 'text')}
        assert {key: row['calls'][0][key] for key in ('block', 'id', 'status')} == {
            key: first['calls'][0][key] for key in ('block', 'id', 'status')}
    assert first_body['output'] == withdrawn_body['output'] == rig.outputs[2]
    # Late original retention is enrichment too, and a later digest conflict withdraws it.
    before_original = read_step(rig, 3)
    payload = post(Path(rig.record['run_dir']).parents[1], rig.record,
                   b'A newly retained original for the repeated call.', call='native-call-3', step=3)
    payload['toolCall'] = copy.deepcopy(rig.calls[3])
    cursor = rig.hooks[3, 'PostToolUse']['cursor']
    rig.delivery.retain(payload, cursor)
    with_original = read_step(rig, 3)
    assert with_original['call']['outputSource'] == 'retained-original'
    assert with_original['output'] == 'A newly retained original for the repeated call.'
    payload = post(Path(rig.record['run_dir']).parents[1], rig.record,
                   b'A conflicting retained original for that same call.', call='native-call-3', step=3)
    payload['toolCall'] = copy.deepcopy(rig.calls[3])
    rig.delivery.retain(payload, cursor)
    conflict = read_step(rig, 3)
    assert conflict['call']['outputSource'] == 'committed-step'
    assert conflict['output'] == before_original['output'] == rig.outputs[3]
    assert conflict['outputFailure'] is None
    for response in (with_original, conflict):
        assert {key: response[key] for key in ('uuid', 'generation', 'step_index', 'recordSha256')} == {
            key: before_original[key] for key in ('uuid', 'generation', 'step_index', 'recordSha256')}
        assert {key: response['call'][key] for key in ('block', 'id', 'status')} == {
            key: before_original['call'][key] for key in ('block', 'id', 'status')}


def test_paging_windows_concatenate_to_one_read(tool_rig):
    rig = tool_rig
    # A second native conversation may reuse step indices without sharing row identity.
    other = str(uuid.uuid4())
    entry = copy.deepcopy(next(entry for entry in rig.store.agy_records('native', rig.sid)
                               if entry['normalized']['step_index'] == 2))
    entry.update(native_session_id=other, generation=2)
    entry['normalized'].update(cursor='2:0:1:' + sha(b'other conversation'))
    rig.store.agy_put('native', rig.sid, entry, entry['normalized']['cursor'])
    full = agy_reads.events_page(rig.store.db, rig.eid, limit=1000)
    assert full['rows'][-1]['calls'][0]['id'] == full['rows'][2]['calls'][0]['id'] == 'agy-step-2'
    assert full['rows'][-1]['uuid'] != full['rows'][2]['uuid']
    other_step = agy_reads.tool_step_read(rig.store.db, rig.eid, native_session_id=other, step_index=2, block=0)
    assert other_step['uuid'] == full['rows'][-1]['uuid']
    assert other_step['call']['name'] == 'unknown tool' and other_step['input'] is None
    # Independently recompute the exact version 1 identity and ordering rule.
    entries = sorted(rig.store.agy_records('native', rig.sid), key=lambda e: (
        e['generation'], e['normalized']['step_index'], e['normalized']['cursor']))
    first, conversations = {}, {}
    for entry in entries:
        native = entry['native_session_id']
        conversations.setdefault(native, len(conversations))
        first.setdefault((native, entry['normalized']['step_index']), entry)
    ordered = sorted(first, key=lambda identity: (conversations[identity[0]], identity[1]))
    assert [row['seq'] for row in full['rows']] == list(range(len(ordered)))
    assert [row['uuid'] for row in full['rows']] == [
        str(uuid.uuid5(uuid.UUID(rig.sid), canonical(list(identity)))) for identity in ordered]
    for limit in (1, 2, 3, 5, 7, 18, 1000):
        combined, offset = [], 0
        while True:
            page = agy_reads.events_page(rig.store.db, rig.eid, offset=offset, limit=limit)
            assert page['total'] == full['total'] == len(ordered)
            combined += page['rows']
            assert page['has_more'] == (offset + len(page['rows']) < len(ordered))
            if not page['has_more']:
                assert page['next_offset'] is None
                break
            assert page['next_offset'] == offset + len(page['rows'])
            offset = page['next_offset']
        assert combined == full['rows']


def test_tool_step_bodies_errors_and_body_limit(tool_rig):
    rig = tool_rig
    result = read_step(rig)
    assert set(result) == SNAPSHOT_FIELDS
    assert result['call'] == page_step(rig)['calls'][0]
    assert result['inputProvenance'] == INPUT_PROVENANCE
    assert result['outputProvenance'] == ORIGINAL_PROVENANCE
    assert result['bodyLimit'] is False and result['outputFailure'] is None
    assert result['uuid'] == page_step(rig)['uuid'] and result['generation'] == 1
    assert result['execution_generation'] == rig.record['generation']
    entry = next(e for e in rig.store.agy_records('native', rig.sid)
                 if e['normalized']['step_index'] == 2)
    assert result['recordSha256'] == entry['normalized']['cursor'].rsplit(':', 1)[1]
    assert result['time'] == page_step(rig)['time'] == STAMP
    invalid = read_step(rig, 12)
    assert invalid['input'] is None and invalid['output'] == rig.outputs[12]
    assert invalid['outputProvenance'] == 'committed native tool step'
    assert agy_reads.tool_step_read(rig.store.db, 'agy-' + str(uuid.uuid4()), native_session_id=rig.native,
                                    step_index=2, block=0) is None
    for step, block, native in ((999, 0, rig.native), (0, 0, rig.native),
                                (2, 1, rig.native), (2, 0, str(uuid.uuid4()))):
        with pytest.raises(ValueError):
            agy_reads.tool_step_read(rig.store.db, rig.eid, native_session_id=native, step_index=step, block=block)
    # CANCELED is a completed GENERIC terminal end (Desk-385) and maps to 'error'.
    entry = copy.deepcopy(entry)
    entry['status'] = 'CANCELED'
    rig.store.agy_put('native', rig.sid, entry, entry['normalized']['cursor'])
    assert read_step(rig)['call']['status'] == 'error'
    # Native status outside the known set is represented, not hidden or refused.
    entry = copy.deepcopy(entry)
    entry['status'] = 'FUTURE_STATUS'
    rig.store.agy_put('native', rig.sid, entry, entry['normalized']['cursor'])
    assert read_step(rig)['call']['status'] == 'pending-or-missing'
    # Preview size affects only the descriptor, not input availability.
    call = copy.deepcopy(rig.calls[3])
    call['args'] = {'large': 'α' * (64 * 1024)}
    hook = copy.deepcopy(rig.hooks[3, 'PreToolUse'])
    hook['payload']['toolCall'] = call
    save_hook(rig, hook)
    large_input = read_step(rig, 3)
    assert large_input['input'] == canonical(call['args'])
    assert large_input['call']['previewData'] is None
    # The existing combined selected-snapshot budget is exact and never crops.
    entry = next(e for e in rig.store.agy_records('native', rig.sid)
                 if e['normalized']['step_index'] == 3)
    entry['normalized']['content_texts'] = ['x' * (8 * 1024 * 1024 - large_input['call']['inputBytes'])]
    rig.store.agy_put('native', rig.sid, entry, entry['normalized']['cursor'])
    exact = read_step(rig, 3)
    assert not exact['bodyLimit'] and exact['input'] is not None and exact['output'] is not None
    entry['normalized']['content_texts'][0] += 'x'
    rig.store.agy_put('native', rig.sid, entry, entry['normalized']['cursor'])
    exceeded = read_step(rig, 3)
    assert exceeded['bodyLimit'] and exceeded['input'] is exceeded['output'] is None
    assert exceeded['call']['inputBytes'] + exceeded['call']['outputBytes'] == 8 * 1024 * 1024 + 1


def test_reads_never_observe_or_mutate(tool_rig, monkeypatch, tmp_path):
    rig = tool_rig
    monkeypatch.setattr(Transcript, 'observe', lambda *a, **k: pytest.fail('Stored reads observed native data.'))
    real_evidence, calls = agy_reads._step_evidence, []

    def track_evidence(conn, sid):
        calls.append(sid)
        return real_evidence(conn, sid)
    monkeypatch.setattr(agy_reads, '_step_evidence', track_evidence)
    before = rig.store.agy_version()
    assert not inspect.iscoroutinefunction(agy_reads.events_page)
    assert not inspect.iscoroutinefunction(agy_reads.tool_step_read)
    assert 'tool_step' in agy_reads.OPERATIONS and 'tool_step' in reader.NEON_READER_OPERATIONS
    assert reader.reader_bound({'method': 'antigravity', 'params': {'operation': 'tool_step', 'execution_id': rig.eid}})
    agy_reads.events_page(rig.store.db, rig.eid, offset=0, limit=2)
    assert calls == []  # No hook or result decode for a prose-only page.
    page = agy_reads.events_page(rig.store.db, rig.eid, offset=2, limit=5)
    assert calls == [rig.sid]
    calls.clear()
    snapshot = read_step(rig)
    assert calls == [rig.sid]
    # Reader read-only connection answers identically to the core, including under _NoDiskImport.
    reads = reader._Reads(tmp_path / 'tool-store', {'root': str(tmp_path / 'tool-store')})
    guard = reader._NoDiskImport()
    sys.meta_path.insert(0, guard)
    try:
        assert reads.answer({'method': 'antigravity', 'params': {
            'operation': 'events', 'execution_id': rig.eid, 'offset': 2, 'limit': 5}})['result'] == page
        assert reads.answer({'method': 'antigravity', 'params': {
            'operation': 'tool_step', 'execution_id': rig.eid,
            'native_session_id': rig.native, 'step_index': 2, 'block': 0}})['result'] == snapshot
    finally:
        if guard in sys.meta_path:
            sys.meta_path.remove(guard)
        reads.db.close()

    async def dispatch_reads():
        assert await rig.runtime.dispatch('tool_step', execution_id=rig.eid,
                                          native_session_id=rig.native, step_index=2, block=0) == snapshot
        host = SimpleNamespace(stopping=True, antigravity=rig.runtime)
        assert await Host.dispatch(host, {'method': 'antigravity', 'params': {
            'operation': 'tool_step', 'execution_id': rig.eid,
            'native_session_id': rig.native, 'step_index': 2, 'block': 0}}) == snapshot
        assert await Host.dispatch(host, {'method': 'antigravity', 'params': {
            'operation': 'events', 'execution_id': rig.eid, 'offset': 2, 'limit': 5}}) == page
    asyncio.run(dispatch_reads())
    assert rig.store.agy_version() == before
    # A forgotten execution refuses tool_step reads with EVENT_NOT_RETAINED (matching events_page).
    rig.store.agy_put('execution', rig.sid, {**rig.record, 'forgotten': {'pending': False}})
    with pytest.raises(Exception) as exc:
        agy_reads.tool_step_read(rig.store.db, rig.eid, rig.native, 2, 0)
    assert getattr(exc.value, 'code', None) == 'event_not_retained'


def test_event_row_exposes_optional_done_planner_usage_and_health_capability(tool_rig):
    """U06-L5 A5: _event_row attaches usage only on committed DONE PLANNER_RESPONSE/MODEL rows with nonnegative int
    input_tokens and cache_read_tokens (never bool/missing/non-DONE), and Runtime.health advertises the capability."""
    import oc_agy
    from claude_headless import agy_reads

    sid = '11111111-1111-4111-8111-111111111111'
    base = {
        'generation': 1, 'native_session_id': 'nat-1', 'status': 'DONE',
        'created_at': '2026-12-08T01:00:00Z', 'arrival_at': 1.0,
        'normalized': {'step_index': 3, 'type': 'PLANNER_RESPONSE', 'source': 'MODEL',
                       'status': 'DONE', 'content_texts': ['Done.'], 'model': 'gemini-4-neon'},
    }
    row_ok = agy_reads._event_row(sid, 0, {**base, 'input_tokens': 1200, 'cache_read_tokens': 48000, 'output_tokens': 350})
    assert row_ok['usage'] == {'input_tokens': 1200, 'cache_read_tokens': 48000, 'output_tokens': 350}

    row_no_out = agy_reads._event_row(sid, 0, {**base, 'input_tokens': 1200, 'cache_read_tokens': 0, 'output_tokens': True})
    assert row_no_out['usage'] == {'input_tokens': 1200, 'cache_read_tokens': 0, 'output_tokens': None}

    for bad in (
        {'status': 'RUNNING', 'input_tokens': 1200, 'cache_read_tokens': 100, 'output_tokens': 10},
        {'input_tokens': None, 'cache_read_tokens': 100},
        {'input_tokens': True, 'cache_read_tokens': 100},
        {'input_tokens': -1, 'cache_read_tokens': 100},
        {'input_tokens': 100, 'cache_read_tokens': '50'},
    ):
        assert 'usage' not in agy_reads._event_row(sid, 0, {**base, **bad})

    health = tool_rig.runtime.health()
    assert health['antigravity_events_usage'] == 1
    assert oc_agy.supports_events_usage(SimpleNamespace(health=health)) is True
    assert oc_agy.supports_events_usage(SimpleNamespace(health={'antigravity_events': 1})) is False
    assert oc_agy.supports_events_usage(SimpleNamespace()) is False
