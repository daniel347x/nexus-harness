"""Shared scratch native-file fixture for the surviving History, memory and App adapter tests.

The former host events/tool_step tests are retired with that API. This fixture
retains real transcript, hook and result files, never copied native body rows.
"""
import copy
from types import SimpleNamespace

import pytest

from claude_headless import agy_reads
from claude_headless.agy_context import Transcript
from claude_headless.agy_delivery import Delivery, canonical, sha
from claude_headless.agy_result_codec import partition_utf8, render_chunks
from claude_headless.antigravity import Runtime
from claude_headless.store import Store
from test_agy_context import model_row, record_at, source_at
from test_agy_delivery import post


STAMP = '2026-12-06T06:00:00Z'
HUMAN = 'Please inspect the recorded tool activity.'
INTERMEDIATE = 'I will inspect these records first.'
FOLLOW_UP = 'One more tool request.'
FINAL = 'The recorded inspection is complete.'


def put_hook(rig, step, event, *, generation=1, tool_call=None):
    """Retain actual callback bytes and the same typed offset pointer as the native hook owner."""
    from pathlib import Path
    payload = {
        'hookEventName': event, 'conversationId': rig.native, 'stepIdx': step,
        'toolCall': copy.deepcopy(rig.calls[step] if tool_call is None else tool_call)}
    if event == 'PostToolUse':
        payload['result'] = 'Synthetic callback result.'
    raw = canonical(payload)
    path = Path(rig.record['run_dir']) / 'hooks.bin'
    offset = rig.store.append_raw(path, 'hooks', (raw + '\n').encode())
    cursor = rig.store.agy_event(rig.sid, generation, 'native hook',
                                 {'event': event, 'offset': offset, 'bytes': len(raw.encode())})
    key = sha(canonical([generation, cursor, raw]).encode())
    hook = {
        'callback_id': key, 'instance_id': 'synthetic callback', 'raw_sha256': sha(raw.encode()),
        'generation': generation, 'event': event, 'payload': payload, 'cursor': cursor,
        'state': 'observed', 'response_text': '{}'}
    rig.store.agy_put('hook', rig.sid, hook, key)
    return hook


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
    rig.hooks = {}
    for step in (7, 3, 2, 6, 5, 4):
        for event in ('PreToolUse', 'PostToolUse'):
            rig.hooks[step, event] = put_hook(rig, step, event)
    # A PostToolUse rewrite must never replace the original PreToolUse Inspect input.
    changed = rig.hooks[5, 'PostToolUse']
    changed['payload']['toolCall']['args'] = {'CommandLine': 'rewritten shell invocation'}
    store.agy_put('hook', rig.sid, changed, changed['callback_id'])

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
