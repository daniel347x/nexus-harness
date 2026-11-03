"""A coordinator's pre-effect transition refusal must not spend a lost worker's recovery.

Real scratch host/CLI processes, no model or live service. The successor carries the same
operation identity as the restart coordinator; both launch admission gates are exercised.
"""
import asyncio

import pytest

from claude_headless import accounts
from claude_headless.supervision import LOSS_RECOVERY_TEXT
from test_claude_adoption import Scratch, incidents, kill_child, serving, users
from test_claude_headless_host import until


@pytest.mark.parametrize('gate', ['capture_selection', 'launch_gate'])
def test_transition_refusal_keeps_recovery_scheduled_until_gate_opens(tmp_path, monkeypatch, gate):
    with Scratch(tmp_path) as scratch:
        scratch.start()
        row = scratch.launch()
        scratch.send(row, 'hold the turn open')
        scratch.wait(lambda: scratch.state(row).get('primary_turn_open') is True)
        scratch.stop_host()
        kill_child(scratch, row)
        sid = row['native_uuid']

        async def scenario():
            lock = accounts.transition_lock(root=scratch.root)
            held = False
            original = accounts.capture_selection

            def capture_then_lock(**kwargs):
                nonlocal held
                selected = original(**kwargs)
                lock.__enter__()
                held = True
                return selected

            if gate == 'capture_selection':
                lock.__enter__()
                held = True
            else:
                # Capture succeeds, then the coordinator takes the lock before launch_gate.
                monkeypatch.setattr(accounts, 'capture_selection', capture_then_lock)
            try:
                async with serving(scratch, operation_id='test-warm-op', start_token='test-start') as host:
                    await until(lambda: bool(host.supervisor.actions) or bool(host.store.records('recoveries', sid)))
                    await asyncio.sleep(1.25)  # initial tick plus another tick under the held gate
                    recovery, = host.store.records('recoveries', sid)
                    assert recovery['status'] == 'scheduled'
                    assert host.state(sid)['generation'] == 1
                    assert not host.state(sid).get('recovery_attempt_failed')
                    assert not incidents(host, sid, 'recovery_failed')
                    rid, action = recovery['recovery_id'], recovery['action_uuid']
                    monkeypatch.setattr(accounts, 'capture_selection', original)
                    lock.__exit__(None, None, None)
                    held = False
                    await until(lambda: host.store.get('recoveries', sid, rid)['status'] == 'completed')
                    await asyncio.sleep(1.1)  # later ticks must not run another generation or input
                    recovery, = host.store.records('recoveries', sid)
                    session = host.sessions[sid]
                    assert session.generation == 2
                    assert recovery['action_uuid'] == action
                    assert recovery['status'] == 'completed'
                    assert not session.record.get('recovery_attempt_failed')
                    assert not incidents(host, sid, 'recovery_failed')
                    assert [f['message']['content'] for f in users(session.record)] == [LOSS_RECOVERY_TEXT]
            finally:
                if held:
                    lock.__exit__(None, None, None)

        asyncio.run(scenario())
