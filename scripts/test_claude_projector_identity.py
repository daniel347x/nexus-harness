"""Line R1 (contract [ap:8QQOSQ] R1.9 item 2): the four row verbs answer byte for byte the same in file mode as inline,
for the same events and frames at the same as_of. The Projector runs in-process here (projector.main until_idle)."""
import json
import os
from pathlib import Path
import sqlite3
import sys

import pytest

import claude_rows_compare as proof
from claude_headless import projector
from claude_headless.host import Host
from claude_headless.rows import RowProjector
from claude_headless.store import private_dir
from test_claude_headless_host import auth, builder

PANE_TESTS = Path(__file__).resolve().parents[1] / 'transcription-pane/tests'
SID = '11111111-1111-4111-8111-111111111111'
ROW_TABLES = ('row_sets', 'rows', 'row_parts', 'row_keys', 'row_diagnostics', 'row_incidents')


def host_in(path, mode):
    previous = projector.start_override(mode)
    try:
        host = Host(path / 'state', path / 'host.sock', builder, auth)
    finally:
        projector.start_override(previous)
    with host.store.batch():
        host.store.db.execute("UPDATE meta SET value='store' WHERE key='identity'")  # the fixtures' cursors
    host.store.identity = 'store'
    return host


def close(host):
    for name in ('_rows_file_reader', '_rows_legacy_reader'):
        cached = getattr(host.store, name, None)
        reader = cached[1] if isinstance(cached, tuple) else cached
        if reader is not None and reader is not host.store:
            reader.db.close()
    host.store.db.close()
    os.close(host.host_lock)


def fixture(case):
    sys.path.insert(0, str(PANE_TESTS))
    from test_rows_golden import fixture_host
    return fixture_host(case)


def feed(host, source, events=None):
    store = host.store
    for mid, receipt in source.receipts.items():
        store.put('receipts', SID, receipt, mid)
    for e in source.events if events is None else events:
        with store.batch():
            raw = source.raw.get(e['cursor'])
            offset = None
            if raw is not None:
                private_dir(store.path(SID, e['generation'], 'stdout').parent)
                offset = store.append_bytes(SID, e['generation'], 'stdout', raw)
            cursor = store.event(SID, e['generation'], e['kind'], e['detail'], e.get('stream'), offset,
                                 len(raw) if raw is not None else None, e['time'], _frame=raw)
            assert cursor == e['cursor']


def project(host, events_from=0):
    return projector.main(None, {'root': str(host.root), 'events_from': events_from, 'until_idle': True})


def walk(host, sid=SID):
    """Every page and scope of the four verbs, followed to their ends, plus their error replies: the read-only live
    proof's own walk (``claude_rows_compare.verb_walk``), so these fixtures prove the walker the live store is proven
    with."""
    eid = 'cc-' + sid
    return [[name, params, value] for name, params, value in
            proof.verb_walk(lambda name, **params: getattr(host, name)(eid, **params))]


def without(replies, key):
    for _, _, value in replies:
        if isinstance(value, dict):
            value.pop(key, None)
    return replies


@pytest.mark.parametrize('case', ['last-reply', 'u06b-stream', 'synthetic'])
def test_four_verbs_equal_inline_on_the_golden_fixtures(tmp_path, case):
    source = fixture(case)
    inline, filed = host_in(tmp_path / 'inline', 'inline'), host_in(tmp_path / 'file', 'file')
    try:
        assert inline.projector is None and filed.projector is not None and filed.store.rows_writer is None
        feed(inline, source)
        feed(filed, source)
        assert filed.store.db.execute('SELECT COUNT(*) FROM row_sets').fetchone()[0] == 0  # the core wrote no row
        numbers = project(filed)
        assert numbers['behind_sets'] == 0 and numbers['unreadable'] == 0
        expected, got = walk(inline), walk(filed)
        newest = len(source.events)
        assert expected[0][2]['as_of'] == got[0][2]['as_of'] == newest  # the same as_of: complete through the newest
        # The one value allowed to differ: the epoch of a set the Projector started empty (no legacy set here).
        epochs = {r[2]['epoch'] for r in got if isinstance(r[2], dict) and r[2].get('epoch')}
        assert len(epochs) == 1 and epochs != {r[2]['epoch'] for r in expected if isinstance(r[2], dict) and r[2].get('epoch')}
        assert without(got, 'epoch') == without(expected, 'epoch')
    finally:
        close(inline)
        close(filed)


# Temporary containment (Desk-327 [ap:T6673F], decision [ap:NX46DG]): opt-in only while the reported loop is diagnosed.
@pytest.mark.skipif(
    os.environ.get('OC_RUN_PROJECTOR_IO_HAZARD_TESTS') != '1',
    reason='machine I/O hazard: reported to loop in broad runs, writing ~248 GB of temp SQLite (120M write() calls) '
           'and stalling the live Claude host on the ext4 journal; set OC_RUN_PROJECTOR_IO_HAZARD_TESTS=1 to run it, '
           'only under a timeout and a scratch-size cap',
)
def test_every_page_cut_by_the_pass_budget_still_equals_inline_and_never_leaves_complete(tmp_path, monkeypatch):
    """R1.4's bound, enforced inside a first page too: with no budget at all every append is cut after one event, the
    set stays complete a few events behind and its conversation is read again next pass. The rows still equal inline
    byte for byte, every pass progresses, and no set ever left complete."""
    source = fixture('synthetic')
    inline, filed = host_in(tmp_path / 'inline', 'inline'), host_in(tmp_path / 'file', 'file')
    try:
        for host in (inline, filed):
            feed(host, source)
            other(host, 9)
        monkeypatch.setattr(projector, 'PASS_SECONDS', projector.COMMIT_HEADROOM)  # every deadline already passed
        numbers = project(filed)
        assert numbers['left_complete'] == 0 and numbers['behind_sets'] == 0 and numbers['unreadable'] == 0
        assert numbers['passes'] >= len(source.events)  # one event a pass: every page was cut, every pass progressed
        for sid in (SID, SID2):
            assert without(walk(filed, sid), 'epoch') == without(walk(inline, sid), 'epoch')
    finally:
        close(inline)
        close(filed)


def test_rows_file_schema_is_read_from_the_stores_own_sqlite_master(tmp_path):
    host = host_in(tmp_path, 'file')
    try:
        project(host)
        rows_file = sqlite3.connect(host.root / 'rows.sqlite3')
        try:
            def schema(db):
                return sorted(tuple(r) for r in db.execute(
                    "SELECT type, name, tbl_name, sql FROM sqlite_master WHERE tbl_name IN (%s)"
                    % ','.join('?' * len(ROW_TABLES)), ROW_TABLES))
            assert schema(rows_file) == schema(host.store.db)
            names = {r[0] for r in rows_file.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            assert names == set(ROW_TABLES) | {'rows_meta'}  # no table name the store has, beside the six (item 6)
            meta = dict(rows_file.execute('SELECT key, value FROM rows_meta'))
            assert meta['schema'] == '1' and meta['store'] == 'store'
            assert oct((host.root / 'rows.sqlite3').stat().st_mode & 0o777) == '0o600'
            assert rows_file.execute('PRAGMA journal_mode').fetchone()[0] == 'wal'
        finally:
            rows_file.close()
    finally:
        close(host)


def test_a_legacy_set_is_seeded_whole_and_continues_with_its_own_epoch(tmp_path):
    """Inline first (the legacy set), then file mode on the same store: the rows file copies the legacy set (same
    epoch, same built_through) and projects only what follows, equal to an inline host fed everything."""
    source = fixture('synthetic')
    half = len(source.events) // 2
    reference = host_in(tmp_path / 'reference', 'inline')
    first = host_in(tmp_path / 'store', 'inline')
    try:
        feed(reference, source)
        feed(first, source, source.events[:half])
        legacy = first.rows('cc-' + SID, limit=1)
        assert legacy['built_through'] == half and legacy['status'] == 'complete'
    finally:
        close(first)
    second = host_in(tmp_path / 'store', 'file')
    try:
        feed(second, source, source.events[half:])
        project(second, events_from=second.projector.events_from)
        seeded = second.rows('cc-' + SID, limit=1)
        assert seeded['epoch'] == legacy['epoch'] and seeded['as_of'] == len(source.events)
        # Seeded, the set keeps the legacy epoch; the reference host's own set has its own fresh one.
        assert without(walk(second), 'epoch') == without(walk(reference), 'epoch')
        # The legacy set was never written in file mode.
        stored = json.loads(second.store.db.execute('SELECT body FROM row_sets WHERE sid=?', (SID,)).fetchone()[0])
        assert stored['built_through'] == half
    finally:
        close(reference)
        close(second)


SID2 = '22222222-2222-4222-8222-222222222222'


def other(host, n):
    """A second conversation's plain assistant frames, fed after the fixture's."""
    store = host.store
    for k in range(n):
        frame = {'type': 'assistant', 'uuid': f'other-{k}', 'session_id': SID2,
                 'message': {'role': 'assistant', 'id': f'm-{k}', 'content': [{'type': 'text', 'text': f'other {k}'}]}}
        raw = (json.dumps(frame) + '\n').encode()
        with store.batch():
            private_dir(store.path(SID2, 1, 'stdout').parent)
            offset = store.append_bytes(SID2, 1, 'stdout', raw)
            store.event(SID2, 1, 'native_frame', {'type': 'assistant'}, 'stdout', offset, len(raw), 1800000500 + k,
                        _frame=raw)


def test_a_set_that_fails_projection_is_unreadable_and_no_other_set_is_affected(tmp_path, monkeypatch):
    """R1.4: a failed projection rolls that set's work in the pass back and saves it unreadable. Inline projects one
    event per read, the Projector a pass at a time, so the rows each keeps before the failure differ; what must hold:
    both unreadable, nothing past the file set's as_of, and every other set byte for byte."""
    source = fixture('synthetic')
    original = RowProjector.project

    def failing(self, event, frame):
        if event['cursor'] == 'store:12':
            raise RuntimeError('fixture: projection failed')
        return original(self, event, frame)
    monkeypatch.setattr(RowProjector, 'project', failing)
    inline, filed = host_in(tmp_path / 'inline', 'inline'), host_in(tmp_path / 'file', 'file')
    try:
        for host in (inline, filed):
            feed(host, source)
            other(host, 9)
        numbers = project(filed)
        assert numbers['unreadable'] == 1 and numbers['unreadable_ids'] == ['cc-' + SID]
        expected, got = walk(inline), walk(filed)
        assert expected[0][2]['status'] == got[0][2]['status'] == 'unreadable'
        assert expected[0][2]['as_of'] == len(source.events)          # inline: the newest event, as today
        head = got[0][2]
        assert head['as_of'] == head['built_through'] <= expected[0][2]['built_through']
        assert all(row['changed'] <= head['as_of'] for _, _, page in got if isinstance(page, dict)
                   for row in page.get('rows', []))
        assert without(walk(filed, SID2), 'epoch') == without(walk(inline, SID2), 'epoch')
    finally:
        close(inline)
        close(filed)


def test_a_rows_file_from_another_store_epoch_is_renamed_aside_and_made_again(tmp_path):
    """[ap:BQKQDF] 77 (line R2): after a machine crash the store may lose its last commits, so a rows file whose
    recorded store_epoch differs from meta.store_epoch is set aside, never deleted; absent on both sides reads as 0."""
    source = fixture('synthetic')
    host = host_in(tmp_path, 'file')
    try:
        feed(host, source)
        project(host)
        assert host.rows('cc-' + SID, limit=1)['as_of'] == len(source.events)
        project(host)  # no epoch on either side: the same file, kept
        assert not list(host.root.glob('rows.sqlite3.bad-*'))
        with host.store.batch():
            host.store.db.execute("INSERT OR REPLACE INTO meta VALUES ('store_epoch', '2')")
        project(host)
        assert [p.name for p in host.root.glob('rows.sqlite3.bad-*') if not p.name.endswith(('-wal', '-shm'))]
        rows_file = sqlite3.connect(host.root / 'rows.sqlite3')
        try:
            assert dict(rows_file.execute('SELECT key, value FROM rows_meta'))['store_epoch'] == '2'
        finally:
            rows_file.close()
        assert host.rows('cc-' + SID, limit=1)['as_of'] == len(source.events)  # projected again from raw
    finally:
        close(host)
