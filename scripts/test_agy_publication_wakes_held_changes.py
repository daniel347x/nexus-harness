"""Publication is a change ([ap:NQ6Z23] §5.7, §6 R2): the core-path half of the held ``changes`` test.

A caller that received an execution's row as ``card_pending`` at version v asks ``changes(since=v)``. The card
publisher publishes the card, off the loop, and no native write follows: the next ``changes(since=v)`` answers that
execution's row at a version above v, with ``card_version == version``. It runs on a scratch host through its socket
and ``Host.dispatch``, the route stored reads take on the core until R4's Reader. The hold itself (``hold_ms``, the
Reader's ``data_version`` watcher) and a tombstone's publication are R4's and P4's, by the Conductor's ruling
(DECISION [ap:MBACWL] item 1): R4 extends this file with them."""
import asyncio
import json
import threading

from claude_headless import agy_reads
from claude_headless.antigravity import Runtime
from test_agy_read_purity import execution
from test_agy_runtime import Harness, until


def test_publication_answers_changes_above_the_pending_version(tmp_path, monkeypatch):
    held, computing = threading.Event(), threading.Event()
    compute = Runtime.compute_card

    def compute_when_released(runtime, host_uuid):
        computing.set()
        assert held.wait(15), 'the fixture never released the publication'
        return compute(runtime, host_uuid)

    monkeypatch.setattr(Runtime, 'compute_card', compute_when_released)

    async def scenario():
        rig = Harness(tmp_path)
        await rig.start()
        try:
            store = rig.host.store
            record = execution(run_dir=str(tmp_path / 'native run'))
            store.agy_put('execution', record['host_uuid'], record)  # a core write: it marks and wakes the publisher
            await until(computing.is_set)  # the publisher is computing the card, off the loop

            def changes(since):
                return rig.client.acall('antigravity', operation='changes', since=since, limit=200)

            first = await changes(0)
            row, = first['rows']
            assert row['execution_id'] == record['execution_id'] and not first['has_more']
            assert row['card_pending'] and row['phase'] == 'unknown' and row['reasons'] == ['card_pending']
            assert row['card_version'] is None and row['delivery']['complete'] is None
            v = row['version']
            assert first['version'] == v
            assert (await changes(v))['rows'] == []  # nothing newer than v yet
            def control_rows():
                return [(kind, owner, key, json.dumps(body, ensure_ascii=False, sort_keys=True))
                        for kind in ('execution', 'receipt', 'source', 'result',
                                     'control', 'hook', 'hook_sha', 'batch', 'call')
                        for _rowid, owner, key, body in agy_reads.record_rows(store.db, kind)]

            native = control_rows()

            held.set()  # the publisher finishes; no native write follows
            await until(lambda: not agy_reads.card_owed(store.db, record['host_uuid']))
            answer = await changes(v)
            row, = answer['rows']
            assert row['execution_id'] == record['execution_id'] and row['version'] > v
            assert row['card_version'] == row['version'] and 'card_pending' not in row
            assert row['phase'] != 'unknown' and row['delivery']['complete'] is not None
            assert answer['version'] == row['version'] and not answer['has_more']
            # Publication wrote the card and its version, never a native record (§5.7: plain statements, no agy_put).
            assert control_rows() == native
            assert (await changes(row['version']))['rows'] == []
            health = await rig.client.acall('health')
            assert health['antigravity']['backfill']['cards_pending'] == 0
        finally:
            held.set()
            await rig.finish()
    asyncio.run(scenario())
