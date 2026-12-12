"""P2 H2.3: Claude EOF and Neon's RPC share the same host-owned terminal steps."""
import asyncio
import signal
from types import SimpleNamespace

import pytest

from claude_headless import close_task, census
from test_neon_close_task import PROOF, Process


@pytest.mark.parametrize('natural', [False, True])
def test_claude_waits_after_eof_then_escalates_or_records_natural_exit(monkeypatch, natural):
    async def scenario():
        record = {'native_uuid': 'fixture', 'execution_id': 'cc-fixture', 'generation': 1,
                  'owner': 'host', 'state': 'input_closing', 'process_witness': PROOF,
                  'pid': PROOF['pid']}
        process = Process()
        session = SimpleNamespace(sid='fixture', record=record, process=process, tasks=[], lock_fd=None,
                                  update=lambda **values: record.update(values))
        session.input_ended = asyncio.Event()
        owner = SimpleNamespace(sessions={'fixture': session}, syncer=None)
        signals, waits = [], []

        async def wait_exit(owner, session, seconds):
            waits.append(seconds)
            if natural or len(signals) == 2:
                process.exit()
            return process.returncode is not None

        monkeypatch.setattr(close_task, '_wait_exit', wait_exit)
        monkeypatch.setattr(close_task, '_alive', lambda record: process.returncode is None)
        monkeypatch.setattr(close_task, '_signal', lambda proof, sig: (signals.append(sig) or True))
        monkeypatch.setattr(census, 'by_binding', lambda *a, **k: {
            'processes': [], 'defunct_children': [], 'lock_holders': []})
        monkeypatch.setattr(census, 'end_orphans', lambda record: [])
        task = close_task.start(owner, session)
        await asyncio.sleep(0)
        assert not waits  # no bound starts before the writer's actual EOF
        session.input_ended.set()
        await task
        assert waits == ([30] if natural else [30, 10, 10])
        assert signals == ([] if natural else [signal.SIGTERM, signal.SIGKILL])
        assert record['close']['finished_by'] == ('natural_exit' if natural else 'sigkill')
        assert record['close']['state'] == 'closed' and 'fixture' not in owner.sessions
    asyncio.run(scenario())


def test_claude_raises_one_close_stuck_then_only_waits(monkeypatch):
    async def scenario():
        record = {'native_uuid': 'fixture', 'execution_id': 'cc-fixture', 'generation': 1,
                  'owner': 'host', 'process_witness': PROOF, 'pid': PROOF['pid']}
        process = Process()
        session = SimpleNamespace(sid='fixture', record=record, process=process, tasks=[], lock_fd=None,
            update=lambda **values: record.update(values), input_ended=asyncio.Event())
        owner = SimpleNamespace(sessions={'fixture': session}, syncer=None)
        signals, waits = [], []

        async def wait_exit(owner, session, seconds):
            waits.append(seconds)
            await asyncio.sleep(0)
            return process.returncode is not None

        monkeypatch.setattr(close_task, '_wait_exit', wait_exit)
        monkeypatch.setattr(close_task, '_signal', lambda proof, sig: (signals.append(sig) or True))
        monkeypatch.setattr(census, 'by_binding', lambda *a, **k: {
            'processes': [], 'defunct_children': [], 'lock_holders': []})
        monkeypatch.setattr(census, 'end_orphans', lambda record: [])
        session.input_ended.set()
        task = close_task.start(owner, session)
        for _ in range(1000):
            await asyncio.sleep(.001)
            if any(row['reason'] == 'close_stuck' for row in record.get('items', [])):
                break
        assert waits[:3] == [30, 10, 10] and signals == [signal.SIGTERM, signal.SIGKILL]
        assert len(record['items']) == 1 and record['close']['state'] == 'closing'
        process.exit()
        await asyncio.wait_for(asyncio.shield(task), 2)
        assert record['close']['state'] == 'closed' and record['items'][0]['disposed']
    asyncio.run(scenario())


@pytest.mark.parametrize('journaled', [False, True])
def test_adoption_uses_the_eof_column_even_for_a_legacy_close_record(tmp_path, journaled):
    from claude_headless.store import Store
    from test_claude_adoption import (
        Scratch, caught_up, host_frames, host_store_record, serving, write_record)

    with Scratch(tmp_path) as scratch:
        scratch.start()
        row = scratch.launch()
        scratch.stop_host()
        record = host_store_record(scratch, row)
        record.pop('close', None)
        record.update(state='input_closing', close_reason='manual')
        write_record(scratch, record)
        store = Store(scratch.root)
        if journaled:
            store.db.execute('UPDATE sessions SET stdin_closed_generation=? WHERE sid=?',
                             (record['generation'], record['native_uuid']))
            store.db.commit()
        store.db.close()

        async def scenario():
            async with serving(scratch) as owner:
                session = owner.sessions[row['native_uuid']]
                await caught_up(owner, session)
                assert session.record['close']['state'] == ('closing' if journaled else 'none')
                if journaled:
                    assert session.input_ended.is_set() and session.sid in owner.close_tasks
                else:
                    assert not session.input_ended.is_set()
                    assert session.record['state'] == 'ready' and session.record['close_reason'] is None
                assert not [frame for frame in host_frames(row)
                            if frame.get('request', {}).get('subtype') == 'end_session']
        asyncio.run(scenario())
