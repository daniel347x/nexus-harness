"""Line R1 (contract [ap:8QQOSQ] R1.1, R1.9 item 5; clarification [ap:BQKQDF] 72): in file mode the core's own
connection runs no statement naming a row table during a streaming run, except the named allowances. Shown passing,
failing on a planted violation (an append projection on the core), and passing again; the per-session allowances do not
grow with frames streamed."""
import asyncio
import os
import re
import sys
import uuid

import pytest

from claude_headless import projector
from test_claude_headless_host import send, setup, teardown, until

ROW_TABLE = re.compile(r'\b(row_sets|rows|row_parts|row_keys|row_diagnostics|row_incidents)\b')
# Where an allowed row-table statement comes from ([ap:BQKQDF] 72): by the function on the stack that issued it.
ALLOWED = {
    'Store.forget_batch': 'forget',                  # forget's legacy deletions: for good
    'NativeSession.__init__': 'session_start',      # one row_sets read per session start: for good
    'takeover': 'adoption',                          # adoption's requeue: for good
    # RowSetCounters.update and RowSetCounters.__init__ are gone ([ap:BQKQDF] 72(c)): in file mode the store loads no
    # row counters and tracks no row touches (line E, R1.10's first request), so neither runs here.
}


def who():
    frame = sys._getframe(2)
    while frame is not None:
        tag = ALLOWED.get(frame.f_code.co_qualname)
        if tag is not None:
            return tag
        frame = frame.f_back
    return 'other'


async def streaming_run(tmp_path, sends, plant=False):
    previous = projector.start_override('file')
    try:
        host, serving, client, row, session = await setup(tmp_path)
    finally:
        projector.start_override(previous)
    seen = []
    try:
        assert host.projector is not None and host.store.rows_writer is None and host.rows_backfill_task is None
        await until(lambda: host.projector.state == 'serving')
        host.store.db.set_trace_callback(lambda sql: seen.append((sql, who())) if ROW_TABLE.search(sql) else None)
        if plant:
            host.store.rows_writer = host.append_rows  # the planted violation: an inline projection on the core
        for n in range(sends):
            mid, _ = await send(client, row, f'message {n}')
            await until(lambda: (host.store.get('receipts', session.sid, mid) or {}).get('completed'))
        await client.acall('health')
        host.store.db.set_trace_callback(None)
        health = await client.acall('health')
        assert health['rows_projection']['mode'] == 'file'
        assert health['rows_projection']['projector']['state'] == 'serving'
        await until(lambda: (host.projector.status.get('events_through') or 0) >= host.store.db.execute(
            'SELECT MAX(seq) FROM events').fetchone()[0] - 5)
        rows = await client.acall('rows', execution_id=row['execution_id'], limit=500)
        assert rows['as_of'] == rows['built_through'] and rows['rows']
    finally:
        host.store.db.set_trace_callback(None)
        await teardown(host, serving)
    return seen


def violations(seen):
    return [sql for sql, tag in seen if tag == 'other']


def counts(seen):
    found = {}
    for _, tag in seen:
        found[tag] = found.get(tag, 0) + 1
    return found


# Temporary containment (Desk-327 [ap:T6673F], decision [ap:NX46DG]): opt-in only while the reported loop is diagnosed.
@pytest.mark.skipif(
    os.environ.get('OC_RUN_PROJECTOR_IO_HAZARD_TESTS') != '1',
    reason='machine I/O hazard: reported to loop in broad runs, writing ~248 GB of temp SQLite (120M write() calls) '
           'and stalling the live Claude host on the ext4 journal; set OC_RUN_PROJECTOR_IO_HAZARD_TESTS=1 to run it, '
           'only under a timeout and a scratch-size cap',
)
def test_the_core_runs_no_row_work_in_file_mode_and_the_guard_bites(tmp_path):
    clean = asyncio.run(streaming_run(tmp_path / 'clean', 2))
    assert violations(clean) == []
    planted = asyncio.run(streaming_run(tmp_path / 'planted', 2, plant=True))
    assert violations(planted), 'the guard must see an append projection on the core'
    assert any('INSERT OR REPLACE INTO rows' in sql for sql in violations(planted))
    longer = asyncio.run(streaming_run(tmp_path / 'again', 6))
    assert violations(longer) == []
    # The per-session allowances do not grow with frames streamed (three times the sends, the same counts).
    assert counts(longer).get('session_start', 0) == counts(clean).get('session_start', 0)
    assert counts(longer).get('adoption', 0) == counts(clean).get('adoption', 0) == 0
