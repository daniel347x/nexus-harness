"""Part 1 R5 ([ap:NQ6Z23] §6 R5): Neon writes in the group round.

Every Neon write commits deferred (``Store.agy_put``'s own batch and every outer batch the Neon code opens); the
retained raw files (``hooks.bin``, ``stdin.bin``, the transcript capture, a pipe's ``stdout.bin``/``stderr.bin``, a
channel file read up to an offset commit) take the store's raw path and the Syncer's raw hook; the files Delivery
retains take the Syncer's group file variants. Every effect waits at ``Syncer.durable`` before it acts, and an answer
that reports an admission waits for the round covering it (``syncer.unsynced_acceptance('antigravity', …)``).

Offline: the fake ACP peer of ``test_agy_runtime`` (pipes) and ``test_agy_warm_adoption`` (channels), the U2 fixture,
and the real production Store and Syncer under group mode. The slow crash proof on a real scratch host is
``test_agy_group_round_crash.py``."""
import asyncio
import json
import os
from pathlib import Path
import threading
import traceback
import uuid

import pytest

from claude_headless import syncer
from claude_headless.store import Store
from test_agy_context import model_row
from test_agy_delivery import post
from test_agy_runtime import Harness, observation_owner, observe_then_read, until  # noqa: F401  (the U2 fixture)
from test_agy_warm_adoption import WarmHarness

NEON = ('antigravity.py', 'agy_')


def neon_site(site):
    """A Syncer inline-sync site (``_site()``: ``module.qualname < module.qualname``) in the Neon code."""
    return any(part.strip().startswith(('antigravity.', 'agy_')) for part in site.split('<'))


class LoopFsyncs:
    """Every ``os.fsync`` the calling (loop) thread makes, with the frames that asked for it; the Syncer's thread syncs
    for the group round and is not counted."""

    def __init__(self, monkeypatch):
        self.calls, self.thread, real = [], threading.get_ident(), os.fsync

        def fsync(fd):
            if threading.get_ident() == self.thread:
                self.calls.append([f'{Path(frame.filename).name}:{frame.name}'
                                   for frame in traceback.extract_stack()[:-1]])
            return real(fd)
        monkeypatch.setattr(os, 'fsync', fsync)

    def neon(self):
        return [stack[-6:] for stack in self.calls if any(entry.startswith(NEON) for entry in stack)]


class GroupFiles:
    """The Syncer's group file variants as a double: made with no sync, handed to the round (here: recorded)."""

    def __init__(self):
        self.made = []

    def private_dir(self, path):
        path = Path(path)
        path.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.made.append(path)
        return path

    def private_file(self, path, data):
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, 'wb') as handle:
            handle.write(data)
        self.made.append(Path(path))


def test_u2_neon_writes_sync_nothing_inline(observation_owner, monkeypatch, tmp_path):
    """Under group mode the U2 store double records zero inline syncs for Neon writes. A native boundary's whole
    sequence over new evidence (rows, the capture append, a retained Workflowy original, receipts, the card publication)
    and the hook's raw retention: every commit asks for a deferred sync, every retained file goes to the raw hook or
    the group file variants, and no fsync runs on this thread. (A raw file's directory entry is synced once, at its
    first append, as Claude's raw files are: the session's first hook made ``hooks.bin``.)"""
    owner = observation_owner
    runtime, store, record, session = owner.runtime, owner.runtime.store, owner.record, owner.session
    store.append_raw(Path(record['run_dir']) / 'hooks.bin', 'hooks', b'{"hookEventName": "SessionStart"}\n')
    syncs, raw, files = [], [], GroupFiles()
    monkeypatch.setattr(store, 'sync_hook', syncs.append)
    monkeypatch.setattr(store, 'raw_hook', lambda path, stream: raw.append((Path(path).name, stream)) or True)
    monkeypatch.setattr(store, 'group_files', files)
    fsyncs = LoopFsyncs(monkeypatch)

    # New native evidence after the last boundary, a new Workflowy result, and the hook's raw line.
    step = len(owner.path.read_bytes().splitlines())
    with owner.path.open('ab') as transcript:  # appended: the committed prefix stays byte for byte
        transcript.write((json.dumps(model_row(step, content='more fixture work')) + '\n').encode())
    session.delivery.retain(post(tmp_path, record, b'a second required source', call='call bravo', step=step), step)
    store.append_raw(Path(record['run_dir']) / 'hooks.bin', 'hooks', b'{"hookEventName": "Stop"}\n')
    store.agy_event(record['host_uuid'], 1, 'native hook', {'event': 'Stop'})
    state = observe_then_read(runtime, session)

    assert state['execution_id'] == record['execution_id']
    assert syncs and all(syncs), syncs  # every Neon commit deferred: zero inline
    assert ('transcript-1.bin', 'transcript') in raw and ('hooks.bin', 'hooks') in raw, raw
    assert any(path.name == 'original.bin' for path in files.made), files.made  # the retained original, made deferred
    assert fsyncs.calls == [], ' | '.join(' < '.join(reversed(stack[-5:])) for stack in fsyncs.calls)


def stdin_prompts(run_dir):
    path = Path(run_dir) / 'stdin.bin'
    return [json.loads(line) for line in path.read_bytes().splitlines()
            if json.loads(line).get('method') == 'session/prompt'] if path.exists() else []


async def hold(owner):
    """The group round held back (the Syncer's own test hook): no cycle begins, so no deferred commit is synced."""
    with owner.lock:
        owner.hold.set()
    await until(lambda: not owner.in_cycle)


def test_send_waits_for_its_round_before_its_prompt_frame(tmp_path):
    """``send``'s call order under group mode: the input receipt commits (deferred), then ``durable()``, then the
    prompt frame is written. While the round is held, the send has written no prompt frame and a ``receipt`` read
    answers nothing; once it completes, both answer and the frame follows."""
    previous = syncer.start_override('group')

    async def scenario():
        rig = Harness(tmp_path)
        await rig.start()
        owner, store = rig.host.syncer, rig.host.store
        try:
            assert isinstance(owner, syncer.Syncer) and owner.state == 'running'
            _, native = await rig.launch()
            assert native.record.get('setup_complete'), native.record.get('terminal_error')
            order = []
            real_hook, real_durable, real_append, real_put = (
                store.sync_hook, owner.durable, store.append_raw, store.agy_put)

            def hook(deferred):
                order.append(('commit', deferred))
                return real_hook(deferred)

            async def durable(*args, **kwargs):
                order.append(('durable',))
                answer = await real_durable(*args, **kwargs)
                order.append(('durable done',))
                return answer

            def append_raw(path, stream, data):
                if Path(path).name == 'stdin.bin' and b'session/prompt' in data:
                    order.append(('prompt frame',))
                return real_append(path, stream, data)

            def put(kind, sid, body, key=''):
                if kind == 'receipt' and body.get('status') == 'accepted':
                    order.append(('receipt',))
                return real_put(kind, sid, body, key)
            store.sync_hook, owner.durable, store.append_raw, store.agy_put = hook, durable, append_raw, put

            eid, mid = native.record['execution_id'], str(uuid.uuid4())
            await hold(owner)
            sending = asyncio.create_task(rig.client.acall(
                'antigravity', operation='send', execution_id=eid, generation=1, message_uuid=mid,
                original='group round fixture', submitted='group round fixture'))
            await until(lambda: store.agy_get('receipt', native.sid, mid) is not None)
            reading = asyncio.create_task(rig.client.acall(
                'antigravity', operation='receipt', execution_id=eid, message_uuid=mid))
            await asyncio.sleep(.4)
            assert not sending.done() and not reading.done()
            assert ('prompt frame',) not in order and stdin_prompts(native.record['run_dir']) == []
            owner.hold.clear()
            receipt, read = await sending, await reading
            assert receipt['accepted'] and read['message_uuid'] == mid and read['accepted']
            await until(lambda: ('prompt frame',) in order)
            at = order.index(('receipt',))
            commit = next(i for i in range(at, len(order)) if order[i][0] == 'commit')
            assert order[commit] == ('commit', True), order[at:]
            waited = order.index(('durable',), commit)
            done = order.index(('durable done',), waited)
            assert at < commit < waited < done < order.index(('prompt frame',)), order
            await until(lambda: store.agy_get('receipt', native.sid, mid).get('completed'))
            assert len(stdin_prompts(native.record['run_dir'])) == 1
        finally:
            owner.hold.clear()
            await rig.finish()

    try:
        asyncio.run(scenario())
    finally:
        syncer.start_override(previous)


def test_launch_and_close_wait_for_their_round(tmp_path):
    """The launch facts are on disk before the spawn, and the closing record before ACP ``session/close``: with the
    round held, a launch registers and spawns nothing, and a close writes no ``session/close`` frame."""
    previous = syncer.start_override('group')

    async def scenario():
        rig = Harness(tmp_path)
        await rig.start()
        owner = rig.host.syncer
        try:
            await hold(owner)
            launching = asyncio.create_task(rig.launch())
            await until(lambda: rig.host.antigravity.sessions)
            session = next(iter(rig.host.antigravity.sessions.values()))
            await asyncio.sleep(.4)
            assert session.process is None and not launching.done()  # no spawn before its facts' round
            owner.hold.clear()
            _, native = await launching
            assert native.record.get('setup_complete'), native.record.get('terminal_error')
            # This proof is about the durability boundary, not an unresolved pre-first-turn close gate.
            mid = str(uuid.uuid4())
            await rig.client.acall('antigravity', operation='send', execution_id=native.record['execution_id'],
                                   generation=1, message_uuid=mid, original='fixture input', submitted='fixture input',
                                   only_if_idle=True)
            await until(lambda: rig.host.store.agy_get('receipt', native.sid, mid).get('completed'))

            def closes():
                path = Path(native.record['run_dir']) / 'stdin.bin'
                return [line for line in path.read_bytes().splitlines() if b'session/close' in line]
            await hold(owner)
            closing = asyncio.create_task(rig.client.acall(
                'antigravity', operation='close', execution_id=native.record['execution_id'], only_if_idle=True))
            await until(lambda: native.record.get('state') == 'closing')
            await asyncio.sleep(.4)
            assert closes() == [] and not closing.done()
            owner.hold.clear()
            answer = await closing
            assert answer['closed'] and len(closes()) == 1
        finally:
            owner.hold.clear()
            await rig.finish()

    try:
        asyncio.run(scenario())
    finally:
        syncer.start_override(previous)


@pytest.mark.parametrize('transport', ['pipes', 'channels'])
def test_no_neon_inline_sync_site_and_no_neon_fsync_on_the_loop(tmp_path, monkeypatch, transport):
    """A whole turn under group mode (hooks, frames, the prompt response, the observation): ``health.sync``'s inline
    sites name no Neon code, and once the session's files exist a second turn makes no fsync on the loop's thread
    from Neon code: the output readers' offset commits and their raw files (a pipe's ``stdout.bin``, a channel file)
    go to the round."""
    previous = syncer.start_override('group')

    async def scenario():
        rig = Harness(tmp_path) if transport == 'pipes' else WarmHarness(tmp_path)
        (tmp_path / 'continue').write_text('the channel peer answers at once')
        await rig.start()
        owner, store = rig.host.syncer, rig.host.store
        try:
            _, native = await rig.launch()
            assert native.record.get('setup_complete'), native.record.get('terminal_error')
            assert native.record.get('transport') == transport
            eid = native.record['execution_id']

            async def turn(text):
                mid = str(uuid.uuid4())
                await rig.client.acall('antigravity', operation='send', execution_id=eid, generation=1,
                                       message_uuid=mid, original=text, submitted=text)
                await until(lambda: store.agy_get('receipt', native.sid, mid).get('completed'))
            await turn('first group turn')
            raw = []
            real_raw = store.raw_hook
            store.raw_hook = lambda path, stream: raw.append(Path(path).name) or real_raw(path, stream)
            fsyncs = LoopFsyncs(monkeypatch)
            await turn('second group turn')
            await native.durable()
            assert fsyncs.neon() == [], fsyncs.neon()[:3]
            assert {'stdout.bin', 'stdin.bin', 'hooks.bin'} <= set(raw), sorted(set(raw))
            sites = owner.health()['inline_syncs']['by_site']
            assert not [site for site in sites if neon_site(site)], sites
        finally:
            await rig.finish()

    try:
        asyncio.run(scenario())
    finally:
        syncer.start_override(previous)


def test_the_acceptance_fence_names_every_neon_answer_that_reports_an_admission(tmp_path):
    """``unsynced_acceptance('antigravity', answer, operation)``: a receipt or a duplicate send's stored receipt
    while ``written`` is false; ``state``, ``card``, ``changes``, ``select`` and ``list`` while any row carries a
    pending input. The Reader's fence takes the operation, inside a group run's snapshot."""
    rule = syncer.unsynced_acceptance
    assert rule('antigravity', {'message_uuid': 'm', 'written': False}, 'receipt')
    assert not rule('antigravity', {'message_uuid': 'm', 'written': True}, 'receipt')
    assert not rule('antigravity', None, 'receipt')
    assert rule('antigravity', {'message_uuid': 'm', 'written': False}, 'send')
    assert rule('antigravity', {'pending_message_uuids': ['m']}, 'state')
    assert not rule('antigravity', {'pending_message_uuids': []}, 'state') and not rule('antigravity', None, 'state')
    assert rule('antigravity', {'card': {'pending_inputs': ['m']}}, 'card')
    assert not rule('antigravity', {'card': None, 'card_pending': True}, 'card')
    for operation in ('changes', 'select'):
        assert rule('antigravity', {'rows': [{'pending_inputs': []}, {'pending_inputs': ['m']}]}, operation)
        assert not rule('antigravity', {'rows': [{'pending_inputs': []}]}, operation)
    assert rule('antigravity', [{'pending_message_uuids': []}, {'pending_message_uuids': ['m']}], 'list')
    assert rule('antigravity', {'rows': [{'pending_message_uuids': ['m']}], 'has_more': False}, 'list')
    assert not rule('antigravity', [{'pending_message_uuids': []}], 'list')
    for operation in ('inputs', 'turn_reply', 'context', 'resolve', None):
        assert not rule('antigravity', {'pending_message_uuids': ['m'], 'written': False}, operation)
    # Claude's rules are unchanged by the operation argument.
    assert rule('receipt', {'written': False}) and not rule('receipt', {'written': True})
    assert rule('control_receipt', {'status': 'pending'}) and not rule('state', {'pending_message_uuids': ['m']})

    store = Store(tmp_path / 'store')
    try:
        unwritten = {'message_uuid': 'm', 'written': False}
        assert syncer.reader_fence(store, 'antigravity', unwritten, 'receipt') is None  # inline: nothing to fence
        store.db.execute('INSERT INTO meta VALUES (?,?)', (syncer.RUN_KEY, json.dumps({'boot_id': 'fixture'})))
        store.db.commit()
        assert syncer.reader_fence(store, 'antigravity', unwritten, 'receipt') is not None
        assert syncer.reader_fence(store, 'antigravity', {**unwritten, 'written': True}, 'receipt') is None
        assert syncer.reader_fence(store, 'antigravity', {'pending_message_uuids': ['m']}, 'state') is not None
        assert syncer.reader_fence(store, 'antigravity', unwritten, 'inputs') is None
    finally:
        store.db.close()
