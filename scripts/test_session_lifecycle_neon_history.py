"""U8 of [ap:E7O4O0] rev 1.1, updated by P2 [ap:DSXMTG] rev 2.6 §6 H3.2: count handler work, not wall-clock performance.

Section 2.4 commitment 4 requires increment-sized core work on native boundaries; P2 H3.2 bounds
reconcile_owned to the committed 64 KiB tail window + new suffix and non-terminal / unsettled state,
so 10 N vs N ratios stay under 1.5 for both records decoded and transcript bytes read on PostToolUse and Stop.
Existing Neon row, transcript and Store fixtures are reused with no host, socket, model or native process.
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
            # Each row is ~7.2 KiB so N=10 (~72 KiB) already exceeds H3.2's 64 KiB tail window while 10 N is ~720 KiB.
            rows = [model_row(step, content=f'Fixed width row {step:04d}. ' + ('x' * 7000)) for step in range(size)]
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
            # Settle historical boundaries before measuring the next incremental PostToolUse and Stop hooks.
            runtime.reconcile_owned(native.view(payload))
            native.save()
            assert len(store.agy_records('native', native.sid)) == size
            assert len(store.agy_records('result', native.sid)) == size
            path = Path(payload['transcriptPath'])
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
                    if operation == 'state':
                        assert byte_reads == []
                    else:
                        assert sum(byte_reads) <= 65536
        finally:
            store.db.close()
    ratios = {
        operation: {
            key: str(Fraction(counts[100][key], counts[10][key]))
            for key in ('total_records_decoded', 'transcript_bytes_read')}
        for operation, counts in measured.items() if operation != 'state'}
    print(json.dumps({'U8': measured, 'ratios': ratios}, sort_keys=True))
    # P2 [ap:DSXMTG] rev 2.6 §6 H3.2: reconcile_owned reads only the committed 64 KiB tail window plus new suffix,
    # folds only new native rows into schedule_scan and task_scan, and reconciles only non-terminal / newly seen
    # delivery results and unsettled receipts. 10 N vs N ratios are now bounded under 1.5 for both records decoded
    # and transcript bytes read on PostToolUse and Stop; state remains a zero-decode stored read (P1 R2).
    for operation in ('PostToolUse', 'Stop'):
        for key in ('total_records_decoded', 'transcript_bytes_read'):
            assert measured[operation][10][key] > 0, (operation, key, measured)
            ratio = Fraction(measured[operation][100][key], measured[operation][10][key])
            assert ratio < Fraction(3, 2), f'P2 H3.2 U8 bound failed for {operation} {key}: {ratio} ({measured})'
    for size in (10, 100):
        assert measured['state'][size] == {'records_decoded': {}, 'total_records_decoded': 0,
                                           'transcript_bytes_read': 0}
