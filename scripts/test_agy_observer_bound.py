"""P1 [ap:NQ6Z23] rev 12, §5.6 and §6 R2: the owner-side observer's bounds and protections.

Every job here runs in the real worker process (``agy_observer_worker``) over a real ``Store``; the host side is a
``Runtime`` with real ``Native`` session objects and no native frontend. A *twin* is the same fixture with
``reconcile_owned`` run synchronously on the same snapshot, then restored, so the observer's result is compared with
the synchronous sequence's on identical bytes.

The last section is the three scratch-host variants of §6 R2: a real host process, its Neon session warm-adopted
over channels, every writer through the real dispatch path, and a real SIGKILL. They start real host processes, so
they are slow and opt-in (``OC_AGY_OBSERVER_SCRATCH_TEST=1``).
"""
import asyncio
import builtins
import copy
import hashlib
import inspect
import json
import os
from pathlib import Path
import re
import shutil
import signal
import sqlite3
import subprocess
import sys
import threading
import time
from types import SimpleNamespace
import uuid

import pytest

from claude_headless import agy_context, agy_shadow, antigravity, host_enums
from claude_headless.client import Client, HostError
from claude_headless.agy_context import MORE_TO_OBSERVE, Transcript, context_report
from claude_headless.agy_delivery import Delivery, canonical, sha
from claude_headless.agy_lifecycle import LifecycleTranscript
from claude_headless.antigravity import Native, ReconcileView, Runtime
from claude_headless.store import Store, private_dir
from test_neon_settled_clock import mask_clock_times

NATIVE = '00000000-0000-4000-8000-0000000000aa'
MODEL = 'gemini-4-neon-xhigh'


def row(step, kind='GENERIC', source='MODEL', content=None, **fields):
    return {'step_index': step, 'status': 'DONE', 'type': kind, 'source': source,
            'content': f'row {step}' if content is None else content, **fields}


def model(step, **fields):
    return row(step, 'PLANNER_RESPONSE', 'MODEL', 'answer', **{
        'model': MODEL, 'input_tokens': 100, 'cache_read_tokens': 20, 'output_tokens': 7,
        'created_at': '2026-12-07T05:00:00Z', **fields})


def line(value):
    return (json.dumps(value, ensure_ascii=False) + '\n').encode()


class PagedTranscript(LifecycleTranscript):
    def observe(self, payload, *, arrival=None, max_rows=agy_shadow.PAGE_ROWS, max_bytes=agy_shadow.PAGE_BYTES):
        return super().observe(payload, arrival=arrival, max_rows=max_rows, max_bytes=max_bytes)


def patch_source(*functions):
    """The ``sitecustomize`` of a patched worker process: the source of these functions (each is self-contained over
    ``json``, ``agy_context``, ``agy_shadow`` and ``host_enums``) and a call of each. The worker imports only
    those modules, never this file: importing it there would load the worker's own main module twice."""
    return 'import json\nfrom claude_headless import agy_context, agy_shadow, host_enums\n\n' + ''.join(
        f'{inspect.getsource(function)}\n{function.__name__}()\n' for function in functions)


def worker_patch(tmp_path, monkeypatch, code):
    """Patch the worker process (another interpreter) through a sitecustomize on its path."""
    folder = tmp_path / 'worker-patch'
    folder.mkdir()
    (folder / 'sitecustomize.py').write_text(code)
    monkeypatch.setenv('PYTHONPATH', str(folder) + os.pathsep + os.environ.get('PYTHONPATH', ''))


def without_record_keys():
    """A protection removed, in the calling process (a worker): the observation unit of a multi-frame job carries
    neither the execution record nor record keys."""
    original = agy_shadow.plan

    def plan(store, view, snapshot_record, **limits):
        frames = original(store, view, snapshot_record, **limits)
        if len(frames) > 1:
            first = frames[0]
            first['keys'] = []
            stored = store.stored_text('execution', view.sid)
            first['puts'] = [put for put in first['puts'] if put.kind != 'execution'] + (
                [host_enums.AgyEncodedPut('execution', view.sid, '', stored, None)] if stored else [])
        return frames
    agy_shadow.plan = plan


class DeferredFiles:
    """The group Syncer's file variants as the observer's apply uses them: created on the loop, synced by the next log
    round (here: not at all). The loop's measured step then holds the observer's own work, as under group sync."""

    @staticmethod
    def private_dir(path):
        path = Path(path)
        path.mkdir(parents=True, exist_ok=True, mode=0o700)
        return path

    @staticmethod
    def private_file(path, data):
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, 'wb') as handle:
            handle.write(data)

    async def durable(self):
        pass  # every commit here is already synced (inline)


class Fixture:
    """One Neon execution in a real Store, its native transcript and run folder on disk."""

    def __init__(self, tmp_path, *, scale=1, record_extra=None):
        self.tmp = tmp_path
        self.sid = str(uuid.uuid4())
        self.run = private_dir(tmp_path / 'runs' / self.sid)
        self.native_root = tmp_path / 'native' / NATIVE
        self.path = self.native_root / '.system_generated' / 'logs' / 'transcript_full.jsonl'
        self.path.parent.mkdir(parents=True)
        self.reference = {'conversationId': NATIVE, 'transcriptPath': str(self.path),
                          'artifactDirectoryPath': str(self.native_root), 'modelName': MODEL}
        self.record = {
            'host_uuid': self.sid, 'execution_id': 'agy-' + self.sid, 'generation': 1, 'native_session_id': NATIVE,
            'run_dir': str(self.run), 'model': 'gemini-4-neon', 'effort': 'xhigh', 'owner': 'owned',
            'durability': 'verified', 'state': 'ready', 'setup_complete': True, 'context_epoch': 0,
            'choices': {'verified': True, 'native_model_id': MODEL},
            'hook_coverage': {'state': 'observed', 'counts': {'Stop': 1}}, 'own_turn': 'idle',
            'program': '[ap:PROG]', 'socket': '[ap:SOCK]', 'reported_window': 1048576, 'context_target': .9,
            'pending_inputs': [], 'last_hook_reference': self.reference,
            'generation_history': [{'generation': g, 'started_at': 1.0 + g, 'mode': 'resume'}
                                   for g in range(10 * scale)],
            'tasks': {'coverage': 'complete', 'items': [
                {'id': f'{NATIVE}/task-m{i}', 'state': 'finished', 'source': 'manage_task', 'step_index': -1,
                 'detail': 'x' * 64} for i in range(10 * scale)]},
            'account': {'identity': 'a' * 16, 'label': 'neon:fixture', 'read_at': 1.0},
            **(record_extra or {})}
        self.store = Store(tmp_path / 'host')
        self.store.meta_put('lifecycle.neon_gate', {
            'state': 'open', 'epoch': 1, 'account': {'identity': 'a' * 16, 'label': 'neon:fixture'},
            'at': 1.0, 'decider': {'kind': 'dan', 'ref': 'fixture'}, 'reason': 'fixture',
        })
        self.store.agy_put('execution', self.sid, self.record)
        self.open()

    # The host side: a Runtime whose session is a real Native object without a frontend.
    def open(self, watches=None):
        self.host = SimpleNamespace(store=self.store, changed=asyncio.Event(), syncer=DeferredFiles(), warm={})
        self.runtime = Runtime(self.host)
        self.runtime.login_account_reader = lambda: {'identity': 'a' * 16, 'label': 'neon:fixture'}
        self.runtime.OBSERVER_QUIET_S = 0
        self.runtime.watches = watches if watches is not None else {}
        record = self.store.agy_get('execution', self.sid)
        self.session = Native(self.runtime, record, None, None)
        self.session.last_hook_reference = self.reference
        self.runtime.sessions[self.sid] = self.session
        return self

    def write(self, rows, tail=b''):
        self.path.write_bytes(b''.join(line(value) for value in rows) + tail)

    def boundary(self):
        return self.runtime.reconcile_owned(self.session.view(self.reference))

    def synchronous(self):
        """The twin: reconcile_owned run synchronously on the live store, one observation page at a time as the
        observer's jobs observe, until its facts settle."""
        session = self.session
        view = ReconcileView(sid=self.sid, record=session.record, store=self.store,
                             transcript=PagedTranscript(self.store, session.record), delivery=session.delivery,
                             hook_reference=self.reference, save=session.save)
        for _ in range(50):
            if not self.runtime.reconcile_owned(view).get('pending'):
                break
        return self

    def result(self, rid, **fields):
        body = {'result_id': rid, 'native_session_id': NATIVE, 'tool_call_id': 'call-' + rid, 'state': 'retained',
                'required': False, 'route': 'native preview', 'completion_cursor': 0, 'generation': 1,
                'context_epoch': 0, 'residency': 'not yet observed', 'reason': 'fixture', **fields}
        self.store.agy_put('result', self.sid, body, rid)
        return body

    # Snapshots, so a twin and the observer start from identical bytes.
    def save_point(self, name):
        self.store.db.execute('PRAGMA wal_checkpoint(TRUNCATE)')
        self.store.db.close()
        point = self.tmp / ('point-' + name)
        point.mkdir()
        shutil.copy2(self.tmp / 'host' / 'host.sqlite3', point / 'host.sqlite3')
        shutil.copytree(self.run, point / 'run')
        self.points = getattr(self, 'points', {})
        self.points[name] = copy.deepcopy(self.runtime.watches)  # the same host's in-memory observer facts
        self.store = Store(self.tmp / 'host')
        return self.open(copy.deepcopy(self.points[name]))

    def restore(self, name):
        self.store.db.close()
        point = self.tmp / ('point-' + name)
        for suffix in ('', '-wal', '-shm'):
            target = self.tmp / 'host' / ('host.sqlite3' + suffix)
            if target.exists():
                target.unlink()
        shutil.copy2(point / 'host.sqlite3', self.tmp / 'host' / 'host.sqlite3')
        shutil.rmtree(self.run)
        shutil.copytree(point / 'run', self.run)
        self.store = Store(self.tmp / 'host')
        return self.open(copy.deepcopy(self.points[name]))

    def contents(self):
        """The execution's records, with the stamps a second computation moves masked."""
        out = {}
        for kind, key, text in self.store.db.execute(
                'SELECT kind, record_key, body FROM agy_records WHERE host_uuid=?', (self.sid,)):
            body = json.loads(text)
            if kind == 'native':
                body.pop('arrival_at', None)
            if kind == 'source':
                body.pop('observed_at', None)
            if kind == 'execution':
                mask_clock_times(body)  # P2 H2.2: preserve state and frontier equivalence, not sample instants.
            out[(kind, key)] = body
        return out

    def capture(self):
        return (self.run / 'transcript-1.bin').read_bytes()

    def close(self):
        self.store.db.close()


async def settle(fixture, *, jobs=60, timeout=90, pace=0.002):
    """Tick the observer until nothing is due (or ``jobs`` jobs ran). Answers the outcomes in order."""
    runtime, observer = fixture.runtime, fixture.runtime.observer
    if observer.link is None:
        await runtime._observer_spawn()
    outcomes, deadline = [], time.monotonic() + timeout
    while len(outcomes) < jobs and time.monotonic() < deadline:
        wait = observer.next_step_at - time.monotonic()
        if wait > 0:
            await asyncio.sleep(wait)
        before = dict(observer.outcomes)
        await runtime.observer_tick()
        if observer.job is None:
            due = [watch.retry_at for watch in runtime.watches.values() if watch.retry_at is not None]
            if not due:
                break
            await asyncio.sleep(max(0.0, min(due) - time.monotonic()) + 0.01)
            continue
        while observer.job is not None and time.monotonic() < deadline:
            await asyncio.sleep(pace)
        after = observer.outcomes
        outcomes += [kind for kind in after for _ in range(after[kind] - before.get(kind, 0))]
        if outcomes and outcomes[-1] == 'idle':
            break  # a candidate (a running turn) that is not due: settled
    return outcomes


async def stop(fixture):
    await fixture.runtime.stop()


def run(coroutine):
    return asyncio.run(coroutine)


# ---------------------------------------------------------------------------------------------------------------
# The seven forms of §6 R2, each at N and at 10 N. Each answers the fixture in its delayed-evidence state: its last
# boundary has run, and evidence completed after it with no boundary following.

N = 30


def base_rows(count):
    return [row(0, 'USER_INPUT', 'USER_EXPLICIT', 'fixture input')] + [row(i) for i in range(1, count + 1)] + \
        [model(count + 1)]


def form_increment(tmp_path, n, scale):
    fx = Fixture(tmp_path, scale=scale)
    rows = base_rows(n)
    tail = line(row(n + 2))
    fx.write(rows, tail[:-1])  # the last record is incomplete at the boundary
    fx.boundary()
    fx.write(rows, tail)       # and completes after it
    return fx


def form_pending(tmp_path, n, scale):
    fx = Fixture(tmp_path, scale=scale)
    for i in range(n * scale):
        fx.result(f'r{i:05d}', completion_cursor=i)
    rows = base_rows(n)
    tail = line(row(n + 2))
    fx.write(rows, tail[:-1])
    fx.boundary()              # every result reads observation_pending
    fx.write(rows, tail)       # the completed record clears pending on every result
    return fx


RUNNING = {'own_turn': 'running'}  # mid-turn: the evidence lands after the last hook, with no boundary after it


def form_checkpoint(tmp_path, n, scale):
    fx = Fixture(tmp_path, scale=scale, record_extra=RUNNING)
    count = n * scale
    rows = [row(0, 'USER_INPUT', 'USER_EXPLICIT', 'fixture input')]
    for i in range(count):
        text = f'inline output {i}'
        raw = text.encode()
        folder = private_dir(fx.run / 'results' / f'inline-{i:05d}')
        (folder / 'original.bin').write_bytes(raw)
        rows.append(row(len(rows), content=text))
        fx.result(f'inline-{i:05d}', route='inline', required=True, state='delivered',
                  native_step_index=len(rows) - 1, artifact_path=str(folder / 'original.bin'),
                  source_bytes=len(raw), source_sha256=sha(raw), residency='full original observed',
                  completion_cursor=i)
    rows.append(model(len(rows)))
    fx.write(rows)
    fx.boundary()              # N delivered results
    fx.write(rows + [row(len(rows), 'CHECKPOINT', 'SYSTEM', 'checkpoint'), model(len(rows) + 1)])
    return fx


def form_large_record(tmp_path, n, scale):
    fx = Fixture(tmp_path, scale=scale, record_extra=RUNNING)
    rows = base_rows(n)
    fx.write(rows)
    fx.boundary()
    # One changed key of 512 KiB: a model row whose model differs from the applied readback.
    fx.write(rows + [model(n + 2, model='m' * (512 * 1024))])
    return fx


def form_effect(tmp_path, n, scale):
    fx = Fixture(tmp_path, scale=scale, record_extra=RUNNING)
    output = 'retained inline workflowy output'
    rows = base_rows(n) + [row(n + 2, content=output)]
    fx.store.agy_put('call', fx.sid, {
        'tool_call_id': 'c1', 'tool_name': 'mcp_workflowy_node', 'tool_args': {'verb': 'read', 'params': {}},
        'native_status': 'completed', 'native_update': {'rawOutput': output}}, 'c1')
    fx.write(rows)
    fx.boundary()
    fx.runtime.missing_hooks(fx.session, 0)  # the turn's end recorded the missing hook (no invocation after yet)
    fx.write(rows + [model(n + 3)])          # the consuming invocation lands after the last boundary
    return fx


def form_big_row(tmp_path, n, scale):
    fx = Fixture(tmp_path, scale=scale)
    rows = base_rows(n)
    # Schema v2 renders GENERIC/MODEL as an empty-text tool carrier. Use a prose row so the
    # independent whole-row reader assertion below still measures the full 2 MiB body.
    tail = line(row(n + 2, kind='PLANNER_RESPONSE', content='b' * (2 * 1024 * 1024)))
    fx.write(rows, tail[:-1])
    fx.boundary()
    fx.write(rows, tail)
    return fx


def form_checkpoint_pages(tmp_path, n, scale):
    fx = Fixture(tmp_path, scale=scale, record_extra=RUNNING)
    rows = base_rows(n)
    fx.write(rows)
    fx.boundary()
    step = n + 2
    later = [row(step, 'CHECKPOINT', 'SYSTEM', 'checkpoint'), model(step + 1, model='another-model')]
    later += [row(step + 2 + i) for i in range(250)] + [model(step + 252)]
    fx.write(rows + later)
    return fx


FORMS = {'increment': form_increment, 'pending': form_pending, 'checkpoint': form_checkpoint,
         'large_record': form_large_record, 'effect': form_effect, 'big_row': form_big_row,
         'checkpoint_pages': form_checkpoint_pages}


class GroupSyncs:
    """The store's own syncs (the frame commit, the capture append) deferred, as R5's group round defers every Neon
    write: the measured loop step is then the observer's own work. Inline, those two syncs dominate the step
    (several milliseconds each on this disk, more when it is busy)."""

    def __init__(self, fixture):
        self.fixture, self.saved = fixture, None

    def __enter__(self):
        self.saved = os.fsync
        os.fsync = lambda fd: None
        self.fixture.store.db.execute('PRAGMA synchronous=OFF')
        return self

    def __exit__(self, *exc):
        os.fsync = self.saved
        self.fixture.store.db.execute('PRAGMA synchronous=FULL')
        return False


def twin_and_observe(tmp_path, form, scale, *, spies=None, group=False):
    """Build the form; run the synchronous sequence on a twin of its snapshot (until settled); restore; run the
    observer to settled. Answers (twin contents, observer contents, fixture, outcomes)."""
    fx = FORMS[form](tmp_path, N, scale).save_point('delayed')
    fx.synchronous()
    twin, twin_capture = fx.contents(), fx.capture()
    fx.restore('delayed')

    async def observe():
        try:
            if spies is not None:
                with spies:
                    return await settle(fx)
            if group:
                with GroupSyncs(fx):
                    return await settle(fx)
            return await settle(fx)
        finally:
            await stop(fx)
    outcomes = run(observe())
    assert fx.capture() == twin_capture
    return twin, fx.contents(), fx, outcomes


@pytest.mark.parametrize('scale', [1, 10])
@pytest.mark.parametrize('form', sorted(FORMS))
def test_no_loop_step_grows_with_history(tmp_path, form, scale, record_property):
    twin, observed, fx, outcomes = twin_and_observe(tmp_path, form, scale, group=True)
    try:
        health = fx.runtime.observer_health()
        assert observed == twin
        assert 'applied' in outcomes and 'void' not in outcomes and 'error' not in outcomes, outcomes
        # The structural bound: every frame at 200 puts and 1 MiB, or one indivisible unit by itself.
        assert health['frame_puts_max'] <= 200 or health['oversize_units'] > 0
        assert health['frame_bytes_max'] <= 1024 * 1024 or health['oversize_units'] > 0
        for unit in health['oversize']:
            assert form in ('big_row', 'large_record') or unit['puts'] > 200
        if form == 'big_row':
            assert health['oversize_units'] >= 1  # the 2 MiB row travels as a frame by itself
            from claude_headless import agy_reads
            rows, offset = [], 0
            while offset is not None:  # part 1 R4's byte rule: the 2 MiB row is a page by itself, read by next_offset
                events = agy_reads.answer(fx.runtime.store.db, 'events', execution_id=fx.record['execution_id'],
                                          offset=offset, limit=200)
                rows, offset = rows + events['rows'], events['next_offset']
            assert any(r['textBytes'] == 2 * 1024 * 1024 for r in rows)  # and reads whole
        if form == 'checkpoint_pages':
            assert outcomes.count('applied') >= 2  # a later page, completed by a later job
        record_property('sizes', json.dumps({k: health[k] for k in (
            'frame_puts_max', 'frame_bytes_max', 'record_keys_bytes_max', 'oversize_units', 'loop_ms_max')}))
        print(f'SIZES {form} x{scale}: ' + json.dumps({k: health[k] for k in (
            'applied', 'frame_puts_max', 'frame_bytes_max', 'record_keys_bytes_max', 'oversize_units',
            'loop_ms_max')}))
        if scale == 10 and form != 'big_row':
            assert health['loop_ms_max'] < 20, health  # a measurement at this scale, not the bound
    finally:
        fx.close()


def test_no_loop_step_grows_with_history_fails_without_the_frame_bound(tmp_path, monkeypatch):
    """With the frame bound removed, a pending transition over 10 N results is one frame over 200 puts."""
    worker_patch(tmp_path, monkeypatch, 'from claude_headless import agy_shadow\n'
                 '_plan = agy_shadow.plan\n'
                 'agy_shadow.plan = lambda s, v, r, **k: _plan(s, v, r, frame_puts=10 ** 9, frame_bytes=10 ** 12)\n')
    twin, observed, fx, outcomes = twin_and_observe(tmp_path, 'pending', 10)
    try:
        health = fx.runtime.observer_health()
        assert not (health['frame_puts_max'] <= 200 or health['oversize_units'] > 0)
    finally:
        fx.close()


# ---------------------------------------------------------------------------------------------------------------
# N8: no step of the sequence on the loop thread.

class LoopSpies:
    """Spies recording any call made in this (the host's) process while the observer ticks and applies frames."""
    TARGETS = [(Runtime, 'reconcile_owned'), (Transcript, 'observe'), (Transcript, 'rows'),
               (Delivery, 'reconcile'), (Native, 'reconcile_receipts'), (Native, 'reconcile_background_tasks'),
               (Runtime, 'missing_hooks'), (Store, 'agy_records'), (Store, 'agy_get')]

    def __init__(self, fixture):
        self.fixture, self.calls, self.saved = fixture, [], []
        self.loads, self.puts_seen = [], []

    def __enter__(self):
        for owner, name in self.TARGETS:
            original = getattr(owner, name)
            self.saved.append((owner, name, original))

            def spy(*args, _name=name, _original=original, **kwargs):
                self.calls.append((_name, threading.get_ident()))
                return _original(*args, **kwargs)
            setattr(owner, name, spy)
        for module in (antigravity, agy_context):
            original = module.context_report
            self.saved.append((module, 'context_report', original))

            def report(*args, _original=original, **kwargs):
                self.calls.append(('context_report', threading.get_ident()))
                return _original(*args, **kwargs)
            module.context_report = report
        roots = (str(self.fixture.native_root), str(self.fixture.run))
        for module, name in ((os, 'stat'), (builtins, 'open')):
            original = getattr(module, name)
            self.saved.append((module, name, original))

            def watched(path, *args, _name=name, _original=original, **kwargs):
                if isinstance(path, (str, Path)) and str(path).startswith(roots):
                    if _name == 'stat' or not (args and any(c in args[0] for c in 'wax')):
                        self.calls.append((_name + ' ' + str(path), threading.get_ident()))
                return _original(path, *args, **kwargs)
            setattr(module, name, watched)
        original_read = Path.read_bytes
        self.saved.append((Path, 'read_bytes', original_read))

        def read_bytes(path):
            if str(path).startswith(roots):
                self.calls.append(('read_bytes ' + str(path), threading.get_ident()))
            return original_read(path)
        Path.read_bytes = read_bytes
        from claude_headless import agy_observer_worker
        original_decode = agy_observer_worker.decode_frame
        self.saved.append((antigravity, 'decode_frame', antigravity.decode_frame))

        def decode(header, payload):
            frame = original_decode(header, payload)
            self.puts_seen.extend(put.text for put in frame['puts'])
            return frame
        antigravity.decode_frame = decode
        original_loads = json.loads
        self.saved.append((json, 'loads', original_loads))

        def loads(text, *args, **kwargs):
            self.loads.append(text if isinstance(text, str) else bytes(text).decode('utf-8', 'replace'))
            return original_loads(text, *args, **kwargs)
        json.loads = loads
        return self

    def __exit__(self, *exc):
        for owner, name, original in reversed(self.saved):
            setattr(owner, name, original)
        return False


@pytest.mark.parametrize('form', ['effect', 'checkpoint', 'pending'])
def test_no_sequence_step_runs_on_the_loop(tmp_path, form):
    fx = FORMS[form](tmp_path, N, 1)
    spies = LoopSpies(fx)

    async def observe():
        try:
            with spies:
                return await settle(fx)
        finally:
            await stop(fx)
    outcomes = run(observe())
    try:
        assert 'applied' in outcomes, outcomes
        assert spies.calls == [], spies.calls[:5]
        assert spies.puts_seen, 'the observer applied puts'
        bodies = set(spies.puts_seen)
        assert not any(text in bodies for text in spies.loads), 'the loop decoded a put body'
        if form == 'effect':
            original = next((fx.run / 'results').glob('*/original.bin'))
            assert original.read_bytes() == b'retained inline workflowy output'
    finally:
        fx.close()


def test_the_existing_original_restart_case_reads_no_file_on_the_loop(tmp_path):
    """An original already on disk (a crash after its create, before its frame): the worker compares it; the loop
    reads no file, and the result names it with no file effect."""
    fx = form_effect(tmp_path, N, 1)
    raw = b'retained inline workflowy output'
    call = fx.store.agy_get('call', fx.sid, 'c1')
    rid = call['missing_hook_result_id']
    original = private_dir(fx.run / 'results' / rid) / 'original.bin'
    original.write_bytes(raw)
    spies = LoopSpies(fx)

    async def observe():
        try:
            with spies:
                return await settle(fx)
        finally:
            await stop(fx)
    outcomes = run(observe())
    try:
        assert 'applied' in outcomes and spies.calls == []
        result = fx.store.agy_get('result', fx.sid, rid)
        assert result['artifact_path'] == str(original) and result['state'] == 'delivered'
        assert original.read_bytes() == raw
    finally:
        fx.close()


# ---------------------------------------------------------------------------------------------------------------
# Equality with the synchronous sequence, voids, and the guard.

@pytest.mark.parametrize('form', ['increment', 'pending', 'effect', 'checkpoint'])
def test_equals_the_synchronous_sequence(tmp_path, form):
    twin, observed, fx, outcomes = twin_and_observe(tmp_path, form, 1)
    try:
        assert observed == twin
    finally:
        fx.close()


def _hold_frames(fixture):
    """Make the runtime hold every frame until released, so a write can land between the job and a frame."""
    held, original = [], fixture.runtime._observer_schedule

    def schedule():
        job = fixture.runtime.observer.job
        if job is not None and job.frames:
            held.append(job)
    fixture.runtime._observer_schedule = schedule

    def release():
        fixture.runtime._observer_schedule = original
        original()
    return held, release


def test_a_boundary_during_the_job_wins(tmp_path):
    fx = form_pending(tmp_path, N, 1)

    async def scenario():
        await fx.runtime._observer_spawn()
        held, release = _hold_frames(fx)
        await fx.runtime.observer_tick()
        while not held:
            await asyncio.sleep(0.002)
        fx.boundary()  # a hook handled while the job's frames wait
        boundary_store = fx.contents()
        release()
        while fx.runtime.observer.job is not None:
            await asyncio.sleep(0.002)
        await stop(fx)
        return boundary_store
    boundary_store = run(scenario())
    try:
        assert fx.runtime.observer.outcomes.get('void') == 1 and not fx.runtime.observer.outcomes.get('applied')
        assert fx.contents() == boundary_store
    finally:
        fx.close()


def test_a_publication_never_rejects_a_job(tmp_path):
    """A card publication writes no record (plain statements on agy_versions and the card table): the apply stays
    valid. A records write drops it and keeps the session due."""
    fx = form_pending(tmp_path, N, 1)

    async def scenario(write):
        await fx.runtime._observer_spawn()
        held, release = _hold_frames(fx)
        await fx.runtime.observer_tick()
        while not held:
            await asyncio.sleep(0.002)
        write()
        release()
        while fx.runtime.observer.job is not None:
            await asyncio.sleep(0.002)
        await stop(fx)

    def publish():  # the publisher's compare-and-set: a new version, no agy_records statement
        with fx.store.batch():
            fx.store.db.execute("UPDATE agy_meta SET value=CAST(value AS INTEGER)+1 WHERE key='version'")
            fx.store.db.execute('UPDATE agy_versions SET version=? WHERE host_uuid=?',
                                (fx.store.agy_version(), fx.sid))
    run(scenario(publish))
    assert fx.runtime.observer.outcomes.get('applied') == 1
    fx.close()


def test_a_records_write_between_snapshot_and_apply_voids_it(tmp_path):
    fx = form_pending(tmp_path, N, 1)

    async def scenario():
        await fx.runtime._observer_spawn()
        held, release = _hold_frames(fx)
        await fx.runtime.observer_tick()
        while not held:
            await asyncio.sleep(0.002)
        fx.store.agy_put('receipt', fx.sid, {'generation': 1, 'message_uuid': 'm', 'completed': True}, 'm')
        release()
        while fx.runtime.observer.job is not None:
            await asyncio.sleep(0.002)
        assert fx.runtime.observer.outcomes == {'void': 1}
        assert fx.runtime._observer_dues(fx.session, fx.runtime.watches[fx.sid], time.monotonic())
        outcomes = await settle(fx)  # the next job completes
        await stop(fx)
        return outcomes
    outcomes = run(scenario())
    try:
        assert 'applied' in outcomes
        assert fx.store.agy_get('receipt', fx.sid, 'm')['completed'] is True
    finally:
        fx.close()


# ---------------------------------------------------------------------------------------------------------------
# The store seams.

def test_records_version_is_structural(tmp_path):
    fx = Fixture(tmp_path)
    try:
        path = tmp_path / 'host' / 'host.sqlite3'
        versions = [fx.store.agy_records_version(fx.sid)]
        other = sqlite3.connect(path, isolation_level=None)
        other.execute("INSERT INTO agy_records VALUES ('receipt', ?, 'raw', '{}')", (fx.sid,))
        versions.append(fx.store.agy_records_version(fx.sid))
        other.execute("UPDATE agy_records SET body='{\"x\":1}' WHERE kind='receipt' AND host_uuid=?", (fx.sid,))
        versions.append(fx.store.agy_records_version(fx.sid))
        other.execute("DELETE FROM agy_records WHERE kind='receipt' AND host_uuid=?", (fx.sid,))
        versions.append(fx.store.agy_records_version(fx.sid))
        assert versions == sorted(set(versions)) and len(versions) == 4, versions
        # A card publication writes agy_versions (and its card table) by plain statements: records_version stays.
        other.execute('UPDATE agy_versions SET version=version+1 WHERE host_uuid=?', (fx.sid,))
        assert fx.store.agy_records_version(fx.sid) == versions[-1]
        # An unchanged agy_put executes no statement, so no trigger fires (R1's N6).
        fx.store.agy_put('execution', fx.sid, fx.store.agy_get('execution', fx.sid))
        assert fx.store.agy_records_version(fx.sid) == versions[-1]
        other.close()
    finally:
        fx.close()


def test_records_version_is_structural_fails_without_its_triggers(tmp_path):
    fx = Fixture(tmp_path)
    try:
        for name in ('insert', 'update', 'delete'):
            fx.store.db.execute(f'DROP TRIGGER agy_records_version_{name}')
        before = fx.store.agy_records_version(fx.sid)
        fx.store.agy_put('receipt', fx.sid, {'x': 1}, 'k')
        assert fx.store.agy_records_version(fx.sid) == before  # the protection removed: no write is seen
    finally:
        fx.close()


def test_the_record_writers_are_pinned():
    """Every non-test statement under scripts/ that writes agy_records: one today, Store._agy_write's (agy_put and
    agy_put_encoded share it). A new one fails here until it is reviewed (it must move records_version: the
    triggers do that for any statement, but the review is the point)."""
    scripts = Path(__file__).resolve().parent
    pattern = re.compile(r'(INSERT(?:\s+OR\s+\w+)?\s+INTO|UPDATE|DELETE\s+FROM|REPLACE\s+INTO)\s+agy_records\b', re.I)
    found = []
    for path in sorted(scripts.rglob('*.py')):
        if path.name.startswith('test_') or 'fixtures' in path.parts:
            continue
        for number, text in enumerate(path.read_text(errors='replace').splitlines(), 1):
            if pattern.search(text):
                found.append(f'{path.relative_to(scripts)}:{text.strip()}')
    assert found == [
        "claude_headless/store.py:self.db.execute('INSERT OR REPLACE INTO agy_records VALUES (?,?,?,?)',",
        "claude_headless/store.py:deleted += self.db.execute('DELETE FROM agy_records WHERE kind=? AND "
        "host_uuid=? AND record_key=?',",
        "claude_headless/store.py:self.db.executemany('INSERT INTO agy_records VALUES (?,?,?,?)',"], found


def test_agy_put_encoded_writes_only_on_change_and_moves_versions(tmp_path):
    from claude_headless.host_enums import AgyEncodedPut
    fx = Fixture(tmp_path)
    try:
        record = fx.store.agy_get('execution', fx.sid)
        text = json.dumps(record, ensure_ascii=False)
        version, rv = fx.store.agy_version(), fx.store.agy_records_version(fx.sid)
        fx.store.agy_put_encoded([AgyEncodedPut('execution', fx.sid, '', text, ('[ap:PROG]', 'SOCK', None))])
        assert (fx.store.agy_version(), fx.store.agy_records_version(fx.sid)) == (version, rv)
        changed = json.dumps({**record, 'x': 1}, ensure_ascii=False)
        fx.store.agy_put_encoded([AgyEncodedPut('execution', fx.sid, '', changed, ('[ap:PROG]', 'SOCK', None))])
        assert fx.store.agy_version() == version + 1 and fx.store.agy_records_version(fx.sid) == rv + 1
        assert fx.store.agy_get('execution', fx.sid)['x'] == 1
    finally:
        fx.close()


# ---------------------------------------------------------------------------------------------------------------
# Observation pages, the capture, and progress without traffic.

def test_a_large_increment_is_paged(tmp_path):
    fx = Fixture(tmp_path, record_extra=RUNNING)
    rows = base_rows(2)
    fx.write(rows)
    fx.boundary()
    later = rows + [row(len(rows) + i) for i in range(1800)]
    fx.write(later)
    store_rows = []

    async def observe():
        try:
            return await settle(fx)
        finally:
            await stop(fx)
    outcomes = run(observe())
    try:
        assert outcomes.count('applied') == 10, outcomes  # 1,800 rows, ten pages of at most 199
        assert len(fx.session.transcript.rows()) == len(later)
        source = fx.store.agy_get('source', fx.sid, 1)
        assert source['ok'] and not source['pending'] and source['reconciled'] is True
        # A parallel batch that straddles a page end is committed whole.
        store = Store(tmp_path / 'paged')
        record = dict(fx.record, host_uuid='p' + fx.sid[1:], execution_id='agy-p' + fx.sid[1:],
                      run_dir=str(private_dir(tmp_path / 'run2')))
        transcript = Transcript(store, record)
        rows2 = [row(0, 'USER_INPUT', 'USER_EXPLICIT', 'x')] + [row(i) for i in range(1, 198)]
        batch = [row(200), row(198), row(199)]  # completion order, across the 199-row page end
        fx.write(rows2 + batch + [model(201)])
        first = transcript.observe(fx.reference, max_rows=199, max_bytes=512 * 1024)
        assert first['pending'] and first['reason'] == MORE_TO_OBSERVE and first['last_step'] == 197
        second = transcript.observe(fx.reference, max_rows=199, max_bytes=512 * 1024)
        assert second['ok'] and second['last_step'] == 201
        store.db.close()
    finally:
        fx.close()


def test_the_next_page_is_due(tmp_path):
    """1,800 complete rows already on disk and no traffic: ten applies, with no stat change between them."""
    fx = Fixture(tmp_path)
    rows = [row(0, 'USER_INPUT', 'USER_EXPLICIT', 'x')] + [row(i) for i in range(1, 1800)]
    fx.write(rows)
    fx.runtime.watches[fx.sid] = antigravity._Watch(1)
    fx.runtime.watches[fx.sid].unobserved = True
    stat = os.stat(fx.path)

    async def observe():
        try:
            return await settle(fx)
        finally:
            await stop(fx)
    outcomes = run(observe())
    try:
        assert os.stat(fx.path).st_mtime_ns == stat.st_mtime_ns
        assert outcomes.count('applied') == 10, outcomes
        assert len(fx.session.transcript.rows()) == 1800
    finally:
        fx.close()


def test_a_capture_tail_is_cut(tmp_path):
    fx = Fixture(tmp_path)
    rows = base_rows(3)
    fx.write(rows)
    fx.boundary()
    committed = fx.capture()
    (fx.run / 'transcript-1.bin').write_bytes(committed + b'{"uncommitted": tail')  # a crash's append
    fx.write(rows + [row(5)])
    source = fx.boundary()
    try:
        assert source['ok'] and not source.get('continuity_lost')
        assert fx.capture() == fx.path.read_bytes()
        # Without a new row the tail is cut too, and continuity is kept.
        (fx.run / 'transcript-1.bin').write_bytes(fx.capture() + b'tail')
        source = fx.boundary()
        assert source['ok'] and fx.capture() == fx.path.read_bytes()
    finally:
        fx.close()


def test_a_shadow_run_writes_nothing(tmp_path):
    """A shadow job writes nothing outside its buffers: the database and every file are unchanged."""
    fx = form_effect(tmp_path, N, 1)
    try:
        dump = list(fx.store.db.iterdump())
        files = {p: p.read_bytes() for p in tmp_path.rglob('*') if p.is_file() and 'host' not in p.parts}
        sent = []
        from claude_headless.agy_observer_worker import run_job
        writes = []
        original_open = os.open

        def watched_open(path, flags, *args, **kwargs):
            if flags & (os.O_WRONLY | os.O_RDWR | os.O_CREAT):
                writes.append(str(path))
            return original_open(path, flags, *args, **kwargs)
        os.open = watched_open
        try:
            run_job({'type': 'job', 'sid': fx.sid, 'generation': 1, 'attempt': 1, 'reference': fx.reference,
                     'db': str(tmp_path / 'host' / 'host.sqlite3'), 'baseline': None, 'dues': ['adoption'],
                     'quiet': True}, lambda message, payload=b'', raw=False: sent.append(message))
        finally:
            os.open = original_open
        assert sent and isinstance(sent[-1], bytes), sent  # frames were planned
        assert list(fx.store.db.iterdump()) == dump
        assert {p: p.read_bytes() for p in files} == files
        assert not [p for p in tmp_path.rglob('*') if p.is_file() and 'host' not in p.parts and p not in files]
        assert writes == [], writes
    finally:
        fx.close()


def test_an_unreadable_source_recovers_without_traffic(tmp_path):
    """EACCES for three attempts, no size or mtime change, then readable: completed by the backoff alone; the
    store is written once when the failure starts and once when it ends."""
    fx = Fixture(tmp_path)
    rows = base_rows(3)
    fx.write(rows)
    fx.boundary()
    fx.write(rows + [row(5)])
    stat = os.stat(fx.path)
    os.chmod(fx.path, 0)
    watch = fx.runtime.watches[fx.sid] = antigravity._Watch(1)
    watch.unobserved = True
    writes = []

    async def scenario():
        await fx.runtime._observer_spawn()
        try:
            start = fx.store.agy_version()
            outcomes = []
            while len(outcomes) < 3:
                outcomes += await settle(fx, jobs=1)
                writes.append(fx.store.agy_version())
            os.chmod(fx.path, 0o600)
            os.utime(fx.path, ns=(stat.st_atime_ns, stat.st_mtime_ns))
            outcomes += await settle(fx)
            return start, outcomes
        finally:
            await stop(fx)
    start, outcomes = run(scenario())
    try:
        assert outcomes[:3] == ['applied', 'nothing', 'nothing'], outcomes
        assert outcomes[-1] == 'applied'
        assert writes[0] > start and writes[1] == writes[0] and writes[2] == writes[0]
        source = fx.store.agy_get('source', fx.sid, 1)
        assert source['ok'] and source['last_step'] == 5 and source['reconciled'] is True
        assert fx.runtime.watches[fx.sid].failures == 0
    finally:
        fx.close()


def test_a_boundary_failure_arms_the_retry(tmp_path):
    fx = Fixture(tmp_path)
    try:
        fx.write(base_rows(2), b'{"partial')
        before = time.monotonic()
        source = fx.boundary()
        watch = fx.runtime.watches[fx.sid]
        assert source['pending'] and watch.failures == 1
        assert before + 1 <= watch.retry_at <= time.monotonic() + 1
        assert 'retry' not in fx.runtime._observer_dues(fx.session, watch, time.monotonic())
        assert 'retry' in fx.runtime._observer_dues(fx.session, watch, watch.retry_at)
        fx.write(base_rows(2))
        fx.boundary()
        assert watch.failures == 0 and watch.retry_at is None and watch.baseline is not None
    finally:
        fx.close()


def ended(fx, *, proved=True):
    """The generation's end as ``Native.exited`` records it (owner ``gone``), with the warm-restart facts a later
    ``Runtime.reconstruct`` reads. ``proved``: its frontend process is absent (an exited process's pid) and its owner
    lock free; otherwise the process is alive (this one), so ``owner_evidence`` proves nothing."""
    import subprocess
    from claude_headless.host import witness
    if proved:
        probe = subprocess.Popen(['true'])
        probe.wait()
        pid, proof = probe.pid, {'pid': probe.pid, 'start_ticks': '1', 'boot_id': 'x'}
    else:
        pid = os.getpid()
        proof = witness(pid)
    run_dir = Path(fx.session.record['run_dir'])
    for name in ('owner.lock', 'stdout.bin', 'stderr.bin'):
        (run_dir / name).write_bytes(b'')
    fx.session.record.update(owner='gone', pid=pid, process_witness=proof, channels=antigravity.CHANNELS_PROTOCOL,
                             acp_offsets={'stdout': 0, 'stderr': 0})
    fx.session.save()


def restart(fx):
    """A host restart: a new Runtime reconstructs the stored execution, as the host's start does. Answers its watch."""
    fx.host = SimpleNamespace(store=fx.store, changed=asyncio.Event(), syncer=DeferredFiles(), warm={})
    fx.runtime = Runtime(fx.host)
    fx.runtime.OBSERVER_QUIET_S = 0
    fx.runtime.reconstruct(fx.store.agy_get('execution', fx.sid))
    fx.session = fx.runtime.sessions[fx.sid]
    return fx.runtime.watches[fx.sid]


def observing(fx, *rounds):
    """Run ``settle`` once per round (a round is its ``jobs`` bound, or None for all), then stop the runtime."""
    async def observe():
        try:
            return [await settle(fx, **({} if jobs is None else {'jobs': jobs})) for jobs in rounds]
        finally:
            await stop(fx)
    return run(observe())


def test_a_gone_source_ends_the_obligation(tmp_path):
    fx = Fixture(tmp_path)
    rows = base_rows(2)
    fx.write(rows)
    fx.boundary()
    fx.path.unlink()  # ENOENT, and its owner proved gone: an exited process and a free lock
    ended(fx)
    watch = fx.runtime.watches[fx.sid]
    watch.unobserved = True
    first, second = observing(fx, None, None)
    try:
        assert first == ['applied'] and second == []
        unavailable = fx.store.agy_get('execution', fx.sid)['observation_unavailable']
        assert unavailable['reason'] and unavailable['generation'] == 1
        assert fx.session.record['observation_unavailable'] and watch.gone
        assert not fx.runtime._observer_candidate(fx.session, watch)
    finally:
        fx.close()


GAP = 'native complete prefix has a step gap'


def test_a_gone_owner_ends_the_obligation(tmp_path, monkeypatch):
    """§5.6 rev 13 (P1-3): once the owner is proved gone, one run that read the transcript to its end ends the
    obligation; unfinished facts then carry observation_unavailable for that generation, for good."""
    def gapped(name, *, pages=False, stored_failure=False, proved=True):
        """A session whose transcript ends in a step gap (a malformed native file) after its last boundary."""
        (tmp_path / name).mkdir()
        fx = Fixture(tmp_path / name, record_extra={'cwd': str(tmp_path / name / 'cwd'), 'system_prompt': 'fixture'})
        rows = base_rows(2)
        later = [row(4 + i) for i in range(300)] if pages else []
        gap = [model(len(rows) + len(later) + 1)]  # a model row one step past the next: a gap, not a batch
        if stored_failure:
            fx.write(rows + later + gap)
            assert fx.boundary()['prefix_ok'] is False  # the exit's run already stored prefix_ok false
        else:
            fx.write(rows, line(later[0] if pages else gap[0])[:-1])
            assert fx.boundary()['pending']  # the last boundary left a partial line: a candidate
            fx.write(rows + later + gap)
        ended(fx, proved=proved)
        return fx

    def unavailable(fx):
        return fx.store.agy_get('execution', fx.sid).get('observation_unavailable')

    # Proved gone: one job writes observation_unavailable with the run's own reason; no further job, across a
    # host restart too.
    fx = gapped('ends')
    watch = fx.runtime.watches[fx.sid]
    first, second = observing(fx, None, None)
    assert first == ['applied'] and second == [], (first, second)
    assert unavailable(fx)['reason'] == GAP and unavailable(fx)['generation'] == 1
    assert fx.session.record['observation_unavailable'] == unavailable(fx)  # assigned in memory by its frame
    assert watch.gone and watch.failures == 0 and watch.retry_at is None
    assert fx.runtime.observer_health()['candidates'] == 0 and fx.runtime.observer_health()['failing'] == 0
    watch = restart(fx)
    assert watch.gone and not fx.runtime._observer_candidate(fx.session, watch)
    assert observing(fx, None) == [[]]
    fx.close()

    # With pages left (more to observe), the pages are applied first; the run that reads to the end ends it.
    fx = gapped('pages', pages=True)

    async def paged():
        try:
            first = await settle(fx, jobs=1)
            between = unavailable(fx), fx.store.agy_get('source', fx.sid, 1)['reason']
            return first, between, await settle(fx)
        finally:
            await stop(fx)
    first, between, rest = run(paged())
    assert first == ['applied'] and between == (None, MORE_TO_OBSERVE), (first, between)
    assert rest == ['applied'] and unavailable(fx)['reason'] == GAP, rest
    assert fx.runtime.watches[fx.sid].gone
    fx.close()

    # With the owner alive (its process present), the same transcript keeps its backoff retry and never ends.
    fx = gapped('alive', proved=False)
    watch = fx.runtime.watches[fx.sid]
    (outcomes,) = observing(fx, 1)
    assert outcomes == ['applied'] and unavailable(fx) is None
    assert fx.store.agy_get('source', fx.sid, 1)['prefix_ok'] is False
    assert not watch.gone and watch.failures >= 1 and watch.retry_at is not None
    assert fx.runtime._observer_candidate(fx.session, watch)
    fx.close()

    # An earlier run already stored prefix_ok false: nothing else changes, and its closing frame is still written.
    fx = gapped('stored', stored_failure=True)
    watch = fx.runtime.watches[fx.sid]
    assert watch.failures == 1  # the boundary armed the retry
    (outcomes,) = observing(fx, None)
    assert outcomes == ['applied'] and unavailable(fx)['reason'] == GAP and watch.gone, outcomes
    fx.close()

    # A gone generation with no transcript reference (setup failed before SessionStart) ends at once; with its
    # owner alive the job keeps answering its error and retrying.
    for name, proved in (('noref', True), ('noref-alive', False)):
        (tmp_path / name).mkdir()
        fx = Fixture(tmp_path / name, record_extra={'last_hook_reference': None})
        ended(fx, proved=proved)
        fx.session.last_hook_reference = None
        watch = fx.runtime._watch(fx.session)
        watch.unobserved = True  # attached at reconstruction: observed once
        (outcomes,) = observing(fx, 1)
        if proved:
            assert outcomes == ['applied'] and watch.gone
            assert unavailable(fx)['reason'].startswith('no native transcript reference')
        else:
            assert outcomes == ['error'] and not watch.gone and unavailable(fx) is None
            assert watch.retry_at is not None and fx.runtime._observer_candidate(fx.session, watch)
        fx.close()

    # Scoped to its generation: a resume or load starts the next generation with no observation_unavailable and
    # its own obligation, across a restart too. (The resume is Runtime._attach itself; no frontend is started.)
    async def no_setup(self):
        return None
    monkeypatch.setattr(Native, 'setup', no_setup)
    fx = gapped('resume')
    observing(fx, None)
    assert unavailable(fx)['generation'] == 1
    fx.host.launch_lock, fx.host.socket_path = asyncio.Lock(), tmp_path / 'resume' / 'host.sock'

    async def resume():
        try:
            return await fx.runtime._attach(mode='resume', execution_id='agy-' + fx.sid)
        finally:
            fx.session = fx.runtime.sessions[fx.sid]
            await stop(fx)  # the old host departs: its locks close
    answer = run(resume())
    record = fx.store.agy_get('execution', fx.sid)
    assert answer['generation'] == record['generation'] == 2
    assert 'observation_unavailable' not in record and 'observation_unavailable' not in fx.session.record
    assert not fx.runtime._watch(fx.session).gone
    for name in ('stdout.bin', 'stderr.bin'):
        (Path(record['run_dir']) / name).write_bytes(b'')
    watch = restart(fx)
    assert watch.generation == 2 and not watch.gone and fx.runtime._observer_candidate(fx.session, watch)
    (outcomes,) = observing(fx, None)
    assert outcomes and outcomes[-1] == 'applied', outcomes  # its own obligation: a job for generation 2
    assert unavailable(fx)['generation'] == 2 and watch.gone  # and, its owner gone too, its own end
    fx.close()

    # Reconstruction compares the generation: an earlier generation's end, or rev 12's (no generation), is not this
    # one's.
    for index, stale in enumerate(({'reason': 'rev 12', 'at': 1.0}, {'reason': 'earlier', 'generation': 1})):
        (tmp_path / f'stale-{index}').mkdir()
        fx = Fixture(tmp_path / f'stale-{index}', record_extra={'generation': 3})
        ended(fx)
        fx.session.record['observation_unavailable'] = stale
        fx.session.save()
        assert not restart(fx).gone
        fx.close()


def test_a_running_task_is_due_without_a_transcript_change(tmp_path):
    fx = Fixture(tmp_path)
    try:
        fx.write(base_rows(2))
        fx.boundary()
        fx.session.record['tasks'] = {'coverage': 'unknown', 'items': [
            {'id': NATIVE + '/task-9', 'state': 'running', 'source': 'manage_task', 'step_index': 1}]}
        watch = fx.runtime.watches[fx.sid]
        now = time.monotonic()
        assert fx.runtime._observer_candidate(fx.session, watch)
        assert 'task' in fx.runtime._observer_dues(fx.session, watch, now)
        watch.next_task_check = now + fx.runtime.OBSERVER_TASK_S
        assert 'task' not in fx.runtime._observer_dues(fx.session, watch, now + 29)
        assert 'task' in fx.runtime._observer_dues(fx.session, watch, now + 30)
    finally:
        fx.close()


# ---------------------------------------------------------------------------------------------------------------
# The worker's lifetime.

HANG = r'''
import json, os, sqlite3, struct, sys, time
db = None
while True:
    prefix = os.read(0, 8)
    if len(prefix) < 8:
        break
    h, p = struct.unpack('>II', prefix)
    request = json.loads(os.read(0, h))
    db = sqlite3.connect('file:' + request['db'] + '?mode=ro', uri=True, isolation_level=None)
    db.execute('BEGIN')
    db.execute('SELECT count(*) FROM agy_records').fetchone()  # holds a read transaction
    time.sleep(3600)
'''


def test_a_retired_job_is_owned(tmp_path):
    fx = Fixture(tmp_path)
    fx.write(base_rows(2))
    fx.boundary()
    hang = tmp_path / 'hang.py'
    hang.write_text(HANG)
    fx.runtime.observer_worker_argv = [sys.executable, str(hang)]
    fx.runtime.OBSERVER_DEADLINE_S = 0.3

    async def scenario():
        await fx.runtime._observer_spawn()
        states = []
        for attempt in range(5):
            watch = fx.runtime.watches[fx.sid]
            watch.unobserved, watch.retry_at = True, None
            first = fx.runtime.observer.link.process.pid
            await fx.runtime.observer_tick()
            assert fx.runtime.observer.job is not None
            await asyncio.sleep(0.4)
            await fx.runtime.observer_tick()  # past the deadline: retired by a kill, a new worker started
            assert fx.runtime.observer.job is None and fx.runtime.observer.link.process.pid != first
            await asyncio.sleep(0.1)
            states.append(fx.runtime.observer_health()['worker'])
        # The killed workers' read transactions are gone: a full checkpoint completes.
        busy = fx.store.db.execute('PRAGMA wal_checkpoint(TRUNCATE)').fetchone()[0]
        # A late frame of a retired attempt is never applied.
        fx.runtime._observer_message(fx.runtime.observer.link, {'type': 'frame', 'attempt': 1}, b'')
        await stop(fx)
        return states, busy
    states, busy = run(scenario())
    try:
        assert states[:4] == ['running'] * 4 and states[4] == 'stalled', states
        assert fx.runtime.observer.counts['retired'] == 5 and busy == 0
        assert fx.runtime.watches[fx.sid].failures == 5
    finally:
        fx.close()


def test_a_slow_job_that_completes_reads_slow(tmp_path):
    fx = form_increment(tmp_path, N, 1)
    fx.runtime.OBSERVER_SLOW_S = 0

    async def observe():
        try:
            outcomes = await settle(fx)
            return outcomes, fx.runtime.observer_health()['worker']
        finally:
            await stop(fx)
    outcomes, worker = run(observe())
    try:
        assert 'applied' in outcomes and worker == 'slow'
    finally:
        fx.close()


# ---------------------------------------------------------------------------------------------------------------
# Partial applies: the checkpoint's parse state travels with its rows, and unfinished reads unfinished.

def _apply_first_frame_only(fixture):
    """Run one job, apply its first frame, and drop the rest (a crash between frames, at the store's level)."""
    async def scenario():
        await fixture.runtime._observer_spawn()
        held, release = _hold_frames(fixture)
        await fixture.runtime.observer_tick()
        while not held or len(held[0].frames) < 2:
            await asyncio.sleep(0.002)
            if fixture.runtime.observer.job is None:
                raise AssertionError('the job had a single frame')
        job = held[0]
        header, payload = job.frames.popleft()
        assert fixture.runtime.apply_frame(header, payload)
        link = fixture.runtime.observer.link
        fixture.runtime.observer.link = None
        fixture.runtime.observer.job = None
        link.kill()
        await link.stop()
    run(scenario())


def test_a_checkpoint_survives_a_partial_apply(tmp_path):
    """After the observation frame of a CHECKPOINT and before the closing frame, the host is gone (its in-memory
    state with it). The next observation parses the later page with the raised epoch, and the end state equals the
    twin's."""
    fx = Fixture(tmp_path, scale=1, record_extra=RUNNING)
    rows = base_rows(3)
    for i in range(300):
        fx.result(f'r{i:05d}', completion_cursor=i)
    fx.write(rows)
    fx.boundary()
    step = len(rows)
    later = [row(step, 'CHECKPOINT', 'SYSTEM', 'checkpoint'), model(step + 1, model='another-model')]
    later += [row(step + 2 + i) for i in range(400)] + [model(step + 402)]
    fx.write(rows + later)
    fx.save_point('delayed')
    twin = fx.synchronous().contents()
    fx.restore('delayed')
    _apply_first_frame_only(fx)
    try:
        partial = fx.store.agy_get('source', fx.sid, 1)
        record = fx.store.agy_get('execution', fx.sid)
        assert partial['reconciled'] is False  # unfinished reads unfinished
        assert record['context_epoch'] == 1 == partial['context_epoch']  # the parse keys travelled with the rows
        assert record['native_model_mismatch']['actual'] == 'another-model'
        fx.close()
        fx.store = Store(tmp_path / 'host')
        fx.open()  # a new host: nothing of the old one's memory
        watch = fx.runtime.watches[fx.sid] = antigravity._Watch(1)
        watch.unobserved = True

        async def observe():
            try:
                return await settle(fx)
            finally:
                await stop(fx)
        outcomes = run(observe())
        assert 'applied' in outcomes
        later_rows = [entry for entry in fx.store.agy_records('native', fx.sid)
                      if entry['normalized']['step_index'] > step + 200]
        assert later_rows and all(entry['context_epoch'] == 1 for entry in later_rows)
        assert fx.contents() == twin
    finally:
        fx.close()


def test_a_checkpoint_survives_a_partial_apply_fails_without_its_record_keys(tmp_path, monkeypatch):
    """With the record keys taken out of the observation unit, the epoch falls back after a partial apply."""
    worker_patch(tmp_path, monkeypatch, patch_source(without_record_keys))
    fx = Fixture(tmp_path, scale=1, record_extra=RUNNING)
    rows = base_rows(3)
    for i in range(300):
        fx.result(f'r{i:05d}', completion_cursor=i)
    fx.write(rows)
    fx.boundary()
    step = len(rows)
    later = [row(step, 'CHECKPOINT', 'SYSTEM', 'checkpoint'), model(step + 1)]
    later += [row(step + 2 + i) for i in range(400)] + [model(step + 402)]
    fx.write(rows + later)
    _apply_first_frame_only(fx)
    try:
        record = fx.store.agy_get('execution', fx.sid)
        assert record['context_epoch'] == 0  # the protection removed: the record behind its rows
        fx.close()
        fx.store = Store(tmp_path / 'host')
        fx.open()
        watch = fx.runtime.watches[fx.sid] = antigravity._Watch(1)
        watch.unobserved = True
        monkeypatch.delenv('PYTHONPATH')

        async def observe():
            try:
                return await settle(fx)
            finally:
                await stop(fx)
        run(observe())
        later_rows = [entry for entry in fx.store.agy_records('native', fx.sid)
                      if entry['normalized']['step_index'] > step + 200]
        assert any(entry['context_epoch'] == 0 for entry in later_rows)  # the epoch fell back
    finally:
        fx.close()


def test_a_partial_apply_reads_unfinished_and_fails_without_the_reconciled_write(tmp_path, monkeypatch):
    """Between frames the source reads reconciled false, so the published card reads the delivery unfinished
    (observation_pending, not complete). With the reconciled-false writes switched off (Transcript.observe's and the
    first frame's), the source reads settled between frames and this test fails (shown by patch-and-restore)."""
    from test_agy_runtime import publish_cards
    from claude_headless import agy_reads
    fx = form_pending(tmp_path, N, 10)
    _apply_first_frame_only(fx)
    try:
        assert fx.store.agy_get('source', fx.sid, 1)['reconciled'] is False
        publish_cards(fx.runtime)
        body = json.loads(fx.store.db.execute('SELECT body FROM agy_cards WHERE host_uuid=?',
                                              (fx.sid,)).fetchone()[0])
        assert body['delivery']['observation_pending'] is True and body['delivery']['complete'] is False, body
    finally:
        fx.close()


def test_a_checkpoint_survives_a_send_between_its_frames(tmp_path):
    """The CHECKPOINT fixture's first run of §6 R2: after the observation frame and before the closing frame a
    ``send`` (through Runtime.dispatch) voids the job. The next observation parses the later page with the raised
    epoch; the record's and the source's context_epoch agree; native_model_mismatch equals the twin's."""
    fx = Fixture(tmp_path, scale=1, record_extra=RUNNING)
    rows = base_rows(3)
    for i in range(300):
        fx.result(f'r{i:05d}', completion_cursor=i)
    fx.write(rows)
    fx.boundary()
    step = len(rows)
    later = [row(step, 'CHECKPOINT', 'SYSTEM', 'checkpoint'), model(step + 1, model='another-model')]
    later += [row(step + 2 + i) for i in range(400)] + [model(step + 402)]
    fx.write(rows + later)
    fx.save_point('delayed')
    twin_record = fx.synchronous().store.agy_get('execution', fx.sid)
    fx.restore('delayed')
    mid = str(uuid.uuid4())

    async def scenario():
        await fx.runtime._observer_spawn()
        held, release = _hold_frames(fx)
        await fx.runtime.observer_tick()
        while not held or len(held[0].frames) < 2:
            await asyncio.sleep(0.002)
        header, payload = held[0].frames.popleft()
        assert fx.runtime.apply_frame(header, payload)
        await fx.runtime.dispatch('send', execution_id=fx.record['execution_id'], generation=1,
                                  message_uuid=mid, original='hello', submitted='hello')
        for task in fx.session.prompt_tasks.values():
            task.cancel()
        release()
        while fx.runtime.observer.job is not None:
            await asyncio.sleep(0.002)
        voided = dict(fx.runtime.observer.outcomes)
        outcomes = await settle(fx)
        await stop(fx)
        return voided, outcomes
    voided, outcomes = run(scenario())
    try:
        assert voided == {'void': 1} and 'applied' in outcomes
        record, source = fx.store.agy_get('execution', fx.sid), fx.store.agy_get('source', fx.sid, 1)
        later_rows = [entry for entry in fx.store.agy_records('native', fx.sid)
                      if entry['normalized']['step_index'] > step + 200]
        assert later_rows and all(entry['context_epoch'] == 1 for entry in later_rows)
        assert record['context_epoch'] == source['context_epoch'] == twin_record['context_epoch'] == 1
        assert record.get('native_model_mismatch') == twin_record.get('native_model_mismatch')
        assert record['pending_inputs'] == [mid] and source['reconciled'] is True
    finally:
        fx.close()


def _send_between_frames(tmp_path, *, guard=True):
    """A pending transition over 300 results (several frames) whose completed row is a CHECKPOINT, so the job's
    closing frame carries the execution record; between the first and the second frame a ``send`` goes through
    ``Runtime.dispatch`` (the real admission path: receipt, record, pending input)."""
    fx = Fixture(tmp_path, record_extra=RUNNING)
    for i in range(300):
        fx.result(f'r{i:05d}', completion_cursor=i)
    rows = base_rows(3)
    tail = line(row(5, 'CHECKPOINT', 'SYSTEM', 'checkpoint'))  # the job changes the record: both units carry it
    fx.write(rows, tail[:-1])
    fx.boundary()
    fx.write(rows, tail)
    mid = str(uuid.uuid4())

    async def scenario():
        if not guard:  # the per-frame check switched off: only the attempt and generation are checked
            fx.runtime.store.agy_records_version = lambda sid: fx.runtime.observer.job.records_version \
                if fx.runtime.observer.job and fx.runtime.observer.job.records_version is not None else None
        await fx.runtime._observer_spawn()
        held, release = _hold_frames(fx)
        await fx.runtime.observer_tick()
        while not held or len(held[0].frames) < 2:
            await asyncio.sleep(0.002)
        job = held[0]
        header, payload = job.frames.popleft()
        if not guard:
            job.records_version = header['records_version']
        assert fx.runtime.apply_frame(header, payload)
        receipt = await fx.runtime.dispatch('send', execution_id=fx.record['execution_id'], generation=1,
                                            message_uuid=mid, original='hello', submitted='hello')
        for task in fx.session.prompt_tasks.values():
            task.cancel()
        assert receipt['accepted']
        release()
        while fx.runtime.observer.job is not None:
            await asyncio.sleep(0.002)
        after_job = (fx.store.agy_get('execution', fx.sid)['pending_inputs'], dict(fx.runtime.observer.outcomes))
        if not guard:
            del fx.runtime.store.agy_records_version
        outcomes = await settle(fx)
        await stop(fx)
        return outcomes, after_job
    outcomes, after_job = run(scenario())
    return fx, mid, outcomes, after_job


def test_a_writer_between_frames_voids_the_rest(tmp_path):
    fx, mid, outcomes, after_job = _send_between_frames(tmp_path)
    try:
        assert after_job == ([mid], {'void': 1})
        assert 'applied' in outcomes  # the next job completes
        assert fx.store.agy_get('execution', fx.sid)['pending_inputs'] == [mid]  # the input stays pending
        assert fx.store.agy_get('receipt', fx.sid, mid)['status'] == 'accepted'
        assert not any(r.get('observation_pending') for r in fx.store.agy_records('result', fx.sid))
    finally:
        fx.close()


def test_a_writer_between_frames_fails_without_the_per_frame_check(tmp_path):
    fx, mid, outcomes, after_job = _send_between_frames(tmp_path, guard=False)
    try:
        assert after_job == ([], {'applied': 1})  # the stale closing frame landed: the input dropped out
    finally:
        fx.close()


def test_the_loop_spies_see_a_sequence_run_on_the_loop(tmp_path):
    """The spies' own check: a run of the sequence on the loop thread (a boundary) is recorded."""
    fx = form_increment(tmp_path, N, 1)
    try:
        with LoopSpies(fx) as spies:
            fx.boundary()
        names = {name for name, _ in spies.calls}
        assert {'reconcile_owned', 'observe', 'reconcile', 'reconcile_receipts'} <= names
    finally:
        fx.close()


def test_a_worker_on_other_code_is_refused(tmp_path, monkeypatch):
    """A worker that loaded other code than the host runs (the checkout changed on disk since the host started) is
    refused at its hello: no job is sent to it, and the observer reads stalled with the reason."""
    fx = form_increment(tmp_path, N, 1)
    monkeypatch.setattr(antigravity, 'OBSERVER_CODE', 'the code this host started with')

    async def scenario():
        await fx.runtime._observer_spawn()
        for _ in range(500):
            if fx.runtime.observer.link is None:
                break
            await asyncio.sleep(0.01)
        await fx.runtime.observer_tick()
        health = fx.runtime.observer_health()
        await stop(fx)
        return health
    health = run(scenario())
    try:
        assert health['worker'] == 'stalled' and 'restart the host' in health['last_error']
        assert fx.runtime.observer.outcomes == {} and fx.store.agy_get('source', fx.sid, 1)['pending']
    finally:
        fx.close()


# ---------------------------------------------------------------------------------------------------------------
# The scratch-host variants ([ap:NQ6Z23] §6 R2): a real host process, its Neon session warm-adopted over channels,
# every writer through the real dispatch path, and a real SIGKILL. Each starts real host processes, so each is slow
# and opt-in (``OC_AGY_OBSERVER_SCRATCH_TEST=1``) and runs alone in a parallel run (``exclusive``). None of it is
# production code: the hooks are this file's ``host_main``, set by an environment name at the host's start.

SCRATCH_TEST = 'OC_AGY_OBSERVER_SCRATCH_TEST'
HOLD_AFTER, STALL_AT_FILE, NO_FRAME_CHECK, NO_RECONCILED = (
    'R2_TESTS_HOLD_AFTER', 'R2_TESTS_STALL_AT_FILE', 'R2_TESTS_NO_FRAME_CHECK', 'R2_TESTS_NO_RECONCILED')
TWIN_RECORD_KEYS = ('context_epoch', 'native_model_mismatch', 'pending_inputs', 'tasks', 'wake_pending', 'own_turn')


def on_scratch(test):
    """A scratch-host variant: slow, opt-in, alone in a parallel run."""
    for mark in reversed((pytest.mark.slow, pytest.mark.exclusive, pytest.mark.skipif(
            not os.environ.get(SCRATCH_TEST),
            reason=f'starts real scratch host processes; opt in with {SCRATCH_TEST}=1'))):
        test = mark(test)
    return test


def hooks_folder(base, pid=None):
    """Where one host process's hooks answer from: its own folder, so a successor's markers never pass for the
    killed host's."""
    return base / f'hooks-{os.getpid() if pid is None else pid}'


def mark(base, name, value):
    """A marker file the host's hooks answer through, replaced whole (a reader never sees half of it)."""
    path = base / name
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix('.next')
    temporary.write_text(value if isinstance(value, str) else json.dumps(value))
    os.replace(temporary, path)


def until(predicate, seconds=90, what='the scratch host'):
    """Poll until ``predicate`` answers something; the assertion names what did not reach its boundary."""
    deadline = time.monotonic() + seconds
    while True:
        value = predicate()
        if value:
            return value
        assert time.monotonic() < deadline, f'{what} did not reach its fixture boundary'
        time.sleep(.02)


def readonly(base):
    return sqlite3.connect(f"file:{base / 'host' / 'host.sqlite3'}?mode=ro", uri=True)


def stored(base, sid, kind, key=''):
    """One committed record, read-only, the connection closed again at once."""
    db = readonly(base)
    try:
        row = db.execute('SELECT body FROM agy_records WHERE kind=? AND host_uuid=? AND record_key=?',
                         (kind, sid, str(key))).fetchone()
    finally:
        db.close()
    return None if row is None else json.loads(row[0])


def card(base, sid):
    db = readonly(base)
    try:
        row = db.execute('SELECT body FROM agy_cards WHERE host_uuid=?', (sid,)).fetchone()
    finally:
        db.close()
    return None if row is None else json.loads(row[0])


def native_rows(base, sid):
    db = readonly(base)
    try:
        rows = [json.loads(body) for (body,) in db.execute(
            'SELECT body FROM agy_records WHERE kind=? AND host_uuid=? ORDER BY rowid', ('native', sid))]
    finally:
        db.close()
    return rows


def masked(db, sid, run):
    """The execution's records with the stamps a second computation moves masked, and ``run`` read as ``<run>``."""
    out = {}
    for kind, key, text in db.execute('SELECT kind, record_key, body FROM agy_records WHERE host_uuid=? '
                                      'ORDER BY rowid', (sid,)):
        body = json.loads(text)
        if kind == 'native':
            body.pop('arrival_at', None)
        if kind == 'source':
            body.pop('observed_at', None)
        out[(kind, key)] = json.dumps(body, ensure_ascii=False, sort_keys=True).replace(str(run), '<run>')
    return out


def context_facts(report):
    """A context report without its clocks and stamps: what must equal the twin's."""
    facts = {key: copy.deepcopy(report.get(key)) for key in (
        'ok', 'reason', 'occupancy', 'input_tokens', 'cache_read_tokens', 'output_tokens', 'invocation',
        'context_epoch', 'reported_window', 'hook_coverage', 'delivery')}
    facts['source'] = {key: (report.get('source') or {}).get(key) for key in (
        'offset', 'pending', 'prefix_ok', 'reconciled', 'reason', 'context_epoch', 'last_step')}
    return facts


def observer(client):
    return client.call('health')['antigravity']['observer']


def current_state(client, execution_id):
    """The stored ``state`` once its card is published at the record's version (a stale card answers unknown)."""
    return until(lambda: (lambda state: None if state.get('card_pending') or state['card_version'] != state['version']
                          else state)(client.call('antigravity', operation='state', execution_id=execution_id)),
                 what='the published card')


def source_complete(base, sid):
    source = stored(base, sid, 'source', 1) or {}
    return bool(source.get('reconciled') is True and not source.get('pending'))


def peer_binding(pid):
    """The generation's private binding, as the native process holds it (its environment): what its hook script sends."""
    environ = Path(f'/proc/{pid}/environ').read_bytes().split(b'\0')
    return next(item.split(b'=', 1)[1].decode() for item in environ if item.startswith(b'AGY_CONTEXT_BINDING='))


def acp_update(state, update):
    """What the native frontend writes to its stdout channel; the host projects it as it arrives."""
    with (Path(state['run_dir']) / 'stdout.bin').open('ab') as file:
        file.write((json.dumps({'jsonrpc': '2.0', 'method': 'session/update', 'params': {
            'sessionId': state['native_session_id'], 'update': update}}) + '\n').encode())


def without_reconciled_writes():
    """A protection removed, in the calling process: ``Transcript.observe`` writes no ``reconciled: false`` with new
    rows, and the first frame of a multi-frame job carries its source as it was (``agy_shadow.plan``)."""
    observe = agy_context.Transcript.observe

    def unreconciled(self, *args, **kwargs):
        put = self.store.agy_put

        def off(kind, host_uuid, body, key=''):
            if kind == 'source' and body.get('reconciled') is False:
                body = {**body, 'reconciled': True}
            return put(kind, host_uuid, body, key)
        self.store.agy_put = off
        try:
            return observe(self, *args, **kwargs)
        finally:
            self.store.agy_put = put
    agy_context.Transcript.observe = unreconciled

    plan = agy_shadow.plan

    def planned(store, view, snapshot_record, **limits):
        frames = plan(store, view, snapshot_record, **limits)
        if len(frames) > 1:
            puts = []
            for item in frames[0]['puts']:
                kind, sid, key, text, facts = item.kind, item.host_uuid, item.key, item.text, item.facts
                source = json.loads(text) if kind == 'source' else {}
                if source.get('reconciled') is False:
                    text = json.dumps({**source, 'reconciled': True}, ensure_ascii=False)
                puts.append(host_enums.AgyEncodedPut(kind, sid, key, text, facts))
            frames[0]['puts'] = puts
        return frames
    agy_shadow.plan = planned


def without_reconciled_reconstruction():
    """A protection removed, in a host process before its Host is built (reconstruction runs in ``Host.__init__``):
    the seed it writes for an adopted session, ``reconciled: false``, stays as stored."""
    from claude_headless import antigravity
    reconstruct = antigravity.Runtime.reconstruct

    def unreconstructing(runtime, record, **kwargs):
        store, record_put, get = runtime.store, runtime.store.agy_put, runtime.store.agy_get

        def unreconciled(kind, sid, body, key=''):
            held = get(kind, sid, key) if kind == 'source' else None
            if (isinstance(held, dict) and held.get('reconciled') is not False and body.get('reconciled') is False
                    and {k: v for k, v in body.items() if k != 'reconciled'} ==
                    {k: v for k, v in held.items() if k != 'reconciled'}):
                body = {**body, 'reconciled': held.get('reconciled')}  # the write switched off
            return record_put(kind, sid, body, key)
        store.agy_put = unreconciled
        try:
            return reconstruct(runtime, record, **kwargs)
        finally:
            store.agy_put = record_put
    antigravity.Runtime.reconstruct = unreconstructing


def worker_patch_env(base, *functions):
    """The environment that patches a scratch host's worker process with these functions (``patch_source``). The
    host process imports the same modules at its startup, so it applies them too: nothing of a patch is left to the
    worker alone."""
    folder = base / 'worker-patch'
    folder.mkdir(parents=True, exist_ok=True)
    (folder / 'sitecustomize.py').write_text(patch_source(*functions))
    # The scripts folder too: the host process imports the modules before its own path is set.
    return {'PYTHONPATH': str(folder) + os.pathsep + str(Path(__file__).resolve().parent)}


class HostHooks:
    """The scratch host's test hooks, on its Runtime and Store instances: the seams the in-process tests patch on a
    fixture (``apply_frame``, ``_observer_schedule``, ``agy_records_version``, ``agy_file_put``)."""

    def __init__(self, base, host):
        self.base, self.host = base, host          # ``base`` is this process's hooks folder (hooks_folder)
        self.runtime = runtime = host.antigravity
        setting = os.environ.get(HOLD_AFTER)
        self.hold_after = None if setting is None else (setting if setting == 'original' else int(setting))
        self.hold_file = bool(os.environ.get(STALL_AT_FILE))
        self.no_check = bool(os.environ.get(NO_FRAME_CHECK))
        self.holding, self.holds, self.releases = False, 0, 0
        self.job, self.applied, self.marked, self.frames = None, 0, False, []
        self.apply, self.schedule = runtime.apply_frame, runtime._observer_schedule
        runtime.apply_frame, runtime._observer_schedule = self._apply, self._schedule
        store = host.store
        if self.no_check:
            self.version = store.agy_records_version
            store.agy_records_version = self._records_version
        if self.hold_file:
            file_put = store.agy_file_put

            def stalling(path, data, **options):
                made = file_put(path, data, **options)
                if str(path).endswith('original.bin'):
                    mark(base, 'file-written', {'path': str(path), 'bytes': len(data)})
                    while True:  # the imitated crash lands here: this frame never commits
                        time.sleep(.05)
                return made
            store.agy_file_put = stalling

    def _records_version(self, sid):
        """The per-frame check switched off: the loop reads the job's own value back."""
        job = self.runtime.observer.job
        return self.version(sid) if job is None else job.records_version

    def _schedule(self):
        job = self.runtime.observer.job
        if job is not self.job:
            self.job, self.applied, self.marked, self.frames = job, 0, False, []
            self.holding = self.hold_after == 0  # every job waits before its first frame
        if self.holding:
            if job is not None and job.frames and not self.marked:
                self._hold()
            return
        self.schedule()

    def _apply(self, header, payload):
        """One frame through the original ``apply_frame``. A hold that falls after this frame is armed before it is
        applied: the original schedules the next frame itself before it returns, and that scheduling must find the
        hook already holding. (0 holds before the first frame only: ``_schedule`` re-arms it at each job.)"""
        from claude_headless.agy_observer_worker import decode_frame
        job = self.runtime.observer.job
        if self.no_check and job is not None and job.records_version is None:
            job.records_version = header['records_version']
        if job is not self.job:
            self.job, self.applied, self.marked, self.frames = job, 0, False, []
        at_end = not header.get('last') and (
            (isinstance(self.hold_after, int) and self.hold_after > 0 and self.hold_after == self.applied + 1) or
            (self.hold_after == 'original' and any(str(path).endswith('original.bin')
                                                   for path, _ in header.get('files', []))))
        self.holding = self.holding or at_end
        written = self.apply(header, payload)
        if written:
            frame = decode_frame(header, payload)
            sources = [json.loads(put.text).get('reconciled') for put in frame['puts'] if put.kind == 'source']
            self.frames.append({'index': header.get('index'), 'units': list(header['units']),
                                'reconciled': sources[0] if sources else None,
                                'files': [path for path, _ in frame['files']]})
            self.applied += 1
            if at_end:
                self._hold()
        elif at_end:
            self.holding = False  # the frame was not written: nothing of the job is left to hold
        return written

    def _hold(self):
        """Hold the job's remaining frames until SIGUSR2; the marker names the job and what it applied so far."""
        self.holding = self.marked = True
        self.holds += 1
        observer = self.runtime.observer
        if observer.apply_handle is not None:  # never a frame already scheduled
            observer.apply_handle.cancel()
            observer.apply_handle = None
        job = observer.job
        mark(self.base, 'held', {
            'holds': self.holds, 'attempt': job.attempt if job else None,
            'frames': self.frames})  # the frames still arriving are not counted: the marker is read at once

    def release(self):
        self.holding = False
        self.releases += 1
        mark(self.base, 'released', str(self.releases))
        self.schedule()


def host_main(base):
    """The scratch host of the §6 R2 variants: ``test_agy_warm_adoption``'s channel peer and ``HostHooks``, each set by
    an environment name at its start. SIGUSR2 releases a held job."""
    from test_agy_warm_adoption import WarmHarness
    if os.environ.get(NO_RECONCILED):
        without_reconciled_reconstruction()  # before the Host is built: its __init__ reconstructs
    fixture = WarmHarness(base)
    hooks = HostHooks(hooks_folder(base), fixture.host)

    async def serve():
        loop = asyncio.get_running_loop()
        loop.add_signal_handler(signal.SIGUSR2, hooks.release)
        await fixture.host.serve()
    asyncio.run(serve())


class ScratchHost:
    """One scratch host process on ``base`` (its state root ``base/host``, its socket ``base/host.sock``): this file's
    ``host_main``, so the hooks are set by its environment. Its own session, so a kill reaches the host alone and
    never the channel peer; a start on the same root adopts the peer."""

    def __init__(self, base):
        self.base, self.process, self.starts, self.peer = base, None, 0, None

    def start(self, **env):
        self.starts += 1
        log = (self.base / f'host-{self.starts}.log').open('wb')
        clean = {name: value for name, value in os.environ.items()
                 if not name.startswith(('CLAUDE', 'CC_CONTEXT_', 'AGY_CONTEXT_'))}
        self.process = subprocess.Popen([sys.executable, '-B', __file__, '--host', str(self.base)], stdout=log,
                                        stderr=log, env={**clean, **env}, start_new_session=True)
        log.close()
        self.hooks = hooks_folder(self.base, self.process.pid)  # empty until this host writes a marker
        client = Client(self.base / 'host.sock')

        def ready():
            assert self.process.poll() is None, self.log()
            try:
                return client.call('health')['host_pid'] == self.process.pid
            except (OSError, HostError):
                return False
        until(ready, 120, 'the scratch host')
        return client

    def log(self):
        return (self.base / f'host-{self.starts}.log').read_text()[-4000:]

    def marker(self, name):
        path = self.hooks / name
        return json.loads(path.read_text()) if path.exists() else None

    def held(self, holds=1, what='a held frame'):
        return until(lambda: (self.marker('held') or {}).get('holds', 0) >= holds and self.marker('held'),
                     what=what)

    def released(self):
        path = self.hooks / 'released'
        return int(path.read_text() or 0) if path.exists() else 0

    def release(self):
        before = self.released()
        self.process.send_signal(signal.SIGUSR2)
        until(lambda: self.released() > before, 30, 'the release')

    def depart(self):
        """SIGTERM: the warm departure (the channel peer keeps its native work)."""
        self.process.terminate()
        self.process.wait(30)

    def kill(self):
        """SIGKILL: the host process dies where it stands."""
        self.process.kill()
        self.process.wait(30)

    def dispose(self):
        """End the fixture: the channel peer (its exact pid, if it still lives) and the host."""
        from claude_headless.host import witness
        if self.peer is not None and witness(self.peer):
            try:
                os.kill(self.peer, signal.SIGKILL)
            except ProcessLookupError:
                pass
        if self.process is not None and self.process.poll() is None:
            self.process.kill()
            self.process.wait(30)


def over(base, sid, store=None):
    """``Fixture``'s host side over a scratch host's state root, with no host running: the real execution record, its
    run folder and its transcript. The seed's last boundary and the twin run the host's own sequence from here."""
    fx = Fixture.__new__(Fixture)
    fx.tmp, fx.sid, fx.store = base, sid, store or Store(base / 'host')
    fx.record = fx.store.agy_get('execution', sid)
    fx.reference = fx.record['last_hook_reference']
    fx.path, fx.native_root, fx.run = (Path(fx.reference['transcriptPath']),
                                       Path(fx.reference['artifactDirectoryPath']), Path(fx.record['run_dir']))
    fx.open()
    fx.record = fx.session.record
    return fx


def transcript_rows(fx):
    return [json.loads(text) for text in fx.path.read_bytes().splitlines() if text]


def append_rows(fx, rows):
    """What the native writer does after the last boundary: rows land in the transcript, with no hook after them."""
    with fx.path.open('ab') as out:
        out.write(b''.join(line(value) for value in rows))


def launched(host, base):
    """A Neon execution on a real scratch host (the channel peer), its first ordinary turn done and settled. The gate
    file is removed afterwards, so a later ``send`` keeps its turn at the peer's gate. Answers the stored ``state``."""
    (base / 'continue').write_text('the channel peer answers at once')
    client = host.start()
    record = client.call('antigravity', operation='launch', host_uuid=str(uuid.uuid4()), model='gemini-4-neon',
                         effort='xhigh', system_prompt='whole fixture append', doctrine_source=__file__,
                         agent='quick-neon-xhigh', program='[ap:OFFLINE]', socket='[ap:OFFLINE]', parent=None,
                         labels={})
    execution_id, host.peer = record['execution_id'], record['pid']
    until(lambda: client.call('antigravity', operation='state', execution_id=execution_id)['ready'], what='the launch')
    mid = str(uuid.uuid4())
    client.call('antigravity', operation='send', execution_id=execution_id, generation=1, message_uuid=mid,
                original='ordinary work', submitted='ordinary work')
    until(lambda: (client.call('antigravity', operation='receipt', execution_id=execution_id, message_uuid=mid)
                   or {}).get('completed'), what='the first turn')
    until(lambda: client.call('antigravity', operation='state', execution_id=execution_id)['phase'] == 'done',
          what='the settled card')
    for name in ('continue', 'continue.waiting'):
        (base / name).unlink(missing_ok=True)
    return client, client.call('antigravity', operation='state', execution_id=execution_id)


def prepared_batch(client, state, binding):
    """Through the real dispatch path on the host: a PostToolUse that retains an injected result, then the
    PreInvocation that prepares it (``test_agy_warm_adoption``'s callback provenance). Answers the PreInvocation's
    answer: its ``callback_id`` and the response a later ``_hook_emitted`` must echo."""
    root, transcript = Path(state['last_hook_reference']['artifactDirectoryPath']), state['last_hook_reference']['transcriptPath']
    path = root / '.system_generated' / 'steps' / '1' / 'output.txt'
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b'Exact retained output of the batch')
    banner = ("The tool's output was truncated due to being too long. You can find the full output in a file at "
              f"{path.as_uri()}.\n\nHere is a preview with the middle of the output truncated:\npreview only")
    common = {'conversationId': state['native_session_id'], 'artifactDirectoryPath': str(root),
              'transcriptPath': transcript, 'modelName': 'gemini-4-neon-xhigh'}
    bound = dict(execution_id=state['execution_id'], generation=1, binding=binding)
    client.call('antigravity', operation='_hook', **bound, instance_id='post fixture', raw=json.dumps({
        **common, 'hookEventName': 'PostToolUse', 'stepIdx': 1, 'error': '', 'result': banner,
        'toolCall': {'id': 'call batch', 'name': 'mcp_workflowy_node', 'args': {'verb': 'read', 'params': {}}}}))
    planned = client.call('antigravity', operation='_hook', **bound, instance_id='one response owner', raw=json.dumps(
        {**common, 'hookEventName': 'PreInvocation', 'initialNumSteps': 2, 'invocationNum': 1}))
    assert planned['response_text'] != '{}', planned  # the retained result was prepared for injection
    return planned


def twin_of(base, sid):
    """The synchronous sequence on a copy of the state as it stands, no host running (the store; the run folder's
    capture and results): what a job that starts from this snapshot must arrive at. The copy's record points at the
    copied run folder, so a path inside it reads ``<run>`` on both sides. Answers ``contents`` (every record but
    the execution record's, masked), ``keys`` (the execution record's keys the sequence owns), ``context`` (the
    context report without its clocks) and ``capture``."""
    real = over(base, sid)
    real.store.db.execute('PRAGMA wal_checkpoint(TRUNCATE)')
    real.store.db.close()
    point, run = private_dir(base / 'twin'), real.run
    (point / 'host').mkdir()
    shutil.copy2(base / 'host' / 'host.sqlite3', point / 'host' / 'host.sqlite3')
    copy_run = private_dir(point / 'run')
    for path in run.glob('transcript-*.bin'):
        shutil.copy2(path, copy_run / path.name)
    if (run / 'results').is_dir():
        shutil.copytree(run / 'results', copy_run / 'results')
    store = Store(point / 'host')
    record = copy.deepcopy(store.agy_get('execution', sid))
    record['run_dir'] = str(copy_run)

    def moved(path):
        return str(copy_run) + path[len(str(run)):] if isinstance(path, str) and path.startswith(str(run) + '/') else path
    for result in store.agy_records('result', sid):
        for key in ('artifact_path', 'manifest_path'):
            if key in result:
                result[key] = moved(result[key])
        store.agy_put('result', sid, result, result['result_id'])
    store.agy_put('execution', sid, record)
    twin = over(point, sid, store=store)
    try:
        twin.synchronous()
        # A restarted live host verifies the complete adopted prefix, beyond the observer's tail window.
        # Give the twin that same evidence before comparing whole source records, including their hash.
        twin.session.adopted = True
        asyncio.run(twin.runtime.verify_adopted_prefixes())
        contents = {key: text for key, text in masked(twin.store.db, sid, copy_run).items() if key[0] != 'execution'}
        keys = {key: copy.deepcopy(twin.record.get(key)) for key in TWIN_RECORD_KEYS}
        context = context_facts(context_report(twin.store, twin.record, twin.session.delivery))
        capture = twin.capture()
    finally:
        twin.close()
    return SimpleNamespace(contents=contents, keys=keys, context=context, capture=capture)


# A writer between two frames, each through the real dispatch path.

WRITERS = ['send', '_hook_emitted', 'acp task update', 'close']


def write_between(client, base, state, binding, planned, writer):
    """The writer, between frame 1 and frame 2. Answers what the route must leave behind."""
    bound = dict(execution_id=state['execution_id'], generation=1)
    if writer == 'send':
        mid = str(uuid.uuid4())
        receipt = client.call('antigravity', operation='send', **bound, message_uuid=mid,
                              original='between frames', submitted='between frames')
        assert receipt['accepted'], receipt
        return mid
    if writer == '_hook_emitted':
        answer = client.call('antigravity', operation='_hook_emitted', **bound, binding=binding,
                             callback_id=planned['callback_id'], instance_id='one response owner',
                             response_sha256=hashlib.sha256(planned['response_text'].encode()).hexdigest())
        assert answer['emitted'] is True, answer
        return planned
    if writer == 'acp task update':
        update = {'sessionUpdate': 'tool_call_update', 'toolCallId': 'task-list', 'name': 'manage_task',
                  'args': {'Action': 'list'}, 'status': 'completed',
                  'rawOutput': json.dumps({'tasks': [{'id': state['native_session_id'] + '/task-1',
                                                       'status': 'running'}]})}
        acp_update(state, update)
        until(lambda: stored(base, state['host_uuid'], 'call', 'task-list') is not None,
              what='the ACP task update projected')
        return update
    closed = client.call('antigravity', operation='close', execution_id=state['execution_id'], force=True,
                         decider={'kind': 'dan', 'ref': 'scratch-host writer test'})
    assert closed['closed'] is True, closed
    return None


def between_frames(host, base, writer, *, guard=True):
    """§6 R2's writer between two frames, on a real scratch host. The session's observer job is three frames (the
    observation unit of a 199-row page by itself, its 301 results, the closing unit with the execution record); the
    first is applied and the rest held; ``writer`` lands between them through the real dispatch path; the rest is
    released. With ``guard`` off the host's per-frame check is switched off, so the stale frames land. Answers
    ``(client, state, left, held)``: ``left`` is what the writer must leave behind. The next job is held after its
    first frame (released only with the guard on, so it completes)."""
    client, state = launched(host, base)
    sid, eid = state['host_uuid'], state['execution_id']
    planned = prepared_batch(client, state, peer_binding(host.peer))
    host.depart()  # the warm departure: the peer stays for the successor
    fx = over(base, sid)
    try:
        step = len(transcript_rows(fx))
        # Evidence after the last boundary, two pages: a CHECKPOINT, then rows (no invocation after the batch's).
        append_rows(fx, [row(step, 'CHECKPOINT', 'SYSTEM', 'checkpoint')] + [row(step + 1 + i) for i in range(250)])
        for i in range(300):  # a pending transition on every result
            fx.result(f'r{i:05d}', completion_cursor=i)
    finally:
        fx.close()
    env = {HOLD_AFTER: '1'}
    if not guard:
        env[NO_FRAME_CHECK] = '1'
    client = host.start(**env)  # the successor: warm-adopts the peer over channels; its first job is held after frame 1
    held = host.held(1, 'the observation frame')
    assert [(f['units'], f['reconciled']) for f in held['frames']] == [(['observation'], False)], held
    left = write_between(client, base, state, peer_binding(host.peer), planned, writer)
    host.release()
    until(lambda: (lambda health: health['running'] is None and (health['void'] == 1 if guard else
                                                                health['applied'] == 1 and health['void'] == 0))(
        observer(client)), what='the released job')
    if writer != 'close':
        host.held(2, "the next job's first frame")
        if guard:
            host.release()
            until(lambda: source_complete(base, sid), what='the next job')
    return client, state, left, held


def writer_left_its_mark(base, client, state, left, writer):
    """The positive's checks: the route's fact stands after the void and the next job, and the source is complete."""
    sid = state['host_uuid']
    health = observer(client)
    assert health['void'] == 1 and (health['applied'] >= 1 if writer != 'close' else health['applied'] == 0), health
    if writer == 'send':
        assert stored(base, sid, 'execution')['pending_inputs'] == [left]  # the input stays pending
        receipt = client.call('antigravity', operation='receipt', execution_id=state['execution_id'],
                              message_uuid=left)
        assert receipt['accepted'] is True and receipt['completed'] is False, receipt
        assert current_state(client, state['execution_id'])['pending_message_uuids'] == [left]
    elif writer == '_hook_emitted':
        assert stored(base, sid, 'hook', left['callback_id'])['state'] == 'emitted'  # the emitted mark stays
        batch = stored(base, sid, 'batch', left['callback_id'])
        assert batch['state'] == 'emitted' and all(
            stored(base, sid, 'result', rid)['state'] == 'emitted' for rid in batch['result_ids'])
    elif writer == 'acp task update':
        call = stored(base, sid, 'call', 'task-list')  # the task stays
        assert call['native_status'] == 'completed' and call['native_update'] == left, call
    else:
        assert stored(base, sid, 'execution')['owner'] == 'gone'  # the close proceeded
    assert source_complete(base, sid), stored(base, sid, 'source', 1)


@on_scratch
@pytest.mark.parametrize('writer', WRITERS)
def test_a_writer_between_frames_voids_the_rest_on_a_scratch_host(tmp_path, writer):
    """§6 R2: through a scratch host's socket. Between frame 1 and frame 2, a ``send``, a ``_hook_emitted``, an ACP
    task update and a ``close``, each voiding the rest; the input stays pending, the emitted mark stays, the task
    stays, the close proceeds; the next job completes."""
    host = ScratchHost(tmp_path)
    try:
        client, state, left, held = between_frames(host, tmp_path, writer)
        writer_left_its_mark(tmp_path, client, state, left, writer)
    finally:
        host.dispose()


@on_scratch
@pytest.mark.parametrize('writer', ['send', '_hook_emitted'])
def test_a_writer_between_frames_on_a_scratch_host_fails_without_the_per_frame_check(tmp_path, writer):
    """The host's per-frame check switched off: the writer lands between frame 1 and frame 2, and the stale frames
    after it land too. Read while the next job is held, before it derives anything again: the input drops out of
    ``pending_inputs`` (the closing frame's record is the job's), or the emitted mark reverts (the batch's result is
    the snapshot's); so the test's own check fails."""
    host = ScratchHost(tmp_path)
    try:
        client, state, left, held = between_frames(host, tmp_path, writer, guard=False)
        sid = state['host_uuid']
        health = observer(client)
        assert health['void'] == 0 and health['applied'] == 1, health  # the stale frames landed
        if writer == 'send':
            assert stored(tmp_path, sid, 'execution')['pending_inputs'] == []  # the input dropped out
        else:
            batch = stored(tmp_path, sid, 'batch', left['callback_id'])
            assert all(stored(tmp_path, sid, 'result', rid)['state'] == 'prepared'
                       for rid in batch['result_ids'])  # the emitted mark reverted
        with pytest.raises(AssertionError):
            writer_left_its_mark(tmp_path, client, state, left, writer)
    finally:
        host.dispose()


# A crash between frames, with the effect-path fixture: a real retained original.

KILLS = ['after the original', 'before its frame commits']
EFFECT_OUTPUT = 'retained inline workflowy output'
def effect_state(host, base):
    """§6 R2's effect-path fixture on a real scratch host: a completed inline Workflowy call with no PostToolUse hook
    (an ACP frame, projected by the host), its output row before the last boundary, whose end recorded the missing
    hook, and the consuming invocation after it. That invocation's model name is just over 1 MiB, so the execution
    record's changed key makes the observation unit and the closing unit frames of their own and the job is three
    frames: observation, the effect (``original.bin`` and the result naming it), closing. The first host departs
    (warm). Answers the stored ``state``."""
    client, state = launched(host, base)
    sid = state['host_uuid']
    acp_update(state, {'sessionUpdate': 'tool_call_update', 'toolCallId': 'c-effect', 'name': 'mcp_workflowy_node',
                       'args': {'verb': 'read', 'params': {}}, 'status': 'completed', 'rawOutput': EFFECT_OUTPUT})
    until(lambda: stored(base, sid, 'call', 'c-effect') is not None, what='the unhooked call projected')
    host.depart()
    fx = over(base, sid)
    try:
        step = len(transcript_rows(fx))
        append_rows(fx, [row(step, content=EFFECT_OUTPUT)])  # the inline boundary, before the last boundary
        fx.boundary()                                       # the last boundary ...
        fx.runtime.missing_hooks(fx.session, 0)             # ... whose end recorded the missing hook
        append_rows(fx, [model(step + 1, model='m' * (1024 * 1024 + 16 * 1024))])  # the consuming invocation, after it
    finally:
        fx.close()
    return state


def crash_between_frames(host, base, kill, env):
    """The host is killed with SIGKILL while its job stands between the effect frame and the closing frame: after
    the frame that wrote ``original.bin`` (kill 0), or after that file is written and before its frame commits
    (kill 1). Answers ``(state, twin, original, held)``: the twin is taken after the crash, from the snapshot the
    successor's job starts from."""
    state = effect_state(host, base)
    sid = state['host_uuid']
    call = stored(base, sid, 'call', 'c-effect')
    original = Path(state['run_dir']) / 'results' / call['missing_hook_result_id'] / 'original.bin'
    client = host.start(**{**env, **({HOLD_AFTER: 'original'} if kill == 0 else {STALL_AT_FILE: '1'})})
    if kill == 0:
        held = host.held(1, "the frame that wrote original.bin")
        assert [(f['units'], f['files']) for f in held['frames']] == [
            (['observation'], []), (['effect'], [str(original)])], held
    else:
        until(lambda: host.marker('file-written'), what='the file create inside its frame')
    host.kill()
    assert original.read_bytes() == EFFECT_OUTPUT.encode()
    return state, twin_of(base, sid), original, (held if kill == 0 else None)


def after_restart(host, client, base, state):
    """The successor (its job held before its first frame) adopted the peer; answers the ``state`` and the card it
    reads at once."""
    host.held(1, "the successor's job")
    current = current_state(client, state['execution_id'])
    return current, card(base, state['host_uuid'])


def reads_unfinished(current, body, base, sid):
    """The positive's first checks: after the restart the card and ``state`` read unfinished at once."""
    for delivery in (current['delivery'], body['delivery']):
        assert delivery['observation_pending'] is True and delivery['complete'] is False, delivery
    assert current['phase'] != 'done' and stored(base, sid, 'source', 1)['reconciled'] is False


def completed_to_the_twin(base, client, state, twin, original):
    """The positive's last checks: one job completes to the twin's state, and exactly one result names the original."""
    sid, run = state['host_uuid'], Path(state['run_dir'])
    until(lambda: (lambda health: health['running'] is None and health['applied'] == 1)(observer(client)),
          what='the completing job')
    health = observer(client)
    assert health['void'] == 0 and health['retired'] == 0, health
    db = readonly(base)
    try:
        final = masked(db, sid, run)
    finally:
        db.close()
    assert {key: text for key, text in final.items() if key[0] != 'execution'} == twin.contents
    record = stored(base, sid, 'execution')
    assert {key: record.get(key) for key in TWIN_RECORD_KEYS} == twin.keys
    naming = [body for (kind, _), text in final.items() if kind == 'result'
              for body in (json.loads(text),) if body.get('artifact_path', '').endswith('original.bin')]
    assert len(naming) == 1 and original.read_bytes() == EFFECT_OUTPUT.encode()
    assert (run / 'transcript-1.bin').read_bytes() == twin.capture
    assert current_state(client, state['execution_id'])['delivery']['complete'] is True


@on_scratch
@pytest.mark.parametrize('kill', KILLS)
def test_a_crash_between_frames_reads_unfinished_and_completes(tmp_path, kill):
    """§6 R2: the host process is killed with SIGKILL, on the effect-path fixture. After each restart the card and
    ``state`` read unfinished at once; ``original.bin`` exists once, with the output's bytes; one job completes to
    the twin's state; and exactly one result names the original."""
    host = ScratchHost(tmp_path)
    try:
        state, twin, original, held = crash_between_frames(host, tmp_path, KILLS.index(kill), {})
        sid, run = state['host_uuid'], Path(state['run_dir'])
        if kill == KILLS[0]:
            # The first frame wrote reconciled false in the transaction that committed its rows (the frame carried
            # it: not only reconstruction's seed).
            assert held['frames'][0]['reconciled'] is False, held
        client = host.start(**{HOLD_AFTER: '0'})  # the successor: adopts the peer over channels
        current, body = after_restart(host, client, tmp_path, state)
        reads_unfinished(current, body, tmp_path, sid)
        assert len(list((run / 'results').glob('*/original.bin'))) == 1
        host.release()
        completed_to_the_twin(tmp_path, client, state, twin, original)
    finally:
        host.dispose()


@on_scratch
@pytest.mark.parametrize('kill', KILLS)
def test_a_crash_between_frames_fails_without_the_reconciled_write(tmp_path, kill):
    """The ``reconciled`` writes switched off everywhere on this path (the worker's observation and first frame, a
    boundary's observation, reconstruction). After the restart the card reads the delivery as observed: complete on
    stale delivery once the original's frame landed; in the other run still incomplete, for the unresolved call the
    job was about to complete. So "reads unfinished at once" fails."""
    env = {**worker_patch_env(tmp_path, without_reconciled_writes), NO_RECONCILED: '1'}
    host = ScratchHost(tmp_path)
    try:
        state, twin, original, held = crash_between_frames(host, tmp_path, KILLS.index(kill), env)
        sid = state['host_uuid']
        client = host.start(**{**env, HOLD_AFTER: '0'})
        current, body = after_restart(host, client, tmp_path, state)
        for delivery in (current['delivery'], body['delivery']):
            assert delivery['observation_pending'] is False, delivery  # the protection removed
        assert stored(tmp_path, sid, 'source', 1)['reconciled'] is not False
        if kill == KILLS[0]:
            assert current['delivery']['complete'] is True, current['delivery']  # complete on stale delivery
        with pytest.raises(AssertionError):
            reads_unfinished(current, body, tmp_path, sid)
    finally:
        host.dispose()


# A crash between the observation frame and the closing frame, with the CHECKPOINT fixture.

def checkpoint_state(host, base):
    """§6 R2's CHECKPOINT fixture on a real scratch host: 300 retained results and, after the last boundary, a
    CHECKPOINT, a model row of another model, 400 rows and a last model row: three observation pages. The first host
    departs (warm). Answers ``(state, step)``, the index of the first later row."""
    client, state = launched(host, base)
    fx = over(base, state['host_uuid'])
    try:
        step = len(transcript_rows(fx))
        for i in range(300):  # a pending transition on every result
            fx.result(f'r{i:05d}', completion_cursor=i)
        append_rows(fx, [row(step, 'CHECKPOINT', 'SYSTEM', 'checkpoint'), model(step + 1, model='another-model')] +
                    [row(step + 2 + i) for i in range(400)] + [model(step + 402)])
    finally:
        fx.close()
    host.depart()
    return state, step


def sigkill_after_observation(host, base, env):
    """The successor of a warm departure runs the CHECKPOINT fixture's first job and is killed with SIGKILL after its
    observation frame (199 rows and their parse state) and before the closing frame. Answers the marker of the hold."""
    host.start(**{**env, HOLD_AFTER: '1'})
    held = host.held(1, 'the observation frame')
    host.kill()
    return held


def drive(host, client, base, sid):
    """Release each of a successor's held jobs, one at a time, until the source reads complete."""
    holds = 0
    while not source_complete(base, sid):
        holds += 1
        assert holds <= 6, 'the later pages did not complete'
        host.held(holds, "the successor's next job")
        host.release()
        until(lambda: observer(client)['running'] is None, what='the released job')


def later_pages_carry_the_raised_epoch(base, client, state, step, twin):
    """The positive's checks after the successor's jobs: the later page's rows carry the raised epoch; the record's
    and the source's ``context_epoch`` agree; ``native_model_mismatch`` and the context report equal the twin's."""
    sid = state['host_uuid']
    later = [entry for entry in native_rows(base, sid) if entry['normalized']['step_index'] > step + 198]
    assert later and all(entry['context_epoch'] == 1 for entry in later), 'a later row lost the raised epoch'
    record, source = stored(base, sid, 'execution'), stored(base, sid, 'source', 1)
    assert record['context_epoch'] == source['context_epoch'] == 1
    assert record.get('native_model_mismatch') == twin.keys['native_model_mismatch']
    assert context_facts(current_state(client, state['execution_id'])['context']) == twin.context


@on_scratch
def test_a_checkpoint_survives_a_sigkill_between_its_frames(tmp_path):
    """§6 R2, the SIGKILL run: after the observation frame of a CHECKPOINT and before the closing frame the host is
    killed with SIGKILL. The successor adopts the peer; the next observation parses the later page. Its rows carry
    the raised epoch; the record's and the source's ``context_epoch`` agree; ``native_model_mismatch`` and the context
    report equal the twin's."""
    host = ScratchHost(tmp_path)
    try:
        state, step = checkpoint_state(host, tmp_path)
        sid = state['host_uuid']
        twin = twin_of(tmp_path, sid)
        held = sigkill_after_observation(host, tmp_path, {})
        assert [(f['units'], f['reconciled']) for f in held['frames']] == [(['observation'], False)], held
        assert stored(tmp_path, sid, 'source', 1)['reconciled'] is False  # unfinished, across the crash
        client = host.start(**{HOLD_AFTER: '0'})  # the successor: adopts the peer; every job waits for its release
        drive(host, client, tmp_path, sid)
        later_pages_carry_the_raised_epoch(tmp_path, client, state, step, twin)
        health = observer(client)
        assert health['void'] == 0 and health['applied'] == 2, health  # the two later pages, one job each
    finally:
        host.dispose()


@on_scratch
def test_a_checkpoint_survives_a_sigkill_between_its_frames_fails_without_its_record_keys(tmp_path):
    """The record keys taken out of the observation unit (the worker's): after the crash the record is behind its
    rows, the successor's observation starts from the old epoch, and the later page's rows carry it: the epoch fell
    back, and the test's own check fails."""
    host = ScratchHost(tmp_path)
    try:
        state, step = checkpoint_state(host, tmp_path)
        sid = state['host_uuid']
        env = worker_patch_env(tmp_path, without_record_keys)
        sigkill_after_observation(host, tmp_path, env)
        record = stored(tmp_path, sid, 'execution')
        source = stored(tmp_path, sid, 'source', 1)
        assert record['context_epoch'] == 0 and source['context_epoch'] == 1  # the protection removed: the record behind its rows
        client = host.start(**{**env, HOLD_AFTER: '0'})
        drive(host, client, tmp_path, sid)
        later = [entry for entry in native_rows(tmp_path, sid) if entry['normalized']['step_index'] > step + 198]
        assert later and any(entry['context_epoch'] == 0 for entry in later)  # the epoch fell back
        assert stored(tmp_path, sid, 'execution')['context_epoch'] == 0
        with pytest.raises(AssertionError):
            later_pages_carry_the_raised_epoch(tmp_path, client, state, step, twin_of(tmp_path, sid))
    finally:
        host.dispose()


def test_a_resumed_generation_seeds_the_observer_and_reconciles_work_without_input(tmp_path):
    """P1 R7 input C (DECISION [ap:MR7K3Q]): successful setup arms the owner observer so a resumed generation
    with a retained transcript reference runs an initial observer job without a new input or replay."""
    from test_agy_lifecycle import LifecycleHarness
    from test_agy_runtime import until

    async def scenario():
        rig = LifecycleHarness(tmp_path)
        await rig.start()
        try:
            _, s1 = await rig.launch()
            eid = s1.record['execution_id']
            mid1 = str(uuid.uuid4())
            await rig.client.acall('antigravity', operation='send', execution_id=eid, generation=1,
                                   message_uuid=mid1, original='gen1 turn', submitted='gen1 turn')
            await until(lambda: (rig.host.store.agy_get('receipt', s1.sid, mid1) or {}).get('completed'))
            assert s1.last_hook_reference is not None
            closed1 = await rig.client.acall('antigravity', operation='close', execution_id=eid, only_if_idle=True)
            assert closed1['closed'] is True

            await until(lambda: rig.host.antigravity.observer.job is None)
            outcomes = rig.host.antigravity.observer.outcomes
            before_completed = outcomes.get('applied', 0) + outcomes.get('nothing', 0)

            resumed = await rig.client.acall('antigravity', operation='resume', execution_id=eid)
            assert resumed['generation'] == 2
            s2 = rig.host.antigravity.sessions[s1.sid]
            await s2.ready.wait()
            assert s2.last_hook_reference is not None

            await until(lambda: (
                (watch := rig.host.antigravity.watches.get(s1.sid)) is not None
                and watch.generation == 2
                and watch.unobserved is False
                and watch.baseline is not None
                and outcomes.get('applied', 0) + outcomes.get('nothing', 0) > before_completed
            ))
            watch = rig.host.antigravity.watches[s1.sid]
            assert watch.failures == 0
            assert s2.record.get('last_input_uuid') == mid1
            assert not any(r.get('generation') == 2 for r in rig.host.store.agy_records('receipt', s1.sid))
        finally:
            await rig.finish()
            link = rig.host.antigravity.observer.link
            if link is not None:
                rig.host.antigravity.observer.link = None
                await link.stop()
    run(scenario())


if __name__ == '__main__' and len(sys.argv) == 3 and sys.argv[1] == '--host':
    host_main(Path(sys.argv[2]))
