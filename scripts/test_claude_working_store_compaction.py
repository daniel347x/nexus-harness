"""Host line A compaction & incremental reclamation proofs: fresh & pre-incremental conversion,
guarded --compact-store boundary on owner.store.db outside a transaction, once-only forward execution,
recovery bypass, BUSY/ENOSPC/cancel handling, unchanged --warm, and group-mode Syncer checkpoint ownership.

All fixtures are isolated temporary stores/harnesses; never touches live state or live DBs.
"""
from __future__ import annotations

import asyncio
from copy import deepcopy
import errno
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import uuid

import pytest

from claude_headless import accounts, projector, restart, restart_state, syncer
from claude_headless.host import Host
from claude_headless.store import Store, private_dir
from test_claude_accounts import native
from test_claude_headless_host import auth, builder
from test_claude_headless_restart import CANONICAL, HOST_PID, NEW_PID, SERVER, Harness, rec


def _make_guarded_harness(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, name: str) -> Harness:
    base = tmp_path / name
    home = base / 'home'
    home.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv('HOME', str(home))
    native(home)
    # Guarded restart requires all sessions settled & proved dead (owner='gone', state='exited').
    h = Harness([rec(9001, owner='gone', state='exited')], state_root=str(base / 'host'))
    h.operation_id = f'compact-{name}'
    with restart_state.journal(h.state_root) as owner:
        for record in h.rows:
            owner.store.put('sessions', record['native_uuid'], record)
    return h


def _invoke_guarded(h: Harness, *, compact_store: bool = False, recover: bool = False,
                    mode: str = 'guarded', control=None):
    return restart.guarded_restart(
        h.client, mode=mode, recover=recover, compact_store=compact_store,
        operation_id=h.operation_id, state_root=h.state_root,
        witness_fn=h.witness, kill_fn=h.kill, starter=h.starter,
        clock=h.clock, sleep=h.sleep, interval=1, timeout=2, control=control)


def test_compaction_guarded_boundary_and_group_syncer_reclaim(tmp_path, monkeypatch):
    """Contract §6.8 & §9.2: fresh & pre-incremental conversion, guarded --compact-store on owner.store.db
    outside a transaction, once-only forward execution, recovery & exception-recovery bypass, BUSY/ENOSPC/cancel
    reported separately without stranding service, unchanged --warm + grammar error on --warm --compact-store,
    and group-mode Syncer checkpoint ownership during reclaim_pages(64) with held/released reader snapshots."""

    # 1. Fresh DB enables PRAGMA auto_vacuum=INCREMENTAL (2) automatically on first open.
    fresh_store = Store(tmp_path / 'fresh')
    try:
        assert fresh_store.db.execute('PRAGMA auto_vacuum').fetchone()[0] == 2
        assert fresh_store.db.execute('PRAGMA journal_mode').fetchone()[0].lower() == 'wal'
    finally:
        fresh_store.db.close()

    # 2. Pre-incremental populated DB converts via guarded --compact-store on owner.store.db outside a transaction,
    #    preserving integrity, identity, store_epoch, working_store_revision, sqlite_sequence, and bumping
    #    working_store_compaction_generation; offline rows.sqlite3 compacts too.
    h = _make_guarded_harness(tmp_path, monkeypatch, 'convert')
    host_db_path = Path(h.state_root) / 'host.sqlite3'
    rows_db_path = Path(h.state_root) / 'rows.sqlite3'

    # Re-create host.sqlite3 as a genuine pre-incremental (auto_vacuum=0) populated DB with bloated free pages.
    with restart_state.journal(h.state_root) as owner:
        st = owner.store
        sid = str(uuid.uuid4())
        with st.batch():
            for i in range(60):
                st.event(sid, 1, 'native_frame', {'type': 'stream_event', 'pad': 'X' * 4096})
        # Convert the fixture DB down to auto_vacuum=0 (simulating pre-U01 DB) then create free space.
        st.db.execute('PRAGMA wal_checkpoint(TRUNCATE)')
        st.db.execute('PRAGMA auto_vacuum=NONE')
        st.db.execute('VACUUM')
        assert st.db.execute('PRAGMA auto_vacuum').fetchone()[0] == 0
        with st.batch():
            st.db.execute("DELETE FROM events WHERE sid=? AND seq <= 55", (sid,))
            st.db.execute("INSERT OR REPLACE INTO meta VALUES ('working_store_revision', '7')")
        before_identity = st.identity
        before_epoch = st._store_epoch()
        before_head = st.event_head()
        before_rev = st.source_revision()
        before_bytes = host_db_path.stat().st_size
        assert before_head >= 60

    # Also create a populated pre-incremental rows.sqlite3 beside it to verify offline rows compaction.
    rdb = sqlite3.connect(str(rows_db_path), isolation_level=None)
    try:
        rdb.execute('PRAGMA auto_vacuum=NONE')
        rdb.execute('PRAGMA journal_mode=WAL')
        rdb.execute('CREATE TABLE rows_meta(key TEXT PRIMARY KEY, value TEXT NOT NULL)')
        rdb.execute('CREATE TABLE pad(id INTEGER PRIMARY KEY, body TEXT)')
        for i in range(40):
            rdb.execute('INSERT INTO pad(body) VALUES (?)', ('Y' * 4096,))
        rdb.execute('DELETE FROM pad WHERE id <= 38')
        rdb.execute('PRAGMA wal_checkpoint(TRUNCATE)')
    finally:
        rdb.close()
    assert rows_db_path.stat().st_size > 16384

    # Track exact compact_store calls and verify it executes on owner.store.db outside a transaction.
    compact_calls = []
    orig_compact = restart.RestartLifecycle.compact_store

    def spy_compact(self):
        assert self.owner.store.depth == 0 and not self.owner.store.db.in_transaction
        compact_calls.append(self.operation_id)
        return orig_compact(self)

    monkeypatch.setattr(restart.RestartLifecycle, 'compact_store', spy_compact)

    result = _invoke_guarded(h, compact_store=True)
    assert result['service']['state'] == 'ready' and result['requested_transition'] == 'succeeded'
    assert result['request']['compact_store'] is True
    assert compact_calls == [h.operation_id]
    comp = result['compaction']
    assert comp['state'] == 'completed' and comp['compaction_generation'] == 1
    assert comp['host']['before']['auto_vacuum'] == 0
    assert comp['host']['after']['auto_vacuum'] == 2
    assert comp['host']['after']['integrity_ok'] is True
    assert comp['host']['after']['db_bytes'] < before_bytes
    assert comp['host']['after']['identity'] == before_identity
    assert comp['host']['after']['store_epoch'] == before_epoch
    assert comp['host']['after']['working_store_revision'] == before_rev
    assert comp['host']['after']['event_head'] == before_head
    assert comp['rows']['after']['auto_vacuum'] == 2 and comp['rows']['after']['integrity_ok'] is True

    # Replaying the completed operation never re-runs compact_store.
    replayed = _invoke_guarded(h, compact_store=True)
    assert replayed['replayed_completed_operation'] is True
    assert compact_calls == [h.operation_id]

    # Verify working_store_compaction_generation persisted in meta and sqlite_sequence preserved.
    with restart_state.journal(h.state_root) as owner:
        assert owner.store.db.execute(
            "SELECT value FROM meta WHERE key='working_store_compaction_generation'").fetchone()[0] == '1'
        assert owner.store.event_head() == before_head
        assert owner.store.db.execute('PRAGMA auto_vacuum').fetchone()[0] == 2

    # 3. Recovery bypass & crash-after-started -> interrupted + normal service restoration without re-running compaction.
    h_rec = _make_guarded_harness(tmp_path, monkeypatch, 'recover-bypass')

    class _CrashMidVacuum(BaseException):
        pass

    def crash_on_vacuum(self):
        # Simulate committing started + compaction_generation before crashing mid-VACUUM.
        db = self.owner.store.db
        with self.owner.store.batch():
            db.execute("INSERT OR REPLACE INTO meta VALUES ('working_store_compaction_generation', '1')")
        self.patch(fields={'compaction': {'state': 'started', 'started_at': 1.0, 'compaction_generation': 1}})
        raise _CrashMidVacuum('simulated crash inside VACUUM')

    monkeypatch.setattr(restart.RestartLifecycle, 'compact_store', crash_on_vacuum)
    with pytest.raises(_CrashMidVacuum):
        _invoke_guarded(h_rec, compact_store=True)
    # Restore real compact_store wrapped in a fail-if-called guard: recovery MUST bypass compact_store!
    def forbidden_on_recovery(self):
        pytest.fail('continue_service(recovering=True) must never enter compact_store')

    monkeypatch.setattr(restart.RestartLifecycle, 'compact_store', forbidden_on_recovery)
    rec_res = _invoke_guarded(h_rec, recover=True)
    assert rec_res['service']['state'] == 'ready'
    assert rec_res['compaction']['state'] == 'interrupted'
    assert rec_res['compaction']['compaction_generation'] == 1

    # Also test run() exception-recovery path bypasses compact_store (both after completed compaction and after started).
    monkeypatch.setattr(restart.RestartLifecycle, 'compact_store', orig_compact)

    # (a) Exception before start_attempt AFTER forward compact_store completed -> run() calls continue_service(recovering=True)
    #     which MUST bypass compact_store and restore service cleanly.
    h_exc1 = _make_guarded_harness(tmp_path, monkeypatch, 'run-exc-after-compact')
    exc1_continue = []
    exc1_compact = []
    exc1_obs_calls = [0]
    orig_continue = restart.RestartLifecycle.continue_service
    orig_observe = restart.RestartLifecycle.observe_or_start

    def spy_continue1(self, *, recovering=False):
        exc1_continue.append(recovering)
        return orig_continue(self, recovering=recovering)

    def spy_compact1(self):
        assert not exc1_continue[-1], 'compact_store must never run during recovering=True'
        exc1_compact.append(self.operation_id)
        return orig_compact(self)

    def fail_once_observe(self, direction):
        exc1_obs_calls[0] += 1
        if exc1_obs_calls[0] == 1:
            raise RuntimeError('transient failure before start_attempt')
        return orig_observe(self, direction)

    monkeypatch.setattr(restart.RestartLifecycle, 'continue_service', spy_continue1)
    monkeypatch.setattr(restart.RestartLifecycle, 'compact_store', spy_compact1)
    monkeypatch.setattr(restart.RestartLifecycle, 'observe_or_start', fail_once_observe)
    try:
        with pytest.raises(restart.RestartError) as exc1:
            _invoke_guarded(h_exc1, compact_store=True)
        assert exc1_continue == [False, True]
        assert exc1_compact == [h_exc1.operation_id]
        assert exc1.value.report['service']['state'] == 'ready'
        assert exc1.value.report['compaction']['state'] == 'completed'
    finally:
        monkeypatch.setattr(restart.RestartLifecycle, 'continue_service', orig_continue)
        monkeypatch.setattr(restart.RestartLifecycle, 'compact_store', orig_compact)
        monkeypatch.setattr(restart.RestartLifecycle, 'observe_or_start', orig_observe)

    # (b) Exception raised inside compact_store AFTER committing started -> run() exception recovery enters
    #     continue_service(recovering=True), bypasses compact_store, marks interrupted, and restores service.
    h_exc2 = _make_guarded_harness(tmp_path, monkeypatch, 'run-exc-mid-compact')
    exc2_continue = []
    exc2_compact = []

    def spy_continue2(self, *, recovering=False):
        exc2_continue.append(recovering)
        return orig_continue(self, recovering=recovering)

    def raise_exc_mid_compact(self):
        assert not exc2_continue[-1], 'compact_store must never run during recovering=True'
        exc2_compact.append(self.operation_id)
        with self.owner.store.batch():
            self.owner.store.db.execute("INSERT OR REPLACE INTO meta VALUES ('working_store_compaction_generation', '1')")
        self.patch(fields={'compaction': {'state': 'started', 'started_at': 1.0, 'compaction_generation': 1}})
        raise restart.RestartError('simulated exception mid compact_store')

    monkeypatch.setattr(restart.RestartLifecycle, 'continue_service', spy_continue2)
    monkeypatch.setattr(restart.RestartLifecycle, 'compact_store', raise_exc_mid_compact)
    try:
        with pytest.raises(restart.RestartError) as exc2:
            _invoke_guarded(h_exc2, compact_store=True)
        assert exc2_continue == [False, True]
        assert exc2_compact == [h_exc2.operation_id]
        assert exc2.value.report['service']['state'] == 'ready'
        assert exc2.value.report['compaction']['state'] == 'interrupted'
    finally:
        monkeypatch.setattr(restart.RestartLifecycle, 'continue_service', orig_continue)
        monkeypatch.setattr(restart.RestartLifecycle, 'compact_store', orig_compact)

    # 4. BUSY, ENOSPC, and cancellation inside compact_store are reported separately without stranding service.
    for fault_kind in ('busy', 'enospc', 'cancelled'):
        hf = _make_guarded_harness(tmp_path, monkeypatch, f'fault-{fault_kind}')
        if fault_kind == 'cancelled':
            ctrl_path = Path(hf.state_root) / 'cancel.json'
            ctrl = restart.RestartControl(ctrl_path)
            ctrl.initialize()
            orig_kill = hf.kill

            def cancel_on_kill(pid, p=ctrl_path, ok=orig_kill):
                ok(pid)
                p.write_text(json.dumps({'phase': 'cancelled'}), encoding='utf-8')

            hf.kill = cancel_on_kill
            res = _invoke_guarded(hf, compact_store=True, control=ctrl)
            assert res['service']['state'] == 'ready'
            assert res['compaction']['state'] == 'cancelled'
        else:
            orig_compact_fn = restart.RestartLifecycle.compact_store
            locker = sqlite3.connect(str(Path(hf.state_root) / 'host.sqlite3'), isolation_level=None) if fault_kind == 'busy' else None

            def wrapped_compact(self, _orig=orig_compact_fn, _fk=fault_kind, _lk=locker):
                real_db = self.owner.store.db

                class _VacuumFaultProxy:
                    def __getattr__(self, name):
                        return getattr(real_db, name)

                    def execute(self, sql, *a, **kw):
                        if sql.strip().upper() == 'VACUUM':
                            if _fk == 'enospc':
                                raise OSError(errno.ENOSPC, 'No space left on device')
                            _lk.execute('BEGIN IMMEDIATE')
                            try:
                                return real_db.execute(sql, *a, **kw)
                            finally:
                                if _lk.in_transaction:
                                    _lk.rollback()
                        return real_db.execute(sql, *a, **kw)

                self.owner.store.db = _VacuumFaultProxy()
                try:
                    return _orig(self)
                finally:
                    self.owner.store.db = real_db

            monkeypatch.setattr(restart.RestartLifecycle, 'compact_store', wrapped_compact)
            try:
                res = _invoke_guarded(hf, compact_store=True)
            finally:
                monkeypatch.setattr(restart.RestartLifecycle, 'compact_store', orig_compact_fn)
                if locker is not None:
                    locker.close()
            assert res['service']['state'] == 'ready'
            assert res['compaction']['state'] == fault_kind

    # 5. Ordinary --warm stays unchanged and --warm --compact-store is invalid grammar (both API and CLI).
    h_warm = _make_guarded_harness(tmp_path, monkeypatch, 'warm-grammar')
    with pytest.raises(ValueError, match='compact-store'):
        _invoke_guarded(h_warm, mode='warm', compact_store=True)
    proc = subprocess.run(
        [sys.executable, '-m', 'claude_headless.restart', '--warm', '--compact-store'],
        cwd=str(Path(__file__).resolve().parent), capture_output=True, text=True)
    assert proc.returncode != 0 and 'compact-store' in (proc.stderr + proc.stdout).lower()

    # Ordinary --warm still succeeds with compaction not_requested.
    h_warm.warm = {'adopted': [], 'ended': [], 'pipe': [], 'uncertain': []}
    orig_handler = h_warm.client.handler

    def warm_health(method, params):
        ans = orig_handler(method, params)
        if method == 'health' and h_warm.phase != 'old':
            ans['warm'] = deepcopy(h_warm.warm)
        return ans

    h_warm.client.handler = warm_health
    warm_res = _invoke_guarded(h_warm, mode='warm', compact_store=False)
    assert warm_res['service']['state'] == 'ready'
    assert warm_res['request'].get('compact_store', False) is False
    assert warm_res.get('compaction') is None

    # 6. Real group-mode fixture with Syncer checkpoint ownership and held/released read snapshot:
    #    reclaim_pages(64) frees logical pages as a tracked commit under Syncer (no live TRUNCATE),
    #    reports logical pages, checkpoint-pending state, and main/WAL bytes separately, and truncates
    #    main file tail once the held reader releases and Syncer checkpoints.
    async def group_scenario():
        g_root = tmp_path / 'group-sync'
        prev_sync = syncer.start_override('group')
        prev_proj = projector.start_override('inline')
        try:
            host = Host(g_root / 'state', g_root / 'host.sock', builder, auth)
        finally:
            syncer.start_override(prev_sync)
            projector.start_override(prev_proj)
        assert host.syncer is not None
        await host.syncer.start()
        try:
            st = host.store
            assert st.db.execute('PRAGMA auto_vacuum').fetchone()[0] == 2
            assert st.db.execute('PRAGMA wal_autocheckpoint').fetchone()[0] == 0
            sid = str(uuid.uuid4())
            with st.batch():
                for i in range(120):
                    st.event(sid, 1, 'native_frame', {'type': 'stream_event', 'pad': 'Z' * 4096})
            await host.syncer.durable()
            # Force initial checkpoint so main file grows to accommodate the 120 bloated rows.
            db_file = st.root / 'host.sqlite3'
            ck = sqlite3.connect(str(db_file), isolation_level=None)
            try:
                ck.execute('PRAGMA wal_checkpoint(TRUNCATE)')
            finally:
                ck.close()
            main_grown = db_file.stat().st_size
            assert main_grown > 250_000

            # Delete most events to populate SQLite freelist.
            with st.batch():
                st.db.execute('DELETE FROM events WHERE sid=? AND seq <= 110', (sid,))
            await host.syncer.durable()
            assert st.db.execute('PRAGMA freelist_count').fetchone()[0] > 0

            # Hold a read snapshot on a separate reader connection to delay WAL checkpoint truncation.
            reader = sqlite3.connect(f'file:{db_file}?mode=ro', uri=True, isolation_level=None)
            try:
                reader.execute('BEGIN')
                reader.execute('SELECT COUNT(*) FROM events').fetchone()

                commit_before = st.commit_seq
                core_syncs_before = host.syncer.core_sync_count
                reclaimed_total = 0
                last_rep = None
                for _ in range(8):
                    rep = st.reclaim_pages(64)
                    last_rep = rep
                    reclaimed_total += rep['reclaimed_pages']
                    if rep['freelist_after'] == 0:
                        break
                assert reclaimed_total > 0
                # Reclaim ran as deferred tracked commits (ZERO inline core fsyncs, advancing commit_seq under Syncer).
                assert st.commit_seq > commit_before
                assert host.syncer.core_sync_count == core_syncs_before, (
                    f'reclaim_pages in group mode must defer to Syncer, not fsync inline: {host.syncer.core_sites}')
                assert last_rep['auto_vacuum'] == 2
                assert last_rep['page_count_after'] < last_rep['page_count_before'] or reclaimed_total > 0
                assert last_rep['checkpoint_pending'] is True
                assert isinstance(last_rep['main_bytes'], int) and isinstance(last_rep['wal_bytes'], int)
                assert last_rep['wal_bytes'] > 0
                await host.syncer.durable()
                # Main file has not shrunk while reader holds the older WAL snapshot.
                assert db_file.stat().st_size == main_grown
            finally:
                reader.rollback()
                reader.close()

            # Release read snapshot -> real Syncer _checkpoints thread runs PASSIVE checkpoint and shrinks main file tail!
            cp_before = host.syncer.checkpoints
            monkeypatch.setattr(syncer, 'CHECKPOINT_SECONDS', 0.05)
            host.syncer.last_checkpoint = 0.0
            for _ in range(100):
                if host.syncer.checkpoints > cp_before and db_file.stat().st_size < main_grown:
                    break
                await asyncio.sleep(0.05)
            assert host.syncer.checkpoints > cp_before, 'real Syncer _checkpoints thread must run PASSIVE checkpoint'
            assert db_file.stat().st_size < main_grown, 'Syncer PASSIVE checkpoint must shrink main DB after reader release'

            # Also verify Syncer's real _finish_log tail-checkpoint path runs after a deferred reclaim commit.
            with st.batch(defer_sync=True):
                for i in range(40):
                    st.event(sid, 1, 'native_frame', {'type': 'stream_event', 'pad': 'W' * 4096})
            await host.syncer.durable()
            with st.batch(defer_sync=True):
                st.db.execute('DELETE FROM events WHERE sid=? AND seq > 110', (sid,))
            await host.syncer.durable()
            tail_before = host.syncer.tail_checkpoints
            monkeypatch.setattr(syncer, 'RESTART_FRAMES', 1)
            host.syncer.tail_quiet_until = 0.0
            post = st.reclaim_pages(64)
            assert host.syncer.tail_checkpoints > tail_before, 'real Syncer _finish_log tail path must run on reclaim commit'
            assert post['main_bytes'] < main_grown
            assert post['freelist_after'] == 0
        finally:
            await host.syncer.stop()
            host.store.db.close()
            os.close(host.host_lock)

    asyncio.run(group_scenario())


def test_wal_size_limit_and_post_vacuum_truncate(tmp_path, monkeypatch):
    """Desk-344: every Store opens host.sqlite3 with journal_size_limit 64 MiB (so a restarted log truncates a grown
    WAL file), and guarded --compact-store checkpoints with TRUNCATE again after VACUUM and a passing integrity_check,
    so the WAL that VACUUM filled is given back in the same host-down window instead of staying database-sized."""
    from claude_headless import store as store_module

    assert store_module.HOST_WAL_LIMIT == 67108864
    fresh = Store(tmp_path / 'fresh')
    try:
        assert fresh.db.execute('PRAGMA journal_size_limit').fetchone()[0] == 67108864
    finally:
        fresh.db.close()

    h = _make_guarded_harness(tmp_path, monkeypatch, 'wal-limit')
    with restart_state.journal(h.state_root) as owner:  # the restart owner's Store gets the same limit
        st = owner.store
        assert st.db.execute('PRAGMA journal_size_limit').fetchone()[0] == 67108864
        sid = str(uuid.uuid4())
        with st.batch():
            for i in range(60):
                st.event(sid, 1, 'native_frame', {'type': 'stream_event', 'pad': 'Z' * 4096})
        before_head = st.event_head()

    result = _invoke_guarded(h, compact_store=True)
    assert result['service']['state'] == 'ready' and result['requested_transition'] == 'succeeded'
    comp = result['compaction']
    assert comp['state'] == 'completed'
    assert comp['host']['after']['integrity_ok'] is True
    assert comp['host']['after']['event_head'] == before_head
    # Without the post-VACUUM TRUNCATE the WAL holds every page VACUUM rewrote (about the database's size).
    assert comp['host']['after']['wal_bytes'] == 0


def test_maintain_working_store_reclaim_is_idle_gated_adaptive_and_cooled_down(tmp_path):
    """[ap:13XBRB] / [ap:K6C5Y5]: incremental page reclamation never stalls the 1s supervision loop during active
    writes or forgets, adapts page count to RECLAIM_TARGET_MS (5 ms), and backs off after slow seeks."""
    from claude_headless import host as host_mod, projector, syncer

    clock = [1000.0]
    prev_sync = syncer.start_override('inline')
    prev_proj = projector.start_override('inline')
    try:
        host = host_mod.Host(tmp_path / 'state', tmp_path / 'host.sock',
                             lambda *a, **k: None, lambda *a, **k: None,
                             monotonic=lambda: clock[0])
    finally:
        syncer.start_override(prev_sync)
        projector.start_override(prev_proj)

    try:
        st = host.store
        sid = str(uuid.uuid4())
        with st.batch():
            for i in range(40):
                st.event(sid, 1, 'native_frame', {'type': 'stream_event', 'pad': 'X' * 4096})
        with st.batch():
            st.db.execute('DELETE FROM events WHERE sid=? AND seq <= 35', (sid,))
        assert st.db.execute('PRAGMA freelist_count').fetchone()[0] > 0

        calls = []
        step_ms = [240.0]
        real_reclaim = st.reclaim_pages

        def timed_reclaim(pages=64, *, defer_sync=True):
            calls.append(pages)
            clock[0] += step_ms[0] / 1000.0
            return real_reclaim(pages, defer_sync=defer_sync)

        st.reclaim_pages = timed_reclaim

        # 1. First tick seeds quiet window -> 0 reclaim.
        assert host._reclaim_working_store_step() == 0 and calls == []

        # 2. Within RECLAIM_IDLE_SECONDS -> 0 reclaim.
        clock[0] += host_mod.RECLAIM_IDLE_SECONDS - 1.0
        assert host._reclaim_working_store_step() == 0 and calls == []

        # 3. Active write resets quiet window -> 0 reclaim even after +4s.
        with st.batch():
            st.event(sid, 1, 'native_frame', {'type': 'user', 'pad': 'Y'})
        assert host._reclaim_working_store_step() == 0 and calls == []
        clock[0] += host_mod.RECLAIM_IDLE_SECONDS - 1.0
        assert host._reclaim_working_store_step() == 0 and calls == []

        # 4. Active forget pauses reclaim even past idle window.
        clock[0] += 10.0
        host.forget_current = 'cc-test'
        assert host._reclaim_working_store_step() == 0 and calls == []
        host.forget_current = None

        # 5. Once write-quiet for RECLAIM_IDLE_SECONDS -> runs with RECLAIM_INITIAL_PAGES (8);
        #    a 240 ms slow call shrinks _reclaim_pages -> 1 and sets a cooldown.
        clock[0] += host_mod.RECLAIM_IDLE_SECONDS + 0.1
        reclaimed = host._reclaim_working_store_step()
        assert reclaimed > 0
        assert calls == [host_mod.RECLAIM_INITIAL_PAGES]
        assert host._reclaim_pages == 1
        assert host._reclaim_not_before > clock[0]

        # 6. During cooldown -> 0 reclaim (no busy-looping on slow ticks).
        clock[0] += 5.0
        assert host._reclaim_working_store_step() == 0 and len(calls) == 1

        # 7. After cooldown expires, fast calls (1 ms) resume at 1 page and adapt upward toward 64 without resetting idle.
        step_ms[0] = 1.0
        clock[0] = host._reclaim_not_before + 0.1
        assert host._reclaim_working_store_step() > 0
        assert calls[-1] == 1 and host._reclaim_pages == 2
        clock[0] += 1.0
        assert host._reclaim_working_store_step() > 0
        assert calls[-1] == 2 and host._reclaim_pages == 4
    finally:
        host.store.db.close()
        os.close(host.host_lock)

