"""Fresh ACP setup against the real production Store/Syncer owner, without native inference."""
import asyncio
import json
from pathlib import Path
import uuid

from claude_headless import syncer
from test_agy_runtime import Harness, settled_state, until


def test_real_group_syncer_covers_setup_input_and_hook_responses(tmp_path):
    """The old caller fails here with the actual missing Syncer.barrier attribute."""
    previous = syncer.start_override('group')

    async def scenario():
        rig = Harness(tmp_path)
        await rig.start()
        owner = rig.host.syncer
        pending = None
        try:
            assert isinstance(owner, syncer.Syncer) and owner.state == 'running'
            assert rig.host.store.db.execute('PRAGMA synchronous').fetchone()[0] == 1
            _, native = await rig.launch()
            assert native.record.get('setup_complete'), native.record.get('terminal_error')
            assert native.record['choices']['verified']
            assert native.record['native_session_id']

            # The real owner must hold an uncovered commit, not just expose the
            # right method name. No Store transaction or deferred scope spans an await.
            with owner.lock:
                owner.hold.set()
            await until(lambda: not owner.in_cycle)
            with rig.host.store.deferred():
                rig.host.store.agy_put('control', native.sid, {
                    'status': 'fixture durability sentinel', 'generation': 1}, 'durability sentinel')
            target = rig.host.store.commit_seq
            assert owner.durable_seq < target
            pending = asyncio.create_task(native.durable())
            await until(lambda: bool(owner.waiters) or pending.done())
            assert not pending.done()
            owner.hold.clear()
            await pending
            pending = None
            assert owner.durable_seq >= target

            mid = str(uuid.uuid4())
            receipt = await rig.client.acall(
                'antigravity', operation='send', execution_id=native.record['execution_id'],
                generation=1, message_uuid=mid, original='offline durability fixture',
                submitted='offline durability fixture')
            assert receipt['accepted']
            await until(lambda: rig.host.store.agy_get('receipt', native.sid, mid).get('completed'))
            await native.durable()
            assert native.record.get('terminal_error') is None
            assert settled_state(rig.host.antigravity, native.record['execution_id'])['phase'] == 'done'
            controls = rig.host.store.agy_records('control', native.sid)
            assert all(row.get('status') == 'responded' for row in controls
                       if row.get('method') in ('initialize', 'session/new', 'session/set_config_option', 'session/prompt'))

            # This also exercises the separate Runtime.hook durability call.
            # A permissive native peer can continue after a failed hook, so native
            # completion alone is insufficient: each actual shim must have returned.
            hooks = rig.host.store.agy_records('hook', native.sid)
            assert {hook['event'] for hook in hooks} >= {
                'SessionStart', 'PreInvocation', 'PostInvocation', 'Stop'}
            assert all(hook['state'] == 'emitted' for hook in hooks)
            assert b'AttributeError' not in (Path(native.record['run_dir']) / 'stderr.bin').read_bytes() \
                if (Path(native.record['run_dir']) / 'stderr.bin').exists() else True
            prompt_frames = [json.loads(line) for line in
                             (Path(native.record['run_dir']) / 'stdin.bin').read_bytes().splitlines()
                             if json.loads(line).get('method') == 'session/prompt']
            assert len(prompt_frames) == 1
        finally:
            owner.hold.clear()
            if pending is not None:
                await asyncio.gather(pending, return_exceptions=True)
            await rig.finish()

    try:
        asyncio.run(scenario())
    finally:
        syncer.start_override(previous)
