"""Line R1 (contract [ap:8QQOSQ] R1.6, R1.9 item 3): both ways. A store run in file mode is started by an inline host
(today's code path, unchanged: R1.9 item 1): it starts, requeues, backfills its gap from raw, and its four verbs then
equal the rows file's. File mode again continues each rows-file set from its own built_through, with no re-seed."""
import asyncio
import json

from test_claude_projector_identity import SID, close, feed, fixture, host_in, project, walk, without
from test_claude_rows_backfill import backfill_to_idle

EID = 'cc-' + SID


def legacy_set(host):
    row = host.store.db.execute('SELECT body FROM row_sets WHERE sid=?', (SID,)).fetchone()
    return json.loads(row[0]) if row else None


def test_file_then_inline_then_file_again(tmp_path):
    source = fixture('synthetic')
    for receipt in source.receipts.values():
        receipt['completed'] = True  # a finished conversation: start skips it (finished_at_start), writing no event
    third = len(source.events) // 3
    root = tmp_path / 'store'
    filed = host_in(root, 'file')
    try:
        # Its session record, as every real conversation has: the inline host's start requeues by record.
        filed.store.put('sessions', SID, {'native_uuid': SID, 'execution_id': EID, 'generation': 1,
                                          'state': 'exited', 'owner': 'gone'})
        feed(filed, source, source.events[:third])
        project(filed, events_from=filed.projector.events_from)
        in_file = filed.rows(EID, limit=1)
        assert in_file['as_of'] == third and legacy_set(filed) is None  # file mode wrote no legacy row
    finally:
        close(filed)
    inline = host_in(root, 'inline')
    try:
        assert inline.projector is None
        requeued = legacy_set(inline)
        assert requeued is not None and requeued['status'] == 'queued' and requeued['built_through'] == 0
        asyncio.run(backfill_to_idle(inline))
        assert legacy_set(inline)['status'] == 'complete' and legacy_set(inline)['built_through'] == third
        # Its four verbs now equal the rows file's (each set its own epoch: two sets built independently).
        caught_up = walk(inline)
        feed(inline, source, source.events[third:2 * third])  # the inline host goes on projecting in-line
        assert inline.rows(EID, limit=1)['as_of'] == 2 * third
    finally:
        close(inline)
    again = host_in(root, 'file')
    try:
        from claude_headless import projector
        reader = projector.open_read(again.root)
        try:
            kept = json.loads(reader.execute('SELECT body FROM row_sets WHERE sid=?', (SID,)).fetchone()[0])
        finally:
            reader.close()
        assert kept['epoch'] == in_file['epoch'] and kept['built_through'] == third  # the same set, never re-seeded
        assert without(walk(again), 'epoch') == without(caught_up, 'epoch')  # rows file at `third` == inline's
        feed(again, source, source.events[2 * third:])
        project(again, events_from=again.projector.events_from)
        head = again.rows(EID, limit=1)
        assert head['epoch'] == in_file['epoch'] and head['as_of'] == len(source.events)
        assert legacy_set(again)['built_through'] == 2 * third  # file mode leaves the legacy set where inline left it
    finally:
        close(again)
