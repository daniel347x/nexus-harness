"""P2 §6 H3.3: start-up reconstruction skips already-gone Neon executions, backfill_tick fills
warm['ended'] and warm['pipe'] in <= 20 ms slices, start-to-serve differs by < 20% between 200
and 2,000 ended executions, and adopted sessions verify full prefixes off the loop."""
import asyncio
import json
import os
from pathlib import Path
import subprocess
import sys
import threading
import time
import uuid

import pytest

from claude_headless import agy_context
from claude_headless.agy_context import TAIL_WINDOW
from claude_headless.antigravity import Native, Runtime
from claude_headless.client import Client
from claude_headless.host import Host
from claude_headless.store import Store
from test_agy_context import model_row, record_at, source_at

SCRIPTS_DIR = Path(__file__).resolve().parent


def _gone_record(root: Path, sid: str, *, pipe: bool = False) -> dict:
    return {
        'backend': 'antigravity',
        'host_uuid': sid,
        'execution_id': 'agy-' + sid,
        'native_session_id': str(uuid.uuid4()),
        'generation': 1,
        'role': 'worker',
        'owner': 'gone',
        'state': 'exited',
        'own_turn': 'idle',
        'fully_idle': True,
        'channels': None if pipe else 1,
        'run_dir': str(root / 'antigravity' / sid / 'generation-1'),
        'cwd': str(root / 'antigravity' / sid / 'workspace'),
        'model': 'gemini-4-neon',
        'effort': 'xhigh',
        'agent': 'quick-neon-xhigh',
        'system_prompt': 'fixture prompt',
        'labels': {'kind': 'quick'},
    }


def _seed_ended_store(root: Path, count: int) -> None:
    root.mkdir(parents=True, exist_ok=True)
    store = Store(root)
    try:
        with store.batch(defer_sync=True):
            for i in range(count):
                sid = str(uuid.uuid4())
                store.agy_put('execution', sid, _gone_record(root, sid, pipe=(i % 10 == 0)))
        store.db.execute('UPDATE agy_backfill SET card=1')
        store.db.commit()
        store.db.execute('PRAGMA wal_checkpoint(TRUNCATE)')
    finally:
        store.db.close()


def _measure_start_to_serve(root: Path) -> tuple[float, float | None]:
    sock = root / 'h.sock'
    if sock.exists():
        sock.unlink()
    t0 = time.monotonic()
    proc = subprocess.Popen(
        [sys.executable, str(SCRIPTS_DIR / 'claude_host.py'),
         '--state-root', str(root), '--socket-path', str(sock), 'serve'],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.PIPE,
    )
    reconstruct_ms = None
    try:
        client = Client(sock)
        while True:
            if proc.poll() is not None:
                raise RuntimeError('host exited before serving: ' + proc.stderr.read().decode('utf-8', 'replace'))
            if sock.exists():
                try:
                    client.call('health')
                    break
                except Exception:
                    pass
            time.sleep(0.002)
        elapsed_ms = (time.monotonic() - t0) * 1000.0
    finally:
        proc.terminate()
        try:
            _, err = proc.communicate(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill()
            _, err = proc.communicate()
    for line in err.decode('utf-8', 'replace').splitlines():
        if 'bound;' in line and 'startup=' in line:
            try:
                payload = json.loads(line.split('startup=', 1)[1])
                reconstruct_ms = payload.get('reconstruct_ms')
            except ValueError:
                pass
    return elapsed_ms, reconstruct_ms


@pytest.mark.exclusive
def test_host_start_to_serve_200_vs_2000_ended_executions_within_20_percent(tmp_path):
    """P2 §6 H3.3: start-to-serve with 200 vs 2,000 stored ended executions differs by < 20%."""
    r200 = tmp_path / 'n200'
    r2000 = tmp_path / 'n2000'
    _seed_ended_store(r200, 200)
    _seed_ended_store(r2000, 2000)

    # Native controls and records_version must not change. The feed version may advance when
    # a derived card is published; publication is not a rewrite of a gone execution.
    st_check = Store(r2000)
    controls_before = [tuple(row) for row in st_check.db.execute('SELECT * FROM agy_sessions ORDER BY host_uuid')]
    versions_before = [tuple(row) for row in st_check.db.execute(
        'SELECT host_uuid,records_version FROM agy_versions ORDER BY host_uuid')]
    st_check.db.close()

    # One warmup pass so Python bytecode/OS page cache is uniform across both sizes
    _measure_start_to_serve(r200)

    paired = {200: [], 2000: []}
    for _ in range(5):
        paired[200].append(_measure_start_to_serve(r200))
        paired[2000].append(_measure_start_to_serve(r2000))

    results = {}
    for count in (200, 2000):
        samples = paired[count]
        times = sorted(s[0] for s in samples)
        recs = sorted(s[1] for s in samples if s[1] is not None)
        results[count] = {
            'median_ms': round(times[2], 2),
            'samples_ms': [round(t, 2) for t in times],
            'median_reconstruct_ms': round(recs[len(recs) // 2], 2) if recs else None,
        }

    st_after = Store(r2000)
    controls_after = [tuple(row) for row in st_after.db.execute('SELECT * FROM agy_sessions ORDER BY host_uuid')]
    versions_after = [tuple(row) for row in st_after.db.execute(
        'SELECT host_uuid,records_version FROM agy_versions ORDER BY host_uuid')]
    st_after.db.close()
    assert controls_after == controls_before, 'start-up must leave already-gone controls untouched'
    assert versions_after == versions_before, 'start-up must not advance native control versions'

    t200 = results[200]['median_ms']
    t2000 = results[2000]['median_ms']
    diff_ratio = abs(t2000 - t200) / t200
    print(json.dumps({'start_to_serve': results, 'diff_pct': round(diff_ratio * 100, 2)}))
    assert diff_ratio < 0.20, f'start-to-serve grew by {diff_ratio * 100:.1f}% ({t200:.1f}ms -> {t2000:.1f}ms)'


def test_startup_reconstructs_live_unknown_closing_and_setup_failed_only(tmp_path):
    """Host start skips already-gone records untouched, while still reconstructing owned, unknown,
    closing, and failed-setup executions."""
    root = tmp_path / 'mixed'
    root.mkdir()
    store = Store(root)
    gone_ids = []
    try:
        with store.batch(defer_sync=True):
            for i in range(10):
                sid = str(uuid.uuid4())
                gone_ids.append(sid)
                store.agy_put('execution', sid, _gone_record(root, sid, pipe=False))
            for i in range(5):
                sid = str(uuid.uuid4())
                gone_ids.append(sid)
                store.agy_put('execution', sid, _gone_record(root, sid, pipe=True))

            sid_unknown = str(uuid.uuid4())
            rec_unknown = _gone_record(root, sid_unknown, pipe=False)
            rec_unknown.update(owner='unknown', state='ready')
            store.agy_put('execution', sid_unknown, rec_unknown)

            sid_owned = str(uuid.uuid4())
            rec_owned = _gone_record(root, sid_owned, pipe=False)
            rec_owned.update(owner='owned', state='ready', pid=99999999,
                             process_witness={'pid': 99999999, 'start_ticks': '1', 'boot_id': 'x'})
            store.agy_put('execution', sid_owned, rec_owned)

            sid_closing = str(uuid.uuid4())
            rec_closing = _gone_record(root, sid_closing, pipe=False)
            rec_closing.update(owner='gone', state='closing')
            store.agy_put('execution', sid_closing, rec_closing)

            sid_setup = str(uuid.uuid4())
            rec_setup = _gone_record(root, sid_setup, pipe=False)
            rec_setup.update(owner='gone', state='setup failed', start_failure={'reason': 'boom', 'closed': False})
            store.agy_put('execution', sid_setup, rec_setup)

            sid_forgotten = str(uuid.uuid4())
            rec_forgotten = _gone_record(root, sid_forgotten, pipe=False)
            rec_forgotten.update(owner='gone', state='exited',
                                 forgotten={'at': 1.0, 'decider': {'kind': 'history', 'ref': None, 'attested': False}})
            store.agy_put('execution', sid_forgotten, rec_forgotten)
            gone_ids.append(sid_forgotten)

        plan = [row[3] for row in store.db.execute(
            "EXPLAIN QUERY PLAN SELECT host_uuid FROM agy_sessions "
            "INDEXED BY agy_sessions_by_startup WHERE forgotten=0 "
            "AND (COALESCE(owner,'')!='gone' OR state IN ('closing','setup_failed')) ORDER BY host_uuid"
        ).fetchall()]
        assert any('agy_sessions_by_startup' in line for line in plan), plan

        gone_before = {
            sid: (store.agy_get('execution', sid),
                  store.db.execute('SELECT version FROM agy_versions WHERE host_uuid=?', (sid,)).fetchone()[0])
            for sid in gone_ids
        }
    finally:
        store.db.close()

    host = Host(root, root / 'h.sock')
    try:
        rt = host.antigravity
        # Already-gone records stay untouched and are not placed in sessions or warm lists at start
        assert rt.warm['ended'] == []
        assert rt.warm['pipe'] == []
        for sid in gone_ids:
            assert sid not in rt.sessions
            body_after = host.store.agy_get('execution', sid)
            ver_after = host.store.db.execute(
                'SELECT version FROM agy_versions WHERE host_uuid=?', (sid,)).fetchone()[0]
            assert (body_after, ver_after) == gone_before[sid]

        # Owned, unknown, closing, and setup-failed records WERE reconstructed
        assert 'agy-' + sid_unknown in rt.warm['uncertain']
        assert 'agy-' + sid_owned in rt.warm['uncertain']
        assert sid_closing in rt.sessions
        assert host.store.agy_get('execution', sid_closing).get('close_pending') == 'reconstruct'
        assert sid_setup in rt.sessions
        assert host.store.agy_get('execution', sid_setup).get('close_pending') == 'setup_failed'
    finally:
        host.store.db.close()
        os.close(host.host_lock)


def test_backfill_tick_fills_warm_ended_and_pipe_in_bounded_slices(tmp_path):
    """backfill_tick populates warm['ended'] and warm['pipe'] from stored gone executions in
    bounded <= 20 ms slices without duplicates or overlap with reconstructed entries."""
    root = tmp_path / 'warm'
    _seed_ended_store(root, 600)  # 60 pipe (i % 10 == 0), 540 channels
    store = Store(root)
    sid_unknown = str(uuid.uuid4())
    rec_unknown = _gone_record(root, sid_unknown, pipe=False)
    rec_unknown.update(owner='unknown', state='ready')
    store.agy_put('execution', sid_unknown, rec_unknown)
    store.db.close()

    host = Host(root, root / 'h.sock')
    try:
        rt = host.antigravity
        assert rt.warm['ended'] == [] and rt.warm['pipe'] == []
        assert rt.warm['uncertain'] == ['agy-' + sid_unknown]
        assert rt._warm_done is False

        # Force multi-slice pagination with a tight 0.5 ms slice budget to verify cursor continuity
        slices = 0
        max_slice_ms = 0.0
        while not rt._warm_done:
            t0 = time.monotonic()
            rt._warm_backfill_slice(budget_s=0.0005)
            max_slice_ms = max(max_slice_ms, (time.monotonic() - t0) * 1000.0)
            slices += 1
            assert slices < 100
        assert slices >= 2, 'tight slice budget should paginate across multiple slices'
        assert max_slice_ms < 20.0
        assert len(rt.warm['ended']) == 540
        assert len(rt.warm['pipe']) == 60
        assert len(set(rt.warm['ended'])) == 540
        assert len(set(rt.warm['pipe'])) == 60
        assert 'agy-' + sid_unknown not in rt.warm['ended']
        assert 'agy-' + sid_unknown not in rt.warm['pipe']

        # Also verify backfill_tick() drives it cleanly from a fresh Host and is idempotent once done
        rt._warm_cursor, rt._warm_done = '', False
        rt._warm_seen = {'agy-' + sid_unknown}
        rt.warm['ended'].clear()
        rt.warm['pipe'].clear()
        for _ in range(50):
            t0 = time.monotonic()
            rt.backfill_tick()
            assert (time.monotonic() - t0) * 1000.0 < 30.0
            if rt._warm_done:
                break
        assert rt._warm_done is True
        assert len(rt.warm['ended']) == 540 and len(rt.warm['pipe']) == 60
        rt.backfill_tick()
        assert len(rt.warm['ended']) == 540 and len(rt.warm['pipe']) == 60
    finally:
        host.store.db.close()
        os.close(host.host_lock)


def test_adopted_live_session_full_prefix_check_runs_off_loop_and_catches_corruption(tmp_path, monkeypatch):
    """Adopted live sessions past the 64 KiB tail window verify their full prefix in a worker thread
    (Q2 [ap:3F8T9W]) and flag continuity_lost if an older byte outside the tail was tampered."""
    orig_verify = agy_context.verify_full_prefix
    for tamper in (False, True):
        root = tmp_path / ('tamper' if tamper else 'clean')
        root.mkdir()
        store = Store(root / 'store')
        try:
            native = str(uuid.uuid4())
            record = record_at(root, native=native)
            record.update(owner='owned', state='ready', setup_complete=True,
                          cwd=str(root / 'cwd'), system_prompt='fixture')
            Path(record['cwd']).mkdir(parents=True, exist_ok=True)
            store.agy_put('execution', record['host_uuid'], record)
            # Build > 64 KiB transcript so H3.2 drops prefix_sha256 to None
            rows = []
            for i in range(40):
                rows.append({'step_index': i * 2, 'status': 'DONE', 'type': 'USER_INPUT',
                             'source': 'USER_EXPLICIT', 'content': f'msg-{i} ' + ('z' * 1800)})
                rows.append(model_row(i * 2 + 1))
            payload = source_at(root, record, rows)
            host_stub = type('HostStub', (), {
                'store': store, 'root': root, 'socket_path': root / 'h.sock',
                'changed': asyncio.Event(), 'syncer': None, 'launch_lock': asyncio.Lock(), 'warm': {},
            })()
            runtime = Runtime(host_stub)
            session = Native(runtime, record, None, None)
            session.adopted = True
            session.last_hook_reference = payload
            runtime.sessions[session.sid] = session
            runtime.reconcile_owned(session.view(payload))

            src = store.agy_get('source', session.sid, 1)
            assert src['offset'] > TAIL_WINDOW
            assert isinstance(src['prefix_sha256'], str) and len(src['prefix_sha256']) == 64

            if tamper:
                tpath = Path(payload['transcriptPath'])
                raw = bytearray(tpath.read_bytes())
                raw[2] = ord('Q') if raw[2] != ord('Q') else ord('W')
                tpath.write_bytes(bytes(raw))

            main_tid = threading.get_ident()
            seen_tids = []

            def spy_verify(*args, **kwargs):
                seen_tids.append(threading.get_ident())
                return orig_verify(*args, **kwargs)

            monkeypatch.setattr(agy_context, 'verify_full_prefix', spy_verify)
            asyncio.run(runtime.verify_adopted_prefixes())

            assert seen_tids and all(tid != main_tid for tid in seen_tids), 'must run off the event loop'
            after = store.agy_get('source', session.sid, 1)
            if tamper:
                assert after['continuity_lost'] is True
                assert after['ok'] is False
            else:
                assert not after.get('continuity_lost')
                assert isinstance(after['prefix_sha256'], str) and len(after['prefix_sha256']) == 64
        finally:
            store.db.close()
