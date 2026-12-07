"""P2 §4.7, H2.2: a resumed transcript must never resurrect a dead generation's task."""
import asyncio
from pathlib import Path
from types import SimpleNamespace

import pytest

from claude_headless.agy_lifecycle import LifecycleTranscript, reconcile_history_on_attach
from claude_headless.antigravity import Native, Runtime
from claude_headless.store import Store
from test_agy_context import background_rows, record_at, source_at


@pytest.mark.parametrize('absence', ['proved', 'closed', 'unproved'])
def test_a_task_belongs_to_the_generation_that_started_it(tmp_path, absence):
    store = Store(tmp_path / 'host')
    try:
        record = record_at(tmp_path, native='00000000-0000-4000-8000-000000000001')
        runtime = Runtime(SimpleNamespace(store=store, changed=asyncio.Event(), syncer=None))
        record.update(own_turn='idle', state='ready', setup_complete=True, turned_generation=1,
                      fully_idle=None, tasks={'coverage': 'complete', 'items': []}, wake_pending=False,
                      pending_inputs=[], schedule_scan={'requests': {}, 'prefix_through': -1, 'live_from': None})
        reference = source_at(tmp_path, record, background_rows()[:20])
        original = LifecycleTranscript(store, record)
        assert original.observe(reference)['last_step'] == 19
        old_run = Path(record['run_dir'])
        run = old_run.parent / 'generation-2'
        run.mkdir()
        prior = {'generation': 1, 'owner_evidence': {
            'generation': 1, 'process_absent': absence == 'proved', 'lock_held': absence != 'proved'}}
        if absence == 'closed':
            prior['close'] = {'state': 'closed', 'generation': 1}
        record.update(generation=2, run_dir=str(run), generation_history=[prior])
        reconcile_history_on_attach(store, record, 1, 2, mode='resume')
        session = Native(runtime, record, None, None)
        session.last_hook_reference = reference
        runtime.sessions[session.sid] = session
        runtime.reconcile_owned(session.view(reference))
        asyncio.run(runtime.scan_schedule_prefix(session))
        task = next(item for item in record['tasks']['items'] if item['id'].endswith('/task-17'))
        assert task['generation'] == 1
        from claude_headless.card_writer import neon_card
        from session_card import may_close
        result = neon_card(record, source=session.transcript.source())
        if absence != 'unproved':
            assert task['state'] == 'ended' and task['end_reason'] == 'died_with_generation'
            assert result['work']['running'] == 0 and result['work']['wake'] == 'none'
            assert may_close(result, mode='operator')['ok']
        else:
            assert task['state'] == 'running'
            assert record['tasks']['coverage'] == 'unknown'
            assert result['work']['coverage'] == 'unknown'
    finally:
        store.db.close()
