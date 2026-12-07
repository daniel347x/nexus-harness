"""U8 of [ap:E7O4O0] rev 1.1: count handler work, not wall-clock performance.

Section 2.4 commitment 4 proposes increment-sized core work; hazard 13 names
today's history-sized handlers. Existing Neon row, transcript and Store fixtures
are reused with no host, socket, model or native process.
"""
import asyncio
from collections import Counter
from fractions import Fraction
import json
from pathlib import Path
from types import SimpleNamespace

from claude_headless import agy_reads
from claude_headless.antigravity import Native, Runtime
from claude_headless.agy_delivery import canonical, sha
from claude_headless.store import Store
from test_agy_context import model_row, record_at, source_at
from test_agy_feed import execution


def test_u8_hook_and_state_work_scales_with_retained_history(tmp_path, monkeypatch):
    measured = {}
    for size in (10, 100):
        root = tmp_path / str(size)
        root.mkdir()
        store = Store(root / 'store')
        try:
            record = {**execution(), **record_at(root)}
            binding = 'Private fixture generation binding.'
            record['context_binding_hash'] = sha(binding.encode())
            runtime = Runtime(SimpleNamespace(store=store, changed=asyncio.Event(), syncer=None))
            native = Native(runtime, record, binding, None)
            runtime.sessions[native.sid] = native
            rows = [model_row(step, content=f'Fixed width row {step:04d}.') for step in range(size)]
            rows[0].update(type='USER_INPUT', source='USER_EXPLICIT')
            payload = source_at(root, record, rows)
            native.last_hook_reference = payload
            native.transcript.observe(payload)
            with store.batch():
                for index in range(size):
                    native.delivery.retain({
                        **payload, 'hookEventName': 'PostToolUse', 'stepIdx': index,
                        'toolCall': {'id': f'history {index:04d}', 'name': 'fixture_tool', 'args': {}},
                        'result': 'Historical fixture result.', 'error': ''}, index)
            native.save()
            assert len(store.agy_records('native', native.sid)) == size
            assert len(store.agy_records('result', native.sid)) == size
            path = Path(payload['transcriptPath'])
            expected_bytes = len(path.read_bytes())
            decoded, byte_reads = Counter(), []
            original_records, original_get, original_open = store.agy_records, store.agy_get, Path.open

            def records(kind, sid=None):
                answer = original_records(kind, sid)
                decoded[kind] += len(answer)
                return answer

            def get(kind, sid, key=''):
                answer = original_get(kind, sid, key)
                decoded[kind] += answer is not None
                return answer

            class Reader:
                def __init__(self, file):
                    self.file = file

                def __enter__(self):
                    self.file.__enter__()
                    return self

                def __exit__(self, *args):
                    return self.file.__exit__(*args)

                def __getattr__(self, name):
                    return getattr(self.file, name)

                def read(self, *args):
                    value = self.file.read(*args)
                    byte_reads.append(len(value))
                    return value

            def open_file(file_path, mode='r', *args, **kwargs):
                file = original_open(file_path, mode, *args, **kwargs)
                return Reader(file) if file_path == path and mode == 'rb' else file

            with monkeypatch.context() as counted:
                counted.setattr(store, 'agy_records', records)
                counted.setattr(store, 'agy_get', get)
                counted.setattr(Path, 'open', open_file)
                for operation in ('PostToolUse', 'Stop', 'state'):
                    decoded.clear()
                    byte_reads.clear()
                    if operation == 'state':
                        # Part 1 ([ap:NQ6Z23]) R2: state is a stored read (N1, N2), never an observation.
                        agy_reads.answer(store.db, 'state', execution_id=record['execution_id'])
                    else:
                        hook = {**payload, 'hookEventName': operation, 'fullyIdle': True,
                                'terminationReason': 'NO_TOOL_CALL', 'error': ''}
                        if operation == 'PostToolUse':
                            hook.update(stepIdx=size, toolCall={
                                'id': 'new fixture call', 'name': 'mcp_workflowy_node',
                                'args': {'verb': 'read', 'params': {}}}, result='New fixture result.')
                        asyncio.run(runtime.hook(
                            execution_id=record['execution_id'], generation=1, binding=binding,
                            raw=canonical(hook), instance_id='Fixture callback ' + operation))
                    measured.setdefault(operation, {})[size] = {
                        'records_decoded': dict(sorted(decoded.items())),
                        'total_records_decoded': sum(decoded.values()),
                        'transcript_bytes_read': sum(byte_reads),
                    }
                    assert byte_reads == ([] if operation == 'state' else [expected_bytes])
        finally:
            store.db.close()
    ratios = {
        operation: {
            key: str(Fraction(counts[100][key], counts[10][key]))
            for key in ('total_records_decoded', 'transcript_bytes_read')}
        for operation, counts in measured.items() if operation != 'state'}
    print(json.dumps({'U8': measured, 'ratios': ratios}, sort_keys=True))
    # The first characterization recorded these exact decode multiplicities. Part 1 ([ap:NQ6Z23]) R2 re-pinned them on
    # purpose: state is a stored read (0 records, 0 transcript bytes, N1/N2), and each hook now runs the whole
    # reconcile_owned sequence where its pair sat (the background tasks and the reconciled mark still retain their
    # historical native walks). The context report is not computed at
    # a hook: the card publisher computes it off the loop (DECISION [ap:MBACWL] item 1). P2 H3.1 replaces the hook
    # history scan with a hook_sha lookup; neither fresh hook matches an earlier fingerprint, so both decode zero hooks.
    # Its open-call set is empty after PostToolUse: Stop now decodes no calls and skips missing_hooks' native walk.
    for size, byte_count in ((10, 2552), (100, 25592)):
        expected = {
            'PostToolUse': {'batch': 0, 'call': 0, 'execution': 1, 'hook': 0, 'hook_sha': 0,
                            'native': 5 * size, 'receipt': 0, 'result': 3 * size, 'source': 3},
            'Stop': {'batch': 0, 'execution': 1, 'hook': 0, 'hook_sha': 0,
                     'native': 5 * size, 'receipt': 0, 'result': 2 * (size + 1), 'source': 4},
        }
        for operation, counts in expected.items():
            assert measured[operation][size] == {
                'records_decoded': counts, 'total_records_decoded': sum(counts.values()),
                'transcript_bytes_read': byte_count}
        assert measured['state'][size] == {'records_decoded': {}, 'total_records_decoded': 0,
                                           'transcript_bytes_read': 0}
    assert ratios == {
        'PostToolUse': {'total_records_decoded': '67/7', 'transcript_bytes_read': '3199/319'},
        'Stop': {'total_records_decoded': '101/11', 'transcript_bytes_read': '3199/319'},
    }
