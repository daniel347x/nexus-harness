"""Line R1 (contract [ap:8QQOSQ] R1.2, R1.5; clarification [ap:BQKQDF] 72): the read rule in file mode, the running
mode a Reader reads, rows_switch, and a held rows_changed's readiness."""
import asyncio
import json
from pathlib import Path
import sqlite3
import time
from urllib.parse import quote

import pytest

from claude_headless import projector
from claude_headless.host import Host
from claude_headless.store import private_dir
from test_claude_projector_identity import SID, close, host_in, project

EID = 'cc-' + SID


def frame(host, n, at):
    store = host.store
    value = {'type': 'assistant', 'uuid': f'a-{n}', 'session_id': SID,
             'message': {'role': 'assistant', 'id': f'm-{n}', 'content': [{'type': 'text', 'text': f'n {n}'}]}}
    raw = (json.dumps(value) + '\n').encode()
    with store.batch():
        private_dir(store.path(SID, 1, 'stdout').parent)
        offset = store.append_bytes(SID, 1, 'stdout', raw)
        return store.event(SID, 1, 'native_frame', {'type': 'assistant'}, 'stdout', offset, len(raw), at, _frame=raw)


def reader_store(root):
    """A Reader worker's stand-in (as line B's read_store builds it): the store on a read-only connection, no mode."""
    db = sqlite3.connect(f'file:{quote(str(Path(root) / "host.sqlite3"))}?mode=ro', uri=True, isolation_level=None,
                         check_same_thread=False)
    db.row_factory = sqlite3.Row
    db.execute('PRAGMA query_only=1')
    return projector._stand_in(root, db, db.execute("SELECT value FROM meta WHERE key='identity'").fetchone()[0])


def test_as_of_is_the_sets_watermark_and_a_trailing_set_answers_queued(tmp_path):
    host = host_in(tmp_path, 'file')
    try:
        now = time.time()
        for n in range(3):
            frame(host, n, now)
        head = host.rows(EID, limit=10)
        assert (head['status'], head['as_of'], head['rows']) == ('queued', 0, [])  # no set anywhere yet
        project(host)
        head = host.rows(EID, limit=10)
        assert (head['status'], head['as_of'], len(head['rows'])) == ('complete', 3, 3)
        frame(host, 3, time.time() - 5)  # past built_through and older than 2.0 s: trails
        head = host.rows(EID, limit=10)
        assert (head['status'], head['as_of'], len(head['rows'])) == ('queued', 3, 3)
        assert all(row['changed'] <= 3 for row in host.rows_changed(EID, since_changed=3)['rows'])  # nothing past as_of
        project(host)
        head = host.rows(EID, limit=10)
        assert (head['status'], head['as_of'], len(head['rows'])) == ('complete', 4, 4)
        frame(host, 4, time.time())  # fresh and within 250: complete through as_of, the new row not yet in it
        head = host.rows(EID, limit=10)
        assert (head['status'], head['as_of'], len(head['rows'])) == ('complete', 4, 4)
        changed = host.rows_changed(EID, since_changed=4)
        assert changed['as_of'] == 4 and all(row['changed'] <= 4 for row in changed['rows'])
        fresh = time.time()
        for n in range(5, 5 + 251):
            frame(host, n, fresh)
        assert host.row_witnesses(EID)['status'] == 'queued'  # more than 250 past built_through
        project(host)
        head = host.rows(EID, limit=500)
        assert (head['status'], head['as_of'], len(head['rows'])) == ('complete', 256, 256)
        # A caller that remembered as_of 4 misses nothing: since_changed continues exactly.
        assert [row['changed'] for row in host.rows_changed(EID, since_changed=4, after_seq=10**9, limit=500)['rows']] == \
            list(range(5, 257))
    finally:
        close(host)


def test_a_reader_stand_in_reads_the_running_mode_and_answers_as_the_core(tmp_path):
    host = host_in(tmp_path, 'file')
    stand_in = reader_store(host.root)
    try:
        now = time.time()
        for n in range(4):
            frame(host, n, now)
        project(host)
        assert host.store.db.execute("SELECT value FROM meta WHERE key='rows_projection_running'").fetchone()[0] == 'file'
        assert not hasattr(stand_in, 'rows_projection')

        class ReadHost:  # line B's read_host: the row methods unbound on a stand-in with only `store`
            rows, rows_changed, row_state = Host.rows, Host.rows_changed, Host.row_state
            row_witnesses, row_diagnostics = Host.row_witnesses, Host.row_diagnostics
        shim = ReadHost()
        shim.store = stand_in
        for name, params in (('rows', {}), ('rows_changed', {'since_changed': 1}), ('row_witnesses', {}),
                             ('row_diagnostics', {})):
            assert getattr(shim, name)(EID, **params) == getattr(host, name)(EID, **params)
        held = {'execution_id': EID, 'scope': 'main', 'after_seq': 10**9}  # a caller past every row changed at 4
        assert projector.ready(stand_in, held, 3)
        assert not projector.ready(stand_in, held, 4)
        frame(host, 9, now)
        assert not projector.ready(stand_in, held, 4)  # committed to the store, not yet projected: nothing to wake for
        project(host)
        assert projector.ready(stand_in, held, 4)
    finally:
        stand_in.db.close()
        close(host)


def test_inline_is_todays_answer_and_writes_only_the_running_key(tmp_path):
    host = host_in(tmp_path, 'inline')
    try:
        assert host.projector is None and host.store.rows_writer == host.append_rows
        assert host.store.db.execute("SELECT value FROM meta WHERE key='rows_projection_running'").fetchone()[0] == 'inline'
        assert host.store.db.execute("SELECT value FROM meta WHERE key='rows_projection'").fetchone() is None
        now = time.time()
        for n in range(3):
            frame(host, n, now)
        assert not (host.root / 'rows.sqlite3').exists()
        head = host.rows(EID, limit=10)
        assert (head['status'], head['as_of'], len(head['rows'])) == ('complete', 3, 3)
        assert projector.ready(host.store, {'execution_id': EID}, 2)
    finally:
        close(host)


def test_rows_switch_stores_the_next_mode_only(tmp_path):
    host = host_in(tmp_path, 'inline')
    try:
        async def ask(**params):
            return await host.dispatch({'method': 'rows_switch', 'params': params})
        assert asyncio.run(ask()) == {'mode': 'inline', 'next': 'inline', 'takes_effect': 'next warm restart'}
        assert asyncio.run(ask(to='file')) == {'mode': 'inline', 'next': 'file', 'takes_effect': 'next warm restart'}
        assert host.projector is None and host.store.rows_writer == host.append_rows  # this run never changes
        for bad in ({'to': 'on'}, {'to': 'file', 'now': True}):
            with pytest.raises(ValueError):
                asyncio.run(ask(**bad))
    finally:
        close(host)
    again = Host(tmp_path / 'state', tmp_path / 'host.sock', None, None)  # no override: the stored key decides
    try:
        assert again.projector is not None and again.store.rows_writer is None
        assert again.store.db.execute("SELECT value FROM meta WHERE key='rows_projection_running'").fetchone()[0] == 'file'
        assert asyncio.run(again.dispatch({'method': 'rows_switch', 'params': {'to': 'inline'}})) == {
            'mode': 'file', 'next': 'inline', 'takes_effect': 'next warm restart'}
        assert again.health_parts[-1]()['rows_projection']['next'] == 'inline'
    finally:
        close(again)


def test_current_override_reads_what_start_override_set_and_nothing_else():
    previous = projector.start_override('file')
    try:
        assert projector.current_override() == 'file' and projector.start_override(None) == 'file'
        assert projector.current_override() is None
    finally:
        projector.start_override(previous)
