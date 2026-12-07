"""Part 1 R8 ([ap:NQ6Z23] §6 R8): a fenced answer waits in the Reader front, not in its query worker.

Exercises the production Reader (its front and a real query process, ``queries=1``, not a double) under group sync
with the Syncer's round held back by a test hook:
- A fenced ``receipt`` read stays held in the front while the SAME query process answers an unrelated ``card`` read;
  ``health.reader.fenced`` reads 1 while held and 0 after release; a disconnected caller's fenced answer is dropped.
- With ``FENCED_MAX=2`` and the round held, a 3rd fenced read answers ``busy`` (never its result), and the counter
  returns to 0 after the round and after disconnect (fails if fenced answers are counted only as queued jobs).
- Post-fence ``CorePage`` writer age (``27148800``): stalling ``CorePage`` past 10,000 ms AFTER the worker answered
  and BEFORE the round completes produces post-fence ``writer: {tick_age_ms > 10000, stalled: True}`` on fenced
  ``changes`` (changed held wake AND empty/unchanged deadline) and fenced ``session``/``card`` answers on release,
  while an unfenced ``card`` answered on the same query worker during the held round carries live ``CorePage`` age.
- Real SIGKILL during a held round through the production Reader loses no accepted receipt, and removing the front's
  check breaks the fence (negative control).
"""
import asyncio
import copy
import json
import os
from pathlib import Path
import signal
import socket
import sqlite3
import subprocess
import sys
import threading
import time
from types import SimpleNamespace
import uuid

import pytest

from claude_headless import agy_reads, reader, syncer
from claude_headless.antigravity import Runtime
from claude_headless.host import Host
from claude_headless.store import Store
from test_agy_feed import execution
from test_agy_runtime import publish_cards
from test_card_writer import BASE, CC
from test_claude_catalog_v1 import auth, builder
from test_claude_reader_kit import (alive, call, descendants, exchange, framed, health, read_reply, reader_pids,
                                    serving, until)


def _clean_env(**extra):
    clean = {k: v for k, v in os.environ.items() if not k.startswith(('CLAUDE', 'CC_CONTEXT_', 'AGY_CONTEXT_'))}
    return {**clean, 'CLAUDE_HOST_SYNC': 'group', **extra}


def _claude_record(last_input_uuid=None):
    rec = {**copy.deepcopy(BASE), 'native_uuid': CC[3:], 'execution_id': CC, 'owner': 'gone', 'state': 'exited'}
    if last_input_uuid is not None:
        rec['last_input_uuid'] = last_input_uuid
    return rec


class ScratchReaderHost:
    """Real scratch host process with production Reader (``fork_parent(mode='on', queries=1)``) and group sync."""

    def __init__(self, base, *, fenced_max=None, fence_empty_changes=False, disable_front_fence=False):
        self.base = Path(base)
        self.root = self.base / 'host'
        self.sock = self.base / 'host.sock'
        self.fenced_max = fenced_max
        self.fence_empty_changes = fence_empty_changes
        self.disable_front_fence = disable_front_fence
        self.process = None
        self.starts = 0
        self.cmd_seq = 0
        self.facts = None

    def start(self, **env):
        log_path = self.base / f'host-{self.starts}.log'
        self.starts += 1
        argv = [sys.executable, '-B', __file__, '--host', str(self.base)]
        if self.fenced_max is not None:
            argv += ['--fenced-max', str(self.fenced_max)]
        if self.fence_empty_changes:
            argv.append('--fence-empty-changes')
        if self.disable_front_fence:
            argv.append('--disable-front-fence')
        with log_path.open('wb') as log:
            self.process = subprocess.Popen(argv, stdout=log, stderr=log, env=_clean_env(**env),
                                            start_new_session=True)

        def ready():
            assert self.process.poll() is None, log_path.read_text()[-4000:]
            h = health(self.sock)
            if h.get('host_pid') != self.process.pid:
                return None
            if not serving(h.get('reader')):
                return None
            if not (self.base / 'facts.json').exists():
                return None
            return h

        h = until(ready, timeout=45, every=0.05)
        self.facts = json.loads((self.base / 'facts.json').read_text())
        return h

    def hook(self, op, **params):
        self.cmd_seq += 1
        ack = self.base / f'ack-{self.cmd_seq}.json'
        cmd = self.base / 'hook_cmd.json'
        cmd.write_text(json.dumps({'seq': self.cmd_seq, 'op': op, 'ack': str(ack), **params}))
        os.kill(self.process.pid, signal.SIGUSR1)
        until(ack.exists, timeout=20, every=0.01)
        data = json.loads(ack.read_text())
        assert data.get('ok'), data
        return data

    def kill_hard(self):
        if self.process is None:
            return
        pid = self.process.pid
        family = [pid, *descendants(pid)]
        try:
            os.kill(pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        self.process.wait(timeout=20)
        # Wait briefly for fork parent to end Reader children on core EOF; kill stragglers if any.
        deadline = time.monotonic() + 10
        while any(alive(p) for p in family) and time.monotonic() < deadline:
            time.sleep(0.05)
        for p in family:
            if alive(p):
                try:
                    os.kill(p, signal.SIGKILL)
                except OSError:
                    pass
        self.process = None

    def stop(self):
        if self.process is None:
            return
        pid = self.process.pid
        family = [pid, *descendants(pid)]
        if self.process.poll() is None:
            try:
                os.kill(pid, signal.SIGTERM)
            except ProcessLookupError:
                pass
            try:
                self.process.wait(timeout=15)
            except subprocess.TimeoutExpired:
                for p in family:
                    try:
                        os.kill(p, signal.SIGKILL)
                    except OSError:
                        pass
                self.process.wait(timeout=10)
        deadline = time.monotonic() + 10
        while any(alive(p) for p in family) and time.monotonic() < deadline:
            time.sleep(0.05)
        for p in family:
            if alive(p):
                try:
                    os.kill(p, signal.SIGKILL)
                except OSError:
                    pass
        self.process = None


class RawCall(threading.Thread):
    """One raw socket exchange in a thread, exposing the open socket so tests can disconnect mid-fence."""

    def __init__(self, sock_path, packet, timeout=30.0):
        super().__init__(daemon=True)
        self.sock_path, self.packet, self.timeout = sock_path, packet, timeout
        self.sock = socket.socket(socket.AF_UNIX)
        self.sock.connect(str(sock_path))
        self.sock.settimeout(timeout)
        self.sock.sendall(framed(packet))
        self.reply = None
        self.error = None
        self.done = threading.Event()
        self.start()

    def run(self):
        try:
            self.reply = json.loads(read_reply(self.sock))
        except Exception as error:
            self.error = error
        finally:
            try:
                self.sock.close()
            except OSError:
                pass
            self.done.set()

    def disconnect(self):
        try:
            self.sock.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass
        try:
            self.sock.close()
        except OSError:
            pass


def _q0_row(sock):
    for row in health(sock)['reader']['processes']:
        if row['role'] == 'query' and row['slot'] == 0:
            return row
    raise AssertionError('query-0 worker missing from health.reader.processes')


# -------------------------------------------------------------------------------------- unit checks for fence_covered

def test_fence_covered_is_nonblocking_and_handles_edges(tmp_path):
    root = tmp_path / 'state'
    store = Store(root)
    run_text = json.dumps({'boot_id': 'b1', 'pid': 123, 'at': 1.0})
    other_text = json.dumps({'boot_id': 'b2', 'pid': 456, 'at': 2.0})
    salt = b'\x00\x00\x00\x05\x11\x22\x33\x44'
    fence = (run_text, (10, 4096, salt))
    try:
        with store.batch():
            store.db.execute('INSERT OR REPLACE INTO meta VALUES (?,?)', (syncer.RUN_KEY, run_text))
        ro = reader._connect(root)
        try:
            # 1. Missing boundary -> False, non-blocking.
            assert syncer.fence_covered(root, fence, db=ro) is False

            # 2. Torn boundary (two halves differ) -> False.
            half = syncer._BOUNDARY.pack(syncer.BOUNDARY_MAGIC, syncer.BOUNDARY_VERSION, syncer.BOUNDARY_INLINE,
                                         0, 0, syncer._run_digest(run_text), 1)
            (root / syncer.BOUNDARY).write_bytes(half + b'\x00' * len(half))
            assert syncer.fence_covered(root, fence, db=ro) is False

            # 3. Foreign run boundary marked INLINE -> False (never trusted).
            foreign = syncer._BOUNDARY.pack(syncer.BOUNDARY_MAGIC, syncer.BOUNDARY_VERSION, syncer.BOUNDARY_INLINE,
                                            0, 0, syncer._run_digest(other_text), 1)
            (root / syncer.BOUNDARY).write_bytes(foreign * 2)
            assert syncer.fence_covered(root, fence, db=ro) is False

            # 4. Unknown where + unreadable/missing -shm -> False; once -shm is readable and covered -> True.
            unknown = (run_text, (None, None, None))
            gen, length = syncer._position(10, 4096, salt)
            valid = syncer._BOUNDARY.pack(syncer.BOUNDARY_MAGIC, syncer.BOUNDARY_VERSION, syncer.BOUNDARY_GROUP,
                                          gen, length, syncer._run_digest(run_text), 2)
            (root / syncer.BOUNDARY).write_bytes(valid * 2)
            assert syncer.fence_covered(root, unknown, db=ro, shm=None) is False
            assert syncer.fence_covered(root, unknown, db=ro, shm=(10, 4096, salt)) is True

            # 5. Group boundary behind position -> False; covering position -> True.
            behind = syncer._BOUNDARY.pack(syncer.BOUNDARY_MAGIC, syncer.BOUNDARY_VERSION, syncer.BOUNDARY_GROUP,
                                           gen, length - 1, syncer._run_digest(run_text), 2)
            (root / syncer.BOUNDARY).write_bytes(behind * 2)
            assert syncer.fence_covered(root, fence, db=ro) is False
            (root / syncer.BOUNDARY).write_bytes(valid * 2)
            assert syncer.fence_covered(root, fence, db=ro) is True

            # 6. Busy DB on meta.sync_run check -> returns False immediately (zero busy timeout), never waits.
            (root / syncer.BOUNDARY).write_bytes(behind * 2)
            locker = sqlite3.connect(root / 'host.sqlite3', isolation_level=None)
            try:
                locker.execute('BEGIN EXCLUSIVE')
                began = time.monotonic()
                assert syncer.fence_covered(root, fence, db=ro, check_run=True) is False
                assert time.monotonic() - began < 0.04
            finally:
                locker.execute('ROLLBACK')
                locker.close()

            # 7. Clean stop removes meta.sync_run -> releases fence when check_run=True.
            with store.batch():
                store.db.execute('DELETE FROM meta WHERE key=?', (syncer.RUN_KEY,))
            assert syncer.fence_covered(root, fence, db=ro, check_run=False) is False
            assert syncer.fence_covered(root, fence, db=ro, check_run=True) is True
        finally:
            ro.close()
    finally:
        store.db.close()


# --------------------------------------------------------------------------------- production Reader R8 Done-when proofs

def test_production_reader_frees_query_worker_while_fenced_and_drops_disconnected_caller(tmp_path):
    host = ScratchReaderHost(tmp_path)
    try:
        host.start()
        f = host.facts
        host.hook('hold')
        mid = str(uuid.uuid4())
        host.hook('commit_unsynced_neon_receipt', host_uuid=f['sid_a'], message_uuid=mid)

        # 1. Fenced receipt read waits in the front; health.reader.fenced reads 1; query-0 worker is idle.
        receipt_pkt = {'method': 'antigravity', 'params': {
            'operation': 'receipt', 'execution_id': f['eid_a'], 'message_uuid': mid}}
        first = RawCall(host.sock, receipt_pkt)
        until(lambda: health(host.sock)['reader']['fenced']['count'] == 1, timeout=10)
        fenced_info = health(host.sock)['reader']['fenced']
        assert fenced_info['count'] == 1
        assert fenced_info['oldest_age_ms'] is not None and fenced_info['oldest_age_ms'] >= 0
        assert fenced_info['oldest_age_s'] is not None and fenced_info['oldest_age_s'] >= 0
        assert not first.done.is_set()
        q0_before = _q0_row(host.sock)
        assert q0_before['busy'] is False

        # 2. Same ONE query process (queries=1) answers an unrelated unfenced card read immediately!
        card_reply = json.loads(exchange(host.sock, {'method': 'antigravity', 'params': {
            'operation': 'card', 'execution_id': f['eid_b']}}, timeout=10))
        assert card_reply['ok'] and card_reply['result']['card']['execution_id'] == f['eid_b']
        until(lambda: _q0_row(host.sock)['answered'] > q0_before['answered'], timeout=10)
        assert not first.done.is_set()
        assert health(host.sock)['reader']['fenced']['count'] == 1

        # 3. A second fenced caller that disconnects drops its fenced entry immediately and decrements fenced.
        gone_before = health(host.sock)['reader']['dropped']['gone']
        second = RawCall(host.sock, receipt_pkt)
        until(lambda: health(host.sock)['reader']['fenced']['count'] == 2, timeout=10)
        second.disconnect()
        second.join(timeout=10)
        until(lambda: health(host.sock)['reader']['fenced']['count'] == 1, timeout=10)
        until(lambda: health(host.sock)['reader']['dropped']['gone'] >= gone_before + 1, timeout=5)
        assert not first.done.is_set()

        # 4. Releasing the round sends the remaining fenced answer and returns fenced count to 0.
        host.hook('release')
        first.join(timeout=15)
        assert first.reply is not None and first.reply['ok'], first.error
        assert first.reply['result']['message_uuid'] == mid and first.reply['result']['accepted'] is True
        until(lambda: health(host.sock)['reader']['fenced']['count'] == 0, timeout=10)
        after_info = health(host.sock)['reader']['fenced']
        assert after_info['oldest_age_ms'] is None and after_info['oldest_age_s'] is None
    finally:
        host.stop()


def test_production_reader_fenced_max_refuses_busy_and_resets_after_round_and_disconnect(tmp_path):
    host = ScratchReaderHost(tmp_path, fenced_max=2)
    try:
        host.start()
        f = host.facts
        host.hook('hold')
        mid = str(uuid.uuid4())
        host.hook('commit_unsynced_neon_receipt', host_uuid=f['sid_a'], message_uuid=mid)
        receipt_pkt = {'method': 'antigravity', 'params': {
            'operation': 'receipt', 'execution_id': f['eid_a'], 'message_uuid': mid}}

        # Phase 1: fill FENCED_MAX=2, verify 3rd answers busy (never its receipt), then disconnect both -> 0.
        c1 = RawCall(host.sock, receipt_pkt)
        c2 = RawCall(host.sock, receipt_pkt)
        until(lambda: health(host.sock)['reader']['fenced']['count'] == 2, timeout=10)
        # Negative-control invariant: both left the worker queue (queued == 0), so QUEUE_MAX would never bound them.
        assert health(host.sock)['reader']['queued'] == 0
        busy_before = health(host.sock)['reader']['busy']
        third = json.loads(exchange(host.sock, receipt_pkt, timeout=10))
        assert third == {'ok': False, 'error': 'ReaderUnavailable', 'message': 'busy'}, third
        assert 'result' not in third
        assert health(host.sock)['reader']['fenced']['count'] == 2
        until(lambda: health(host.sock)['reader']['busy'] >= busy_before + 1, timeout=5)
        assert not c1.done.is_set() and not c2.done.is_set()
        c1.disconnect()
        until(lambda: health(host.sock)['reader']['fenced']['count'] == 1, timeout=10)
        c2.disconnect()
        until(lambda: health(host.sock)['reader']['fenced']['count'] == 0, timeout=10)
        c1.join(timeout=10)
        c2.join(timeout=10)

        # Phase 2: fill FENCED_MAX=2 again while round is still held, 3rd answers busy, release round -> both answer & 0.
        c3 = RawCall(host.sock, receipt_pkt)
        c4 = RawCall(host.sock, receipt_pkt)
        until(lambda: health(host.sock)['reader']['fenced']['count'] == 2, timeout=10)
        third2 = json.loads(exchange(host.sock, receipt_pkt, timeout=10))
        assert third2 == {'ok': False, 'error': 'ReaderUnavailable', 'message': 'busy'}, third2
        host.hook('release')
        c3.join(timeout=15)
        c4.join(timeout=15)
        assert c3.reply['ok'] and c3.reply['result']['message_uuid'] == mid
        assert c4.reply['ok'] and c4.reply['result']['message_uuid'] == mid
        until(lambda: health(host.sock)['reader']['fenced']['count'] == 0, timeout=10)
    finally:
        host.stop()


def test_production_reader_stamps_post_fence_core_page_writer_age(tmp_path):
    host = ScratchReaderHost(tmp_path, fence_empty_changes=True)
    try:
        host.start()
        f = host.facts
        neon_v0 = call(host.sock, 'antigravity', operation='changes', since=0)['version']
        claude_v0 = call(host.sock, 'changes', since=0)['version']

        # Park a held Neon changes caller BEFORE the unsynced commit so its wake re-query moves held -> fenced once!
        held_neon_changes = RawCall(host.sock, {'method': 'antigravity', 'params': {
            'operation': 'changes', 'since': neon_v0, 'hold_ms': 10_000}})
        until(lambda: health(host.sock)['reader']['held'] == 1, timeout=10)

        # Hold Syncer round while CorePage is live & healthy, then commit unsynced pending Neon card + Claude receipt.
        host.hook('hold')
        mid_neon = str(uuid.uuid4())
        mid_claude = str(uuid.uuid4())
        host.hook('commit_unsynced_neon_pending_card', host_uuid=f['sid_a'], message_uuid=mid_neon)
        host.hook('commit_unsynced_claude_receipt', sid=CC[3:], message_uuid=mid_claude)

        # Held Neon changes wakes, re-queries, and moves from held (0) to fenced (1), counted once.
        until(lambda: health(host.sock)['reader']['held'] == 0
              and health(host.sock)['reader']['fenced']['count'] == 1, timeout=10)

        # Now add fenced Neon card, fenced Claude session, and fenced empty/unchanged deadline changes (Neon + Claude).
        fenced_card = RawCall(host.sock, {'method': 'antigravity', 'params': {
            'operation': 'card', 'execution_id': f['eid_a']}})
        fenced_session = RawCall(host.sock, {'method': 'session', 'params': {
            'id': CC, 'include': ['last_receipt']}})
        fenced_neon_empty = RawCall(host.sock, {'method': 'antigravity', 'params': {
            'operation': 'changes', 'since': 10**9, 'hold_ms': 150}})
        fenced_claude_unchanged = RawCall(host.sock, {'method': 'changes', 'params': {
            'since': claude_v0 + 1000, 'wait': 0.15}})

        # All 5 finish on the query worker while CorePage is STILL healthy and wait in the Reader front's fenced set.
        all_five = [('held_nc', held_neon_changes), ('card', fenced_card), ('session', fenced_session),
                    ('neon_empty', fenced_neon_empty), ('claude_unchanged', fenced_claude_unchanged)]
        until(lambda: health(host.sock)['reader']['fenced']['count'] == 5
              and health(host.sock)['reader']['held'] == 0
              and _q0_row(host.sock)['busy'] is False, timeout=15,
              why=lambda: {'reader': health(host.sock)['reader']['fenced'],
                           'held': health(host.sock)['reader']['held'],
                           'done': {n: (c.done.is_set(), c.reply, repr(c.error)) for n, c in all_five}})

        # Meanwhile an unfenced card read on the SAME query worker during the held round carries live healthy CorePage age!
        live_card = json.loads(exchange(host.sock, {'method': 'antigravity', 'params': {
            'operation': 'card', 'execution_id': f['eid_b']}}, timeout=10))
        assert live_card['ok']
        assert live_card['result']['card']['writer']['stalled'] is False
        assert live_card['result']['card']['writer']['tick_age_ms'] < 5000
        assert live_card['result']['card']['card1']['writer'] == live_card['result']['card']['writer']

        # Stall CorePage past 10,000 ms AFTER the query worker answered all 5 and BEFORE the Syncer round completes!
        host.hook('stall_core_page', age_ms=12_000)
        assert all(not c.done.is_set() for c in (
            held_neon_changes, fenced_card, fenced_session, fenced_neon_empty, fenced_claude_unchanged))

        # Release Syncer round -> Reader front calls decorate_writer post-fence on each released writer-age carrier.
        host.hook('release')
        for c in (held_neon_changes, fenced_card, fenced_session, fenced_neon_empty, fenced_claude_unchanged):
            c.join(timeout=15)
            assert c.reply is not None and c.reply['ok'], (c.packet, c.error, c.reply)

        # 1. Fenced held Neon changes (changed rows)
        res_nc = held_neon_changes.reply['result']
        assert res_nc['rows'] and res_nc['writer']['stalled'] is True and res_nc['writer']['tick_age_ms'] > 10_000
        assert res_nc['rows'][0]['writer']['stalled'] is True and res_nc['rows'][0]['writer']['tick_age_ms'] > 10_000
        assert res_nc['rows'][0]['card1']['writer'] == res_nc['rows'][0]['writer']

        # 2. Fenced Neon card
        res_card = fenced_card.reply['result']['card']
        assert res_card['writer']['stalled'] is True and res_card['writer']['tick_age_ms'] > 10_000
        assert res_card['card1']['writer'] == res_card['writer']

        # 3. Fenced Claude session (card1 carrier with unwritten last_receipt)
        res_sess = fenced_session.reply['result']
        assert res_sess['last_receipt']['message_uuid'] == mid_claude
        assert res_sess['row']['writer']['stalled'] is True and res_sess['row']['writer']['tick_age_ms'] > 10_000
        assert res_sess['row']['card1']['writer'] == res_sess['row']['writer']

        # 4. Fenced empty deadline Neon changes
        res_ne = fenced_neon_empty.reply['result']
        assert res_ne['rows'] == [] and res_ne['writer']['stalled'] is True and res_ne['writer']['tick_age_ms'] > 10_000

        # 5. Fenced unchanged deadline Claude changes (_unchanged)
        res_cu = fenced_claude_unchanged.reply['result']
        assert res_cu['changed'] is False and res_cu['writer']['stalled'] is True
        assert res_cu['writer']['tick_age_ms'] > 10_000

        until(lambda: health(host.sock)['reader']['fenced']['count'] == 0, timeout=10)

        # Restoring CorePage immediately yields fresh live age again on subsequent reads.
        host.hook('restore_core_page')
        fresh_card = json.loads(exchange(host.sock, {'method': 'antigravity', 'params': {
            'operation': 'card', 'execution_id': f['eid_b']}}, timeout=10))
        assert fresh_card['ok'] and fresh_card['result']['card']['writer']['stalled'] is False
    finally:
        host.stop()


def test_production_reader_sigkill_during_held_round_and_negative_control_without_front_check(tmp_path):
    # Part 1: real SIGKILL during a held round through the production Reader -> no accepted receipt lost.
    base_ok = tmp_path / 'durability'
    base_ok.mkdir()
    host = ScratchReaderHost(base_ok)
    try:
        host.start()
        f = host.facts
        frozen = host.hook('freeze_for_kill')
        mid = str(uuid.uuid4())
        host.hook('commit_unsynced_neon_receipt', host_uuid=f['sid_a'], message_uuid=mid)
        receipt_pkt = {'method': 'antigravity', 'params': {
            'operation': 'receipt', 'execution_id': f['eid_a'], 'message_uuid': mid}}
        reading = RawCall(host.sock, receipt_pkt)
        until(lambda: health(host.sock)['reader']['fenced']['count'] == 1, timeout=10)
        time.sleep(0.3)
        assert not reading.done.is_set(), 'Reader answered accepted before the covering Syncer round completed'
        r_pids = reader_pids(health(host.sock)['reader'])
        host.kill_hard()
        reading.join(timeout=15)
        assert reading.reply is None, f'Reader answered during SIGKILL: {reading.reply}'
        assert not any(alive(pid) for pid in r_pids)

        # Truncate WAL to frozen durable length and drop -shm (imitated machine crash), then restart.
        durable = frozen['durable']
        wal = host.root / 'host.sqlite3-wal'
        if wal.exists():
            os.truncate(wal, min(wal.stat().st_size, durable['host.sqlite3-wal']))
        (host.root / 'host.sqlite3-shm').unlink(missing_ok=True)
        host.start(R2_FAKE_BOOT='r8-imitated-reboot')
        db = sqlite3.connect(f"file:{host.root / 'host.sqlite3'}?mode=ro", uri=True)
        try:
            assert db.execute('PRAGMA quick_check').fetchone()[0] == 'ok'
        finally:
            db.close()
        # Because the Reader held the receipt in its front, nobody saw it accepted; after crash rollback it is absent.
        after = json.loads(exchange(host.sock, receipt_pkt, timeout=10))
        assert after['ok'] and after['result'] is None
    finally:
        host.stop()

    # Part 2: negative control — removing the front's check lets the held receipt read answer early!
    base_neg = tmp_path / 'negative'
    base_neg.mkdir()
    broken = ScratchReaderHost(base_neg, disable_front_fence=True)
    try:
        broken.start()
        f = broken.facts
        broken.hook('hold')
        mid = str(uuid.uuid4())
        broken.hook('commit_unsynced_neon_receipt', host_uuid=f['sid_a'], message_uuid=mid)
        early = json.loads(exchange(broken.sock, {'method': 'antigravity', 'params': {
            'operation': 'receipt', 'execution_id': f['eid_a'], 'message_uuid': mid}}, timeout=10))
        assert early['ok'] and early['result']['message_uuid'] == mid and early['result']['accepted'] is True
    finally:
        broken.stop()


# ------------------------------------------------------------------------------------ scratch host subprocess entrypoint

def _host_main(base, *, fenced_max=None, fence_empty_changes=False, disable_front_fence=False):
    base = Path(base)
    root, sock = base / 'host', base / 'host.sock'
    if os.environ.get('R2_FAKE_BOOT'):
        syncer._boot_id = lambda: os.environ['R2_FAKE_BOOT']
    if fenced_max is not None:
        reader.FENCED_MAX = fenced_max
    if disable_front_fence:
        syncer.fence_covered = lambda *args, **kwargs: True
    if fence_empty_changes:
        real_reader_fence = syncer.reader_fence

        def reader_fence_with_empty_changes(store, method, result, operation=None):
            found = real_reader_fence(store, method, result, operation)
            if found is not None:
                return found
            if (method == 'changes' or (method == 'antigravity' and operation == 'changes')) and isinstance(result, dict):
                if not result.get('rows'):
                    row = store.db.execute('SELECT value FROM meta WHERE key=?', (syncer.RUN_KEY,)).fetchone()
                    if row is not None:
                        where = syncer._shm_position(store.root) or (None, None, None)
                        return row[0], where
            return None

        syncer.reader_fence = reader_fence_with_empty_changes

    # Pre-seed the store once (skip on crash-restart when facts.json already exists).
    if not (base / 'facts.json').exists():
        store = Store(root)
        try:
            store.put('sessions', CC[3:], _claude_record())
            rec_a = execution(socket='[ap:R8A]', role='worker')
            rec_b = execution(socket='[ap:R8B]', role='worker')
            for rec in (rec_a, rec_b):
                rec['run_dir'] = str(root / 'native' / rec['host_uuid'])
                store.agy_put('execution', rec['host_uuid'], rec)
            publish_cards(Runtime(SimpleNamespace(store=store)))
            (base / 'facts.json').write_text(json.dumps({
                'eid_a': rec_a['execution_id'], 'sid_a': rec_a['host_uuid'],
                'eid_b': rec_b['execution_id'], 'sid_b': rec_b['host_uuid'],
                'neon_version': store.agy_version()}))
        finally:
            store.db.close()

    reader.fork_parent(mode='on', queries=1)
    host = Host(root, sock, launch_builder=builder, auth_check=auth)
    stalled = {'frozen': False}

    def handle_hook():
        cmd = json.loads((base / 'hook_cmd.json').read_text())
        op, ack_path = cmd['op'], Path(cmd['ack'])
        sync = host.syncer
        payload = {'ok': True}
        try:
            if op == 'hold':
                with sync.lock:
                    sync.hold.set()
                while sync.in_cycle:
                    time.sleep(0.001)
                payload['durable_seq'] = sync.durable_seq
            elif op == 'release':
                sync.hold.clear()
                payload['durable_seq'] = sync.durable_seq
            elif op == 'freeze_for_kill':
                with sync.lock:
                    sync.hold.set()
                sync.checkpoint_lock.acquire()
                while sync.in_cycle:
                    time.sleep(0.001)
                sync._inline = lambda site, needs=(): None
                payload['durable'] = sync._durable()
            elif op == 'commit_unsynced_neon_receipt':
                sid, mid = cmd['host_uuid'], cmd['message_uuid']
                host.store.agy_put('receipt', sid, {
                    'message_uuid': mid, 'generation': 1, 'accepted': True, 'written': False,
                    'completed': False, 'original': 'fenced receipt', 'submitted': 'fenced receipt'}, mid)
                payload['commit_seq'] = host.store.commit_seq
            elif op == 'commit_unsynced_neon_pending_card':
                sid, mid = cmd['host_uuid'], cmd['message_uuid']
                host.store.agy_put('receipt', sid, {
                    'message_uuid': mid, 'generation': 1, 'accepted': True, 'written': False,
                    'completed': False, 'original': 'fenced card', 'submitted': 'fenced card'}, mid)
                rec = host.store.agy_get('execution', sid)
                rec['pending_inputs'] = [mid]
                host.store.agy_put('execution', sid, rec)
                publish_cards(host.antigravity)
                payload['version'] = host.store.agy_version()
            elif op == 'commit_unsynced_claude_receipt':
                csid, mid = cmd['sid'], cmd['message_uuid']
                rec = host.store.get('sessions', csid)
                rec['last_input_uuid'] = mid
                with host.store.deferred():
                    host.store.put('receipts', csid, {
                        'execution_id': 'cc-' + csid, 'message_uuid': mid, 'status': 'accepted',
                        'durable': True, 'written': False, 'original': 'fenced', 'submitted': 'fenced'}, mid)
                    host.store.put('sessions', csid, rec)
                payload['commit_seq'] = host.store.commit_seq
            elif op == 'stall_core_page':
                age_ns = int(cmd['age_ms']) * 1_000_000
                real_write = host.core_page.write
                stalled['real_write'] = stalled.get('real_write', real_write)
                stalled['frozen'] = True
                stalled['real_write'](tick_mono_ns=time.monotonic_ns() - age_ns)
                host.core_page.write = lambda *a, **kw: None
            elif op == 'restore_core_page':
                if 'real_write' in stalled:
                    host.core_page.write = stalled['real_write']
                    host.core_page.write()
                stalled['frozen'] = False
            else:
                payload = {'ok': False, 'error': f'unknown op {op}'}
        except Exception as error:
            payload = {'ok': False, 'error': f'{type(error).__name__}: {error}'}
        ack_path.write_text(json.dumps(payload))

    async def serve():
        loop = asyncio.get_running_loop()
        loop.add_signal_handler(signal.SIGUSR1, handle_hook)
        await host.serve()

    asyncio.run(serve())


if __name__ == '__main__' and len(sys.argv) >= 3 and sys.argv[1] == '--host':
    args = sys.argv[3:]
    fmax = int(args[args.index('--fenced-max') + 1]) if '--fenced-max' in args else None
    _host_main(sys.argv[2], fenced_max=fmax,
               fence_empty_changes='--fence-empty-changes' in args,
               disable_front_fence='--disable-front-fence' in args)
