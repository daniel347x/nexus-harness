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
                                  update=lambda **values: record.update(values), event=lambda *a: None)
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
