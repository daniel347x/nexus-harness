"""Focused survivors of the former working-store lifetime proofs (contract [ap:DFA71G] §6.3/§9.2).

The inline row-set store and its Projector-backed execution are retired on this branch, so this module keeps only the
assertions that survive independently: event_head non-retreat and zero seq reuse, per-sid working-store revision
isolation, bounded/idempotent retirement of closed streams, raw-error envelopes (event_not_retained, unavailable raw,
short read) and link packet framing, plus R4 History capture -> forget -> restore preserving program hierarchy and all
four permanent favorite keys. No fixture projects rows; no test executes the Projector.
"""
from __future__ import annotations

import asyncio
import collections
import errno
import hashlib
import json
import os
from pathlib import Path
import socket
import sys
import uuid
from types import SimpleNamespace

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
PANE_DIR = REPO_ROOT / 'transcription-pane'
if str(PANE_DIR) not in sys.path:
    sys.path.insert(0, str(PANE_DIR))

import item_keys
import history_trim as t
import oc_history as h
from oc_pins import SessionPins
from claude_headless import reader
from claude_headless.errors import EVENT_NOT_RETAINED, RAW_UNAVAILABLE, error_code, failure_envelope
from claude_headless.lexical import ReaderError
from claude_headless.rows import RowsSource, stream_header
from claude_headless.store import FORGET_TABLES, Store, _stream_retired, private_dir
from test_claude_headless_host import auth, builder
from test_claude_projector_identity import close as close_host, host_in
from test_oc_history import FakeSources, jsonl, record as tx_record


# --------------------------------------------------------------------------------------------- helpers

def seed_mark_store(when=0.0):
    """This test's own migrated engine mark store (W5-A) and prog records gate (W4-B): the favorite checks and
    History's seal ledger read through them. Fixture admission uses the engine's own test hooks."""
    from engine.mark import MarkStore, schema
    from engine.prog import ProgRecords
    from engine.store import Store as EngineStore
    with EngineStore.open() as store:
        schema.ensure(store)
        ProgRecords.ensure(store)
        ProgRecords(store).mark_migrated(at=when)
        return MarkStore(store, clock=lambda: when).mark_migrated_for_test(ts=when)


def _frame(store: Store, sid: str, gen: int, frame: dict, *, at: float) -> str:
    text = json.dumps(frame, ensure_ascii=False, separators=(',', ':'))
    raw = (text + '\n').encode('utf-8')
    private_dir(store.path(sid, gen, 'stdout').parent)
    with store.batch():
        offset = store.append_bytes(sid, gen, 'stdout', raw)
        detail = {key: frame.get(key) for key in ('type', 'subtype', 'uuid', 'session_id', 'parent_tool_use_id')}
        detail['source_index'] = stream_header(text, frame)
        return store.event(sid, gen, 'native_frame', detail, 'stdout', offset, len(raw), at, _frame=raw)


def _closed_stream(store: Store, sid: str, gen: int, msg_id: str, deltas: int, *,
                   at: float = 1800000000.0) -> dict:
    """One complete multi-block assistant turn, tagged, as frames: start, deltas, stops, final assistant."""
    cursors = {}
    with store.batch():
        cursors['start'] = _frame(store, sid, gen, {'type': 'stream_event', 'event': {
            'type': 'message_start', 'message': {'id': msg_id, 'role': 'assistant'}}}, at=at)
        _frame(store, sid, gen, {'type': 'stream_event', 'event': {
            'type': 'content_block_start', 'index': 0, 'content_block': {'type': 'text', 'text': ''}}},
            at=at + 0.01)
        for n in range(deltas):
            cursor = _frame(store, sid, gen, {'type': 'stream_event', 'event': {
                'type': 'content_block_delta', 'index': 0,
                'delta': {'type': 'text_delta', 'text': f'd{n} '}}}, at=at + 0.02 + n * 0.001)
            cursors.setdefault('first_delta', cursor)
            cursors['last_delta'] = cursor
        _frame(store, sid, gen, {'type': 'stream_event', 'event': {
            'type': 'content_block_stop', 'index': 0}}, at=at + 1.0)
        cursors['final'] = _frame(store, sid, gen, {'type': 'assistant', 'uuid': 'final-' + msg_id,
            'message': {'role': 'assistant', 'content': [{'type': 'text', 'text': 'done'}]}}, at=at + 1.1)
    return cursors


def _candidate(store: Store, sid: str, cursors: dict, *, generation: int = 1, scope: str = 'main') -> dict:
    scan = int(cursors['final'].rsplit(':', 1)[1])
    return {'schema': 1, 'store': store.identity, 'store_epoch': '0', 'sid': sid,
            'generation': generation, 'scope': scope, 'origin': cursors['start'],
            'final_through': int(cursors['final'].rsplit(':', 1)[1]),
            'closed_through': scan, 'scan_bound': scan}


def _retire(store: Store, candidate: dict) -> dict:
    """Run retirement passes until the stream completes; return the last answer."""
    answer = store.retire_stream_batch(candidate, limit=2)
    for _ in range(40):
        if answer['status'] == 'complete':
            return answer
        answer = store.retire_stream_batch(candidate, limit=2)
    raise AssertionError(f'retirement made no progress: {answer}')


# --------------------------------------------------------------------------------------------- event log

def test_event_head_never_retreats_and_never_reuses_a_seq(tmp_path):
    st = Store(tmp_path / 'state')
    try:
        sid_a, sid_b = str(uuid.uuid4()), str(uuid.uuid4())
        for sid in (sid_a, sid_b):
            st.put('sessions', sid, {'native_uuid': sid, 'execution_id': 'cc-' + sid,
                                     'generation': 1, 'state': 'exited', 'owner': 'gone'})
        seqs = []
        with st.batch():
            for i in range(10):
                seqs.append(int(st.event(sid_a if i < 6 else sid_b, 1, 'fixture', {'i': i}).rsplit(':', 1)[1]))
        assert st.event_head() == seqs[-1] == 10
        with st.batch():
            st.db.execute('DELETE FROM events WHERE seq IN (1, 5, 10)')  # prefix, middle, tail
        assert st.event_head() == 10
        with st.batch():
            st.db.execute('DELETE FROM events WHERE sid=?', (sid_b,))  # whole session
        assert st.event_head() == 10
        next_cur = st.event(sid_a, 1, 'fixture', {'i': 11})
        assert int(next_cur.rsplit(':', 1)[1]) == 11 and st.event_head() == 11
    finally:
        st.db.close()


# --------------------------------------------------------------------------------------------- retirement

def test_retire_stream_batch_is_bounded_idempotent_and_revision_isolated(tmp_path, monkeypatch):
    st = Store(tmp_path / 'state')
    try:
        sid_a, sid_b = str(uuid.uuid4()), str(uuid.uuid4())
        for sid in (sid_a, sid_b):
            st.put('sessions', sid, {'native_uuid': sid, 'execution_id': 'cc-' + sid,
                                     'generation': 1, 'state': 'exited', 'owner': 'gone'})
        with st.batch():
            st.event(sid_b, 1, 'stdin_intent', {'message_uuid': 'b-1', 'intent_kind': 'user'})
        cursors = _closed_stream(st, sid_a, 1, 'msg-a', 6)
        candidate = _candidate(st, sid_a, cursors)
        # Tagged frames retire with zero raw-file reads.
        raw_reads = []
        original_path = st.path
        monkeypatch.setattr(st, 'path', lambda *a, **kw: (raw_reads.append(a), original_path(*a, **kw))[1])
        total = 0
        answer = st.retire_stream_batch(candidate, limit=2)
        for _ in range(40):
            total += answer['events_removed']
            assert answer['status'] in ('in_progress', 'complete')
            assert answer.get('next') is not None or answer['status'] == 'complete'
            if answer['status'] == 'complete':
                break
            answer = st.retire_stream_batch(candidate, limit=2)
        assert answer['status'] == 'complete'
        assert total == 6  # every text delta retired exactly once
        assert raw_reads == [], f'tagged retirement must not read raw: {raw_reads}'
        assert st.source_revision(sid_a) >= 1 and st.source_revision(sid_b) == 0
        ws = st._working_store_row(sid_a)
        assert st.working_store_status(sid_a)['backlog']['in_progress'] is None
        assert _stream_retired(ws, int(cursors['start'].rsplit(':', 1)[1]))
        # Re-running after completion is an exact idempotent no-op.
        duplicate = st.retire_stream_batch(candidate, limit=250)
        assert duplicate['status'] == 'complete' and duplicate['events_removed'] == 0
        assert duplicate['reason'] == 'already_retired'
        # Operating events survive; the final assistant stays.
        kinds = [row[0] for row in st.db.execute('SELECT kind FROM events WHERE sid=? ORDER BY seq', (sid_a,))]
        assert kinds.count('native_frame') == 4  # start, block start, block stop, final assistant
        assert st.source_revision(sid_b) == 0
    finally:
        st.db.close()


# --------------------------------------------------------------------------------------------- raw errors

def test_raw_errors_keep_their_envelopes(tmp_path, monkeypatch):
    st = Store(tmp_path / 'state')
    try:
        sid = str(uuid.uuid4())
        st.put('sessions', sid, {'native_uuid': sid, 'execution_id': 'cc-' + sid,
                                 'generation': 1, 'state': 'exited', 'owner': 'gone'})
        cursors = _closed_stream(st, sid, 1, 'msg-raw', 3)
        _retire(st, _candidate(st, sid, cursors))
        # A retired delta's cursor is no longer retained.
        with pytest.raises(ValueError) as exc:
            st.raw(cursors['first_delta'])
        assert error_code(exc.value) == EVENT_NOT_RETAINED
        envelope = failure_envelope(exc.value)
        assert envelope['ok'] is False and envelope['code'] == EVENT_NOT_RETAINED
        assert envelope['extra']['retained'] is False
        assert st.raw_frames([cursors['first_delta']])['skipped'] == [
            {'cursor': cursors['first_delta'], 'reason': 'event-not-retained'}]
        # A missing required raw file is a coded unavailable read, never a path leak; RowsSource says 502.
        stdout = st.path(sid, 1, 'stdout')
        saved = stdout.read_bytes()
        stdout.unlink()
        with pytest.raises(ValueError) as exc:
            st.raw(cursors['final'])
        assert error_code(exc.value) == RAW_UNAVAILABLE
        envelope = failure_envelope(exc.value)
        assert envelope['extra'] == {'cursor': cursors['final'], 'reason': 'missing_file'}
        assert str(stdout) not in envelope['message']
        with pytest.raises(ReaderError) as rows_exc:
            RowsSource(st).raw(cursor=cursors['final'])
        assert rows_exc.value.code == 502 and rows_exc.value.status == 'read-failure'
        assert rows_exc.value.error['code'] == RAW_UNAVAILABLE
        # A short file is ENODATA on the store and the RowsSource 410 short-read.
        stdout.write_bytes(saved[:20])
        with pytest.raises(OSError) as exc:
            st.raw(cursors['final'])
        assert exc.value.errno == errno.ENODATA
        with pytest.raises(ReaderError) as short:
            RowsSource(st).raw(cursor=cursors['final'])
        assert short.value.code == 410 and short.value.status == 'short-read'
        # A non-public I/O error stays a plain OSError without a coded envelope.
        stdout.write_bytes(saved)

        def fail_eio(*args, **kwargs):
            raise OSError(errno.EIO, 'input/output error')

        monkeypatch.setattr(Path, 'open', fail_eio)
        with pytest.raises(OSError) as io_exc:
            st.raw(cursors['final'])
        assert error_code(io_exc.value) is None and io_exc.value.errno == errno.EIO
    finally:
        st.db.close()


# --------------------------------------------------------------------------------------------- link framing

def test_child_link_rejects_truncated_and_malformed_packets(tmp_path):
    """A SEQPACKET child link reports MSG_TRUNC and malformed packets as a visible failure and drops the link."""
    async def run():
        loop = asyncio.get_running_loop()
        for fault in ('trunc', 'malformed'):
            messages = []
            stub_fork = SimpleNamespace(children=set(), alive=False)
            child = reader.ChildLink(SimpleNamespace(root=tmp_path), stub_fork, 'projector',
                                     'claude_headless.projector:main', 'claude-projector',
                                     on_message=messages.append, wanted=lambda: False)
            s1, s2 = socket.socketpair(socket.AF_UNIX, socket.SOCK_SEQPACKET)
            try:
                s1.setblocking(False)
                child.sock = s1
                child.loop = loop
                if fault == 'trunc':
                    class _TruncSock:
                        def recvmsg(self, n):
                            return (b'{"op":"status"', [], socket.MSG_TRUNC, None)
                        def fileno(self):
                            return s1.fileno()
                        def close(self):
                            s1.close()
                    child.sock = _TruncSock()
                    child._from_child()
                else:
                    s2.send(b'not-json')
                    child._from_child()
                assert any(message.get('op') == 'failed' for message in messages), (fault, messages)
                assert child.sock is None
            finally:
                s1.close()
                s2.close()
    asyncio.run(run())


# --------------------------------------------------------------------------------------------- History R4

def test_history_capture_forget_restore_preserves_hierarchy_and_favorites(tmp_path, monkeypatch):
    """R4: History capture, real forget, History-only read and restore keep program hierarchy and four favorites."""
    config = tmp_path / 'history-config.json'
    config.write_text(json.dumps({key: str(tmp_path / name) for key, name in (
        ('archive_path', 'archive/archive.sqlite3'), ('export_dir', 'exports'),
        ('originals_dir', 'exports/full-originals'), ('library_dir', 'library'),
        ('lock_dir', 'locks'), ('measure_dir', 'measure'))}), encoding='utf-8')
    monkeypatch.setenv('OC_SESSION_HISTORY_CONFIG', str(config))
    monkeypatch.setenv('OC_TELEMETRY_DIR', str(tmp_path / 'telemetry'))
    monkeypatch.setenv('OC_CLAUDE_HOST_SOCKET', str(tmp_path / 'host/host.sock'))
    monkeypatch.setenv('OPENCODE_BASE', 'http://127.0.0.1:1')
    monkeypatch.setenv('OPENCODE_PASSWORD', 'working-store-test')
    monkeypatch.setattr(h.oc_client, 'oc_request', lambda *a, **kw: (503, 'isolated'))
    monkeypatch.setattr(h.oc_client, 'oc_raw', lambda *a, **kw: (503, 'isolated'))
    monkeypatch.setattr(t, '_freestanding_keeps', lambda: {'conversations': {}, 'targets': [], 'error': None})
    monkeypatch.setattr(t, '_relay_named', lambda cache=None: set())

    settings = h.oc_history_settings.load()
    sid = str(uuid.uuid4())
    eid = 'cc-' + sid
    cc_key = 'claude:' + eid
    sub_key = cc_key + '/agent-child'
    prog_id = 'ABC123'
    host = host_in(tmp_path / 'host', 'file')
    try:
        run_dir = private_dir(host.root / sid / 'g000001')
        (run_dir / 'prompt.md').write_text('program worker prompt', encoding='utf-8')
        tx_path = tmp_path / 'projects' / 'slug' / (sid + '.jsonl')
        sub_tx = tx_path.with_suffix('') / 'subagents' / 'agent-child.jsonl'
        jsonl(tx_path, [
            tx_record('user', 'build the working store', uuid='u-fav-1'),
            {'type': 'assistant', 'uuid': 'a-fav-1', 'timestamp': '2026-10-01T12:34:56.789Z',
             'message': {'id': 'msg_01WorkingStoreFav', 'role': 'assistant', 'content': [
                 {'type': 'text', 'text': 'final answer preserved'},
                 {'type': 'tool_use', 'id': 'toolu_01WorkingStoreFav', 'name': 'Read', 'input': {'file_path': '/fixture'}}]}},
        ])
        jsonl(sub_tx, [tx_record('user', 'subagent work')])
        rec = {
            'native_uuid': sid, 'execution_id': eid, 'generation': 1, 'role': 'worker',
            'state': 'exited', 'owner': 'gone', 'first_launched_at': 1790858000, 'last_activity_at': 1790858096,
            'cwd': '/synthetic', 'run_dir': str(run_dir), 'program': f'[ap:{prog_id}]',
            'socket': '[ap:SOCK01]', 'labels': {'title': 'Worker seat', 'program': f'[ap:{prog_id}]'},
            'native_transcript_path_expected': str(tx_path), 'pending_message_uuids': [],
            'pending_escalations': [], 'requested_model': 'haiku', 'requested_effort': 'low',
            'prompt_sha256': hashlib.sha256(b'program worker prompt').hexdigest(),
        }
        host.store.put('sessions', sid, rec)
        # Establish permanent favorite keys across all four kinds.
        msg_fav_key = item_keys.message_key(cc_key, 'msg_01WorkingStoreFav')
        tool_fav_key = item_keys.call_key(cc_key, 'msg_01WorkingStoreFav', 'toolu_01WorkingStoreFav')
        sess_fav_key = 'session:' + cc_key
        prog_fav_key = 'program:' + prog_id
        assert msg_fav_key == f'item:{cc_key}@msg_01WorkingStoreFav'
        assert tool_fav_key == f'item:{cc_key}@msg_01WorkingStoreFav/toolu_01WorkingStoreFav'
        seed_mark_store()      # the pins live in the engine mark store (W5-A); this test's store is migrated
        pins = SessionPins()
        pins.restore({
            sess_fav_key: {'pinned_at': 100.0, 'mark': 'keep'},
            prog_fav_key: {'pinned_at': 101.0, 'mark': 'keep'},
        })
        item_fav_index = Path(settings.item_favorites_dir) / 'index.json'
        item_fav_index.parent.mkdir(parents=True, exist_ok=True)
        fav_payload = json.dumps({
            'schemaVersion': 1,
            'stars': {
                msg_fav_key: {'key': msg_fav_key, 'kind': 'message', 'starredAt': 102.0},
                tool_fav_key: {'key': tool_fav_key, 'kind': 'tool', 'starredAt': 103.0},
            },
            'retained': {},
        }, indent=2).encode('utf-8')
        item_fav_index.write_bytes(fav_payload)
        con = h.open_archive(settings.archive_path)
        try:
            sources = FakeSources(tmp_path / 'projects', records=[dict(rec)])
            h.archive(con, h.Selection(all=True), sources=sources, settings=settings)
            history_rows = {row['key']: dict(row) for row in con.execute('SELECT * FROM sessions')}
            assert cc_key in history_rows and sub_key in history_rows
            assert history_rows[cc_key]['program_core'] == prog_id
            assert history_rows[sub_key]['parent_key'] == cc_key
            orig_files = {
                'host-record.json': json.dumps(rec).encode('utf-8'),
                f'projects/slug/{sid}.jsonl': tx_path.read_bytes(),
                f'projects/slug/{sid}/subagents/agent-child.jsonl': sub_tx.read_bytes(),
                f'run/{sid}/g000001/prompt.md': (run_dir / 'prompt.md').read_bytes(),
            }
            manifest = {
                'format': 'session-history-original', 'format_version': 1, 'key': cc_key,
                'backend': 'claude', 'id': eid,
                'witnesses': {
                    cc_key: {'kind': 'claude-transcript', 'mtime_ns': tx_path.stat().st_mtime_ns},
                    sub_key: {'kind': 'claude-transcript', 'mtime_ns': sub_tx.stat().st_mtime_ns},
                },
                'files': [{'name': name, 'bytes': len(data), 'sha256': hashlib.sha256(data).hexdigest()}
                          for name, data in orig_files.items()],
            }
            orig_path = Path(settings.originals_dir) / '2026-10' / (cc_key.replace(':', '-') + '.tar.gz')
            t._publish_original(orig_path, [('manifest.json', json.dumps(manifest).encode('utf-8'), 1)]
                                + [(name, data, 1) for name, data in orig_files.items()])
            assert h.read_original(orig_path)['manifest']['key'] == cc_key

            async def do_forget():
                answer = await host.dispatch({'method': 'forget', 'params': {'execution_ids': [eid]}})
                assert answer['accepted'] == [eid]
                await host.forget_task

            asyncio.run(do_forget())
            assert host.store.db.execute('SELECT COUNT(*) FROM events WHERE sid=?', (sid,)).fetchone()[0] == 0
            assert host.store.db.execute('SELECT COUNT(*) FROM working_store WHERE sid=?', (sid,)).fetchone()[0] == 0
            assert not tx_path.exists() and not run_dir.exists()
            assert host.store.replay(sid=sid)['retention']['reason'] == 'conversation_forgotten'
            con.execute('UPDATE sessions SET pruned_at=? WHERE key IN (?,?)', (1790900000, cc_key, sub_key))
            con.commit()
            history_only = {row['key']: dict(row) for row in con.execute('SELECT * FROM sessions')}
            assert history_only[cc_key]['program_core'] == prog_id and history_only[sub_key]['parent_key'] == cc_key
            assert history_only[cc_key]['pruned_at'] is not None

            class _HostBridge:
                def call(self, method, **params):
                    params.pop('wait', None)
                    return asyncio.run(host.dispatch({'method': method, 'params': params}))

            restored = t.restore(cc_key, con=con, settings=settings, sources=sources, host=_HostBridge())
            assert restored['conversations'][0]['original'] == str(orig_path)
            assert tx_path.exists() and sub_tx.exists() and (run_dir / 'prompt.md').exists()
            reinstated = host.store.get('sessions', sid)
            assert reinstated['program'] == f'[ap:{prog_id}]' and not reinstated.get('archived')
            assert pins.get(sess_fav_key) == {'pinned_at': 100.0, 'mark': 'keep'}
            assert pins.get(prog_fav_key) == {'pinned_at': 101.0, 'mark': 'keep'}
            assert item_fav_index.read_bytes() == fav_payload
            parsed = json.loads(item_fav_index.read_text(encoding='utf-8'))['stars']
            assert msg_fav_key in parsed and tool_fav_key in parsed
            assert item_keys.valid(msg_fav_key) and item_keys.valid(tool_fav_key)
        finally:
            con.close()
    finally:
        close_host(host)
