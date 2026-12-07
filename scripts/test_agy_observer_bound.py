"""P1 [ap:NQ6Z23] rev 12, §5.6 and §6 R2: the owner-side observer's bounds and protections.

Every job here runs in the real worker process (``agy_observer_worker``) over a real ``Store``; the host side is a
``Runtime`` with real ``Native`` session objects and no native frontend. A *twin* is the same fixture with
``reconcile_owned`` run synchronously on the same snapshot, then restored, so the observer's result is compared with
the synchronous sequence's on identical bytes.
"""
import asyncio
import builtins
import copy
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import sqlite3
import sys
import threading
import time
from types import SimpleNamespace
import uuid

import pytest

from claude_headless import agy_context, agy_shadow, antigravity
from claude_headless.agy_context import MORE_TO_OBSERVE, Transcript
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


def worker_patch(tmp_path, monkeypatch, code):
    """Patch the worker process (another interpreter) through a sitecustomize on its path."""
    folder = tmp_path / 'worker-patch'
    folder.mkdir()
    (folder / 'sitecustomize.py').write_text(code)
    monkeypatch.setenv('PYTHONPATH', str(folder) + os.pathsep + os.environ.get('PYTHONPATH', ''))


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
            **(record_extra or {})}
        self.store = Store(tmp_path / 'host')
        self.store.agy_put('execution', self.sid, self.record)
        self.open()

    # The host side: a Runtime whose session is a real Native object without a frontend.
    def open(self, watches=None):
        self.host = SimpleNamespace(store=self.store, changed=asyncio.Event(), syncer=DeferredFiles(), warm={})
        self.runtime = Runtime(self.host)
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
    tail = line(row(n + 2, content='b' * (2 * 1024 * 1024)))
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
            self.puts_seen.extend(text for *_, text, _ in frame['puts'])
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
    assert found == ["claude_headless/store.py:self.db.execute('INSERT OR REPLACE INTO agy_records VALUES (?,?,?,?)', "
                     "(kind, host_uuid, key, text))"], found


def test_agy_put_encoded_writes_only_on_change_and_moves_versions(tmp_path):
    fx = Fixture(tmp_path)
    try:
        record = fx.store.agy_get('execution', fx.sid)
        text = json.dumps(record, ensure_ascii=False)
        version, rv = fx.store.agy_version(), fx.store.agy_records_version(fx.sid)
        fx.store.agy_put_encoded([('execution', fx.sid, '', text, ('[ap:PROG]', 'SOCK', None))])
        assert (fx.store.agy_version(), fx.store.agy_records_version(fx.sid)) == (version, rv)
        changed = json.dumps({**record, 'x': 1}, ensure_ascii=False)
        fx.store.agy_put_encoded([('execution', fx.sid, '', changed, ('[ap:PROG]', 'SOCK', None))])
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
    worker_patch(tmp_path, monkeypatch,
        'from claude_headless import agy_shadow\n'
        'original = agy_shadow.plan\n'
        'def without_keys(store, view, snapshot_record, **limits):\n'
        '    frames = original(store, view, snapshot_record, **limits)\n'
        '    if len(frames) > 1:\n'
        '        first = frames[0]\n'
        '        first["keys"] = []\n'
        '        stored = store.stored_text("execution", view.sid)\n'
        '        first["puts"] = [p for p in first["puts"] if p[0] != "execution"] + '
        '([("execution", view.sid, "", stored, None)] if stored else [])\n'
        '    return frames\n'
        'agy_shadow.plan = without_keys\n')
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
