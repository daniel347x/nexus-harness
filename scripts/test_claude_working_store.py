"""R4 History capture, forget and restore proofs (the survivors of the former working-store lifetime proofs).

The event log, the row-set working store and its Projector are gone in Phase 3, so this module keeps only the proof
that never depended on them: History capture -> real forget -> History-only read -> restore preserves program
hierarchy and all four permanent favorite keys. No fixture projects rows and no test reads a dead table.
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import os
from pathlib import Path
import sys
import uuid

REPO_ROOT = Path(__file__).resolve().parents[1]
PANE_DIR = REPO_ROOT / 'transcription-pane'
if str(PANE_DIR) not in sys.path:
    sys.path.insert(0, str(PANE_DIR))

import item_keys
import history_trim as t
import oc_history as h
from oc_pins import SessionPins
from claude_headless.host import Host
from claude_headless.store import private_dir
from test_claude_headless_host import auth, builder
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


def host_in(path):
    """An unserved host whose own store treats this fixture's cursors as the plain 'store' identity."""
    host = Host(path / 'state', path / 'host.sock', builder, auth)
    with host.store.batch():
        host.store.db.execute("UPDATE meta SET value='store' WHERE key='identity'")  # the fixtures' cursors
    host.store.identity = 'store'
    return host


def close(host):
    host.store.db.close()
    os.close(host.host_lock)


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
    host = host_in(tmp_path / 'host')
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
            # Phase 3 dropped the event log, the row tables and the working store: their tables must not exist.
            tables = {row[0] for row in host.store.db.execute(
                "SELECT name FROM sqlite_master WHERE type='table'")}
            assert not tables & {'events', 'working_store', 'rows', 'row_parts', 'row_keys',
                                 'row_diagnostics', 'row_incidents', 'inventory_duplicates_seen'}
            assert not tx_path.exists() and not run_dir.exists()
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
        close(host)
