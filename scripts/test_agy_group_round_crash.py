"""Part 1 R5 ([ap:NQ6Z23] §6 R5), the crash proof: a real scratch host process under group sync, with a fake Neon ACP
peer on channels (``test_agy_warm_adoption``'s), and the group round's fsync held back by a test hook.

- **Held:** with the round held (SIGUSR2, the Syncer's own ``hold``), a ``send`` through the real dispatch path writes
  no prompt frame and a ``receipt`` read answers nothing; once the round completes both answer and the frame follows.
- **Crash:** with group sync frozen at a completed cycle (SIGUSR1: the imitated machine goes down, as line R2's crash
  proof does) a second ``send`` is in flight; the host and the peer are killed with SIGKILL, the log and the raw files
  are cut back to the Syncer's durable lengths, and a successor starts on the same root. No receipt that any reader
  saw as accepted is missing.

Without the acceptance fence the held ``receipt`` read answers early, and the test fails. Slow and opt-in: it starts
real host processes. ``OC_AGY_GROUP_ROUND_CRASH_TEST=1`` runs it."""
import asyncio
import json
import os
from pathlib import Path
import signal
import sqlite3
import subprocess
import sys
import threading
import time
import uuid

import pytest

from claude_headless import syncer
from claude_headless.client import Client, HostError
from test_agy_warm_adoption import WarmHarness

pytestmark = [pytest.mark.slow, pytest.mark.skipif(
    not os.environ.get('OC_AGY_GROUP_ROUND_CRASH_TEST'),
    reason='starts real scratch host processes; opt in with OC_AGY_GROUP_ROUND_CRASH_TEST=1')]


def wait(predicate, seconds=30, what='the scratch host'):
    deadline = time.monotonic() + seconds
    while not predicate():
        assert time.monotonic() < deadline, f'{what} did not reach its fixture boundary'
        time.sleep(.02)


class ScratchHost:
    """One scratch host process on ``base`` (its state root ``base/host``, its socket ``base/host.sock``)."""

    def __init__(self, base):
        self.base, self.process, self.starts = base, None, 0

    def start(self, **env):
        log = (self.base / f'host-{self.starts}.log').open('wb')
        self.starts += 1
        clean = {name: value for name, value in os.environ.items()
                 if not name.startswith(('CLAUDE', 'CC_CONTEXT_', 'AGY_CONTEXT_'))}
        self.process = subprocess.Popen([sys.executable, '-B', __file__, '--host', str(self.base)], stdout=log,
                                        stderr=log, env={**clean, 'CLAUDE_HOST_SYNC': 'group', **env},
                                        start_new_session=True)
        log.close()
        client = Client(self.base / 'host.sock')

        def ready():
            assert self.process.poll() is None, (self.base / f'host-{self.starts - 1}.log').read_text()[-3000:]
            try:
                return client.call('health')['host_pid'] == self.process.pid
            except (OSError, HostError):
                return False
        wait(ready, 60)
        return client

    def signal(self, number, marker):
        marker = self.base / marker
        marker.unlink(missing_ok=True)
        self.process.send_signal(number)
        wait(marker.exists, 30, 'the held round')
        return json.loads(marker.read_text())


class Call(threading.Thread):
    """One host call in its own thread, so the test sees whether it has answered."""

    def __init__(self, base, *args, **params):
        super().__init__(daemon=True)
        self.base, self.args, self.params, self.answer, self.error = base, args, params, None, None
        self.start()

    def run(self):
        try:
            self.answer = Client(self.base / 'host.sock').call(*self.args, **self.params)
        except Exception as error:  # a killed host's connection ends here
            self.error = error


def stored_receipt(base, sid, mid):
    """The committed (not necessarily synced) receipt row, read-only, the connection closed again at once."""
    db = sqlite3.connect(f"file:{base / 'host' / 'host.sqlite3'}?mode=ro", uri=True)
    try:
        row = db.execute("SELECT body FROM agy_records WHERE kind='receipt' AND host_uuid=? AND record_key=?",
                         (sid, mid)).fetchone()
    finally:
        db.close()
    return None if row is None else json.loads(row[0])


def prompts(run_dir, text):
    path = Path(run_dir) / 'stdin.bin'
    frames = [json.loads(line) for line in path.read_bytes().splitlines()] if path.exists() else []
    return [frame for frame in frames if frame.get('method') == 'session/prompt'
            and frame['params']['prompt'][0]['text'] == text]


def test_a_held_round_holds_the_send_and_its_receipt_and_a_crash_loses_no_accepted_receipt(tmp_path):
    base = tmp_path
    (base / 'continue').write_text('the channel peer answers at once')
    host = ScratchHost(base)
    seen_accepted, peer = set(), None
    try:
        client = host.start()
        record = client.call('antigravity', operation='launch', host_uuid=str(uuid.uuid4()), model='gemini-4-neon',
                             effort='xhigh', system_prompt='whole fixture append', doctrine_source=__file__,
                             agent='quick-neon-xhigh', program='[ap:OFFLINE]', socket='[ap:OFFLINE]', parent=None,
                             labels={})
        eid, sid = record['execution_id'], record['host_uuid']
        wait(lambda: client.call('antigravity', operation='state', execution_id=eid)['ready'])
        state = client.call('antigravity', operation='state', execution_id=eid)
        peer, run_dir = state['pid'], state['run_dir']
        assert state['channels'] == 1

        def send(text):
            mid = str(uuid.uuid4())
            return mid, Call(base, 'antigravity', operation='send', execution_id=eid, generation=1,
                             message_uuid=mid, original=text, submitted=text)

        def accepted(read):
            if read.answer and read.answer.get('accepted'):
                seen_accepted.add(read.answer['message_uuid'])
                return True
            return False

        # An ordinary turn first: every retained file exists, its receipt read accepted.
        mid0, sending = send('first ordinary turn')
        sending.join(30)
        assert sending.answer['accepted'], sending.error
        wait(lambda: (client.call('antigravity', operation='receipt', execution_id=eid,
                                  message_uuid=mid0) or {}).get('completed'))
        read0 =Call(base, 'antigravity', operation='receipt', execution_id=eid, message_uuid=mid0)
        read0.join(30)
        assert accepted(read0)

        # The round held: the send writes no prompt frame and its receipt read answers nothing until it completes.
        host.signal(signal.SIGUSR2, 'held')
        mid1, sending = send('held round turn')
        wait(lambda: stored_receipt(base, sid, mid1) is not None, 10, 'the receipt commit')
        reading = Call(base, 'antigravity', operation='receipt', execution_id=eid, message_uuid=mid1)
        time.sleep(1.0)
        early = accepted(reading)
        assert not early, 'a receipt read answered accepted before the round covering it completed'
        assert sending.answer is None and sending.error is None and reading.answer is None
        assert prompts(run_dir, 'held round turn') == []
        host.signal(signal.SIGUSR2, 'released')
        sending.join(30)
        reading.join(30)
        assert sending.answer['accepted'] and accepted(reading)
        wait(lambda: prompts(run_dir, 'held round turn'), 30, 'the prompt frame')
        wait(lambda: (client.call('antigravity', operation='receipt', execution_id=eid,
                                  message_uuid=mid1) or {}).get('completed'))

        # The imitated machine crash: group sync frozen at a completed cycle, a send in flight, everything killed.
        frozen = host.signal(signal.SIGUSR1, 'durable.json')
        mid2, sending = send('frozen round turn')
        wait(lambda: stored_receipt(base, sid, mid2) is not None, 10, 'the receipt commit')
        reading = Call(base, 'antigravity', operation='receipt', execution_id=eid, message_uuid=mid2)
        time.sleep(1.0)  # well inside the Syncer's 5 s stall limit: it never falls back while frozen
        accepted(reading)
        assert sending.answer is None and reading.answer is None
        assert prompts(run_dir, 'frozen round turn') == []
        host.process.kill()
        host.process.wait(30)
        os.kill(peer, signal.SIGKILL)
        peer = None
        seen = set(seen_accepted)
        durable, root = frozen['durable'], base / 'host'
        for path in (root / 'antigravity').glob('*/generation-*/*.bin'):
            length = durable.get(str(path.relative_to(root)), 0)
            if path.stat().st_size > length:
                os.truncate(path, length)
        wal = root / 'host.sqlite3-wal'
        os.truncate(wal, min(wal.stat().st_size, durable['host.sqlite3-wal']))
        (root / 'host.sqlite3-shm').unlink(missing_ok=True)

        client = host.start(R2_FAKE_BOOT='imitated-reboot')
        db = sqlite3.connect(f"file:{root / 'host.sqlite3'}?mode=ro", uri=True)
        try:
            assert db.execute('PRAGMA quick_check').fetchone()[0] == 'ok'
        finally:
            db.close()
        assert {mid0, mid1} <= seen and mid2 not in seen, seen
        for mid in seen:  # no receipt any reader saw as accepted is missing
            receipt = client.call('antigravity', operation='receipt', execution_id=eid, message_uuid=mid)
            assert receipt is not None and receipt['accepted'], mid
        assert prompts(run_dir, 'frozen round turn') == []  # nothing was written for an input no round covered
    finally:
        if peer is not None:
            try:
                os.kill(peer, signal.SIGKILL)
            except ProcessLookupError:
                pass
        if host.process is not None and host.process.poll() is None:
            host.process.kill()
            host.process.wait(30)


def host_main(base):
    """The scratch host: ``test_agy_warm_adoption``'s channel peer, group sync from ``CLAUDE_HOST_SYNC``. SIGUSR2
    holds the group round (the Syncer's own test hook) or releases it; SIGUSR1 freezes it at a completed cycle and
    writes the durable lengths beside the state root, for the imitated machine crash (line R2's ``host_main``)."""
    if os.environ.get('R2_FAKE_BOOT'):
        syncer._boot_id = lambda: os.environ['R2_FAKE_BOOT']
    fixture = WarmHarness(base)
    host = fixture.host

    def toggle():
        sync = host.syncer
        if sync.hold.is_set():
            sync.hold.clear()
            (base / 'released').write_text(json.dumps({'durable_seq': sync.durable_seq}))
            return
        with sync.lock:
            sync.hold.set()
        while sync.in_cycle:
            time.sleep(.001)
        (base / 'held').write_text(json.dumps({'durable_seq': sync.durable_seq}))

    def freeze():
        sync = host.syncer
        with sync.lock:
            sync.hold.set()
        sync.checkpoint_lock.acquire()
        while sync.in_cycle:
            time.sleep(.001)
        sync._inline = lambda site, needs=(): None  # the imitated machine is down: an inline sync is inert
        (base / 'durable.json').write_text(json.dumps({'durable': sync._durable(), 'durable_seq': sync.durable_seq,
                                                        'commit_seq': host.store.commit_seq}))

    async def serve():
        loop = asyncio.get_running_loop()
        loop.add_signal_handler(signal.SIGUSR2, toggle)
        loop.add_signal_handler(signal.SIGUSR1, freeze)
        await host.serve()
    asyncio.run(serve())


if __name__ == '__main__' and len(sys.argv) == 3 and sys.argv[1] == '--host':
    host_main(Path(sys.argv[2]))
