"""The owner-side observer's one worker process ([ap:NQ6Z23] §5.6).

The host loop sends it one request at a time: a candidate execution, its transcript reference, its baseline, the
time-based dues that hold and, for a generation that has ended, its owner facts. The worker proves such an owner
gone or not first, then takes the transcript's ``stat`` and answers ``idle`` when the candidate is not due. Otherwise it opens a read-only snapshot of ``host.sqlite3``, reads the execution record and its
``records_version`` from that one commit, runs ``Runtime.reconcile_owned`` on a shadow view
(:mod:`claude_headless.agy_shadow`), and streams the changed records back as frames. The loop applies each frame in
one step, checked against ``records_version``; this process writes nothing.

One process, single-threaded: one job at a time is structural. The ``Runtime`` starts it, retires it by a kill when
a job stalls, and stops it. :class:`WorkerLink` is the loop's side of the pipe.

Wire: each message is ``>II`` (header length, payload length), a JSON header, then the payload bytes. A frame's
header names its puts, files, capture append and record keys with their byte lengths; the payload carries the bytes
in that order, so the loop decodes no body.
"""
from __future__ import annotations

import asyncio
import errno
import hashlib
import json
import os
from pathlib import Path
import select
import signal
import struct
import sys
import time

import service_env
from . import agy_control, host_enums

_PREFIX = struct.Struct('>II')
SCRIPTS = Path(__file__).resolve().parents[1]


def _fingerprint():
    """This process's code: a hash of the host package's sources as they were when this module was imported. The
    host computes it at its start and the worker at its own; a worker started after the checkout changed on disk
    would run other code than the host, so the host refuses it (``health.antigravity.observer.worker: stalled``)."""
    digest = hashlib.sha256()
    for path in sorted(Path(__file__).resolve().parent.glob('*.py')):
        digest.update(path.name.encode() + b'\0' + path.read_bytes())
    return digest.hexdigest()


CODE = _fingerprint()


def pack(header, payload=b''):
    raw = json.dumps(header, ensure_ascii=False, separators=(',', ':')).encode('utf-8')
    return _PREFIX.pack(len(raw), len(payload)) + raw + payload


def _read_exactly(fd, size):
    chunks, left = [], size
    while left:
        chunk = os.read(fd, left)
        if not chunk:
            return None
        chunks.append(chunk)
        left -= len(chunk)
    return b''.join(chunks)


def read_message(fd):
    """One message from a blocking descriptor, or None at end of file."""
    prefix = _read_exactly(fd, _PREFIX.size)
    if prefix is None:
        return None
    header_size, payload_size = _PREFIX.unpack(prefix)
    header = _read_exactly(fd, header_size)
    payload = _read_exactly(fd, payload_size) if payload_size else b''
    if header is None or payload is None:
        return None
    return json.loads(header), payload


def _write_all(fd, data):
    view = memoryview(data)
    while view:
        view = view[os.write(fd, view):]


def encode_frame(base, frame):
    """Carry worker-prepared typed columns and native byte facts without decoding bodies on apply."""
    parts, header = [], dict(base, type='frame')
    header['order'] = frame.get('order', [])
    raw = frame['raw']
    if raw is not None:
        path, offset, data = raw
        header['raw'] = [path, offset, len(data)]
        parts.append(data)
    else:
        header['raw'] = None
    header['files'] = []
    for path, data in frame['files']:
        header['files'].append([path, len(data)])
        parts.append(data)
    header['puts'] = []
    for entry in frame['puts']:
        if isinstance(entry, host_enums.AgyEncodedPut):
            kind, host_uuid, key, text, facts = entry.kind, entry.host_uuid, entry.key, entry.text, entry.facts
            cols = entry.cols
        else:
            kind, host_uuid, key, text, facts = entry
            item = agy_control.encode(kind, host_uuid, key, json.loads(text))
            text, facts, cols = item.text, item.facts, item.cols
        data = text.encode('utf-8')
        header['puts'].append([kind, host_uuid, key, len(data), list(facts) if facts is not None else None, cols])
        parts.append(data)
    header['keys'] = []
    for key, old, value in frame['keys']:
        header['keys'].append([key, old, None if value is None else len(value)])
        if value is not None:
            parts.append(value)
    header['units'] = frame['units']
    header['oversize'] = frame['oversize']
    return pack(header, b''.join(parts))


def decode_frame(header, payload):
    """Decode UTF-8 text and already prepared typed columns, without body JSON work."""
    view, at = memoryview(payload), 0

    def take(size):
        nonlocal at
        chunk = view[at:at + size]
        at += size
        return chunk

    raw = None
    if header.get('raw') is not None:
        path, offset, size = header['raw']
        raw = (path, offset, bytes(take(size)))
    files = [(path, bytes(take(size))) for path, size in header['files']]
    puts = [host_enums.AgyEncodedPut(kind, host_uuid, key, str(take(size), 'utf-8'),
                                   tuple(facts) if facts is not None else None, cols)
            for kind, host_uuid, key, size, facts, cols in header['puts']]
    keys = [(key, old, None if size is None else bytes(take(size))) for key, old, size in header['keys']]
    return {'raw': raw, 'files': files, 'puts': puts, 'keys': keys, 'order': header.get('order', [])}


def take_stat(path):
    """The transcript's (device, inode, size, mtime) or the errno name that stopped the stat."""
    try:
        value = os.stat(path)
    except OSError as error:
        return None, errno.errorcode.get(error.errno, str(error.errno))
    return [value.st_dev, value.st_ino, value.st_size, value.st_mtime_ns], None


def _reference(store, record):
    """The transcript reference: the one the loop sent (the session's last hook's), else the stored source's."""
    source = store.agy_get('source', record['host_uuid'], record['generation']) or {}
    if not source.get('path') or not source.get('artifact_root'):
        return None
    return {'conversationId': record.get('native_session_id'), 'transcriptPath': source['path'],
            'artifactDirectoryPath': source['artifact_root']}


def _facts(store, sid, generation):
    """The unfinished facts the loop keeps for its candidate check, from the job's final source and results."""
    source = store.agy_get('source', sid, generation) or {}
    results = store.agy_records('result', sid)
    return {'pending': bool(source.get('pending')), 'prefix_ok': source.get('prefix_ok'),
            'reconciled': source.get('reconciled'), 'reason': source.get('reason'),
            'continuity_lost': bool(source.get('continuity_lost')),
            'observation_pending': any(result.get('observation_pending') for result in results)}


def _sequence_owner(store):
    """``Runtime.reconcile_owned``'s owner in this process: the one sequence, no host and no live session."""
    from .antigravity import Runtime
    owner = Runtime.__new__(Runtime)  # no host, no live session: every effect goes through the view's store
    owner.host, owner.store, owner.builder, owner.sessions = None, None, None, {}
    return owner


def _unavailable(record, reason, transcript=None):
    """End a gone owner's obligation on ``record`` (§5.6, rev 13): ``observation_unavailable``, scoped to its
    generation (``Runtime._attach`` drops it for the next one; ``Runtime.reconstruct`` compares it)."""
    record['observation_unavailable'] = {'generation': record['generation'], 'reason': reason, 'at': time.time(),
                                         'transcript': transcript}


def _closing_only(record, reason, transcript=None):
    """The frame that ends the obligation with no run of the sequence (no reference, or the transcript absent): one
    closing unit holding the execution record with ``observation_unavailable``."""
    from .agy_shadow import _key_entries
    from .store import agy_execution_facts
    before = json.loads(json.dumps(record))
    _unavailable(record, reason, transcript)
    return {'puts': [('execution', record['host_uuid'], '', json.dumps(record, ensure_ascii=False),
                      agy_execution_facts(record))],
            'files': [], 'raw': None, 'keys': _key_entries(before, record), 'units': ['closing'], 'oversize': False}


def _birth_proved_never_turned(store, record):
    """Birth-proof rule B (P1 rev 13.2 §5.6): proved ready, never-turned generation with no transcript reference,
    clean/absent source, no current-generation receipts, and no source evidence of a committed step (its offset,
    last_step, or the offset/step attached from a prior generation); no native body copy is read."""
    from .antigravity import birth_proof_record
    if not birth_proof_record(record):
        return False
    sid, generation = record['host_uuid'], record['generation']
    source = store.agy_get('source', sid, generation)
    if isinstance(source, dict):
        if source.get('path') or source.get('artifact_root'):
            return False
        if (source.get('pending') or source.get('prefix_ok') is False or source.get('continuity_lost')
                or source.get('reconciled') is False):
            return False
        if (source.get('offset') or 0) > 0 or (source.get('attached_prior_offset') or 0) > 0:
            return False
        for key in ('last_step', 'attached_prior_last_step'):
            step = source.get(key)
            if type(step) is int and step >= 0:
                return False
    if any(receipt.get('generation') == generation for receipt in store.agy_records('receipt', sid)):
        return False
    return True


def _birth_frame(snapshot, record):
    """One closing unit carrying the keys changed by birth-proof task reconciliation, or None when unchanged."""
    from .agy_shadow import FRAME_BYTES, _key_entries
    from .store import agy_execution_facts
    keys = _key_entries(snapshot, record)
    if not keys:
        return None
    text = json.dumps(record, ensure_ascii=False)
    return {'puts': [('execution', record['host_uuid'], '', text, agy_execution_facts(record))],
            'files': [], 'raw': None, 'keys': keys, 'units': ['closing'],
            'oversize': len(text.encode('utf-8')) > FRAME_BYTES}


def _unfinished_for_good(store, facts, record):
    """After a run that began once the owner was proved gone: why its facts stay unfinished for good, or None.

    None when the facts are finished (the obligation ends by itself), while pages are left (``more to observe``:
    applied first), and when the run did not read the transcript (its read failed: a recoverable source keeps its
    backoff). A source whose continuity is already lost is never read again, so its run is final too."""
    from .agy_context import MORE_TO_OBSERVE
    from .antigravity import _task_running
    if facts['pending'] and facts['reason'] == MORE_TO_OBSERVE:
        return None
    source = store.agy_get('source', record['host_uuid'], record['generation']) or {}
    if (store.observation or {}).get('stat') is None and not source.get('continuity_lost'):
        return None
    if facts['prefix_ok'] is not True or facts['pending']:
        return facts['reason'] or 'the native transcript prefix is unfinished'
    if facts['observation_pending']:
        return 'delivery evidence is still pending its native observation'
    if record.get('own_turn') == 'running':
        return 'its own turn was running when its owner ended; that generation can no longer end it'
    if _task_running(record):
        return 'a task was running when its owner ended; that generation can no longer end it'
    return None


# @beacon[
#   id=opc-neon-host@agy_observer_worker.run_job,
#   slice_labels=opc-neon-host,opc-host-core,
#   kind=ast,
#   comment=One observer job in the worker: the owner's proof first (an ended generation only), the stat and the due decision, then a read-only snapshot, reconcile_owned on a shadow view, and the change set as frames (or idle, checked nothing carrying records_version, error); writes nothing. A live owner with no reference proves birth only via shared never_turned_record plus birth-only live readiness, clean/absent source, source offset/last_step plus attached prior offset/step evidence, and zero current-generation receipts, running reconcile_background_tasks on its shadow into a checked birth_proof frame or nothing. A gone owner's obligation ends with observation_unavailable for its generation.,
# ]
def run_job(request, send, stopped=lambda: False):
    """Answer one request through ``send(header, payload)``. Answers ``idle``, ``nothing``, ``error`` or frames.

    The owner's evidence is taken first, off the loop, before the stat, the snapshot and the run (§5.6, rev 13): a
    run that begins after the proof reads a dead frontend's final bytes, so its outcome is final. The loop sends the
    owner facts only for a generation its record no longer calls owned. A proved-gone owner makes the job due."""
    from .agy_shadow import ShadowStore, frames as plan_frames, shadow_view
    from .antigravity import Native, owner_evidence
    sid, generation, attempt = request['sid'], request['generation'], request['attempt']
    base = {'sid': sid, 'generation': generation, 'attempt': attempt}
    owner = request.get('owner')
    evidence = owner_evidence(dict(owner, generation=generation)) if owner is not None else {}
    gone = evidence.get('process_absent') is True and evidence.get('lock_held') is False
    reference = request.get('reference')
    stat, stat_error = (take_stat(reference['transcriptPath']) if reference and reference.get('transcriptPath')
                        else (None, None))
    due = gone or bool(request.get('dues')) or (request.get('quiet') and stat != request.get('baseline'))
    if reference is not None and not due:
        send(dict(base, type='idle', stat=stat))
        return
    store = ShadowStore(request['db'])
    try:
        record = store.agy_get('execution', sid)
        records_version = store.records_version(sid)
        if record is None or record.get('generation') != generation:
            send(dict(base, type='error', reason='the execution is not at this generation in the snapshot'))
            return
        ending = None
        birth_proof = False
        if reference is None:
            reference = _reference(store, record)
            if reference is None and gone:  # a setup that failed before SessionStart: ends at once
                ending = _closing_only(record, 'no native transcript reference: the generation never produced '
                                       'one, and its owner is proved gone')
            elif reference is None:
                if owner is None and _birth_proved_never_turned(store, record):
                    birth_proof = True
                else:
                    send(dict(base, type='error', reason='no native transcript reference is known yet'))
                    return
            else:
                stat, stat_error = take_stat(reference['transcriptPath'])
                if not (gone or request.get('dues') or (request.get('quiet') and stat != request.get('baseline'))):
                    send(dict(base, type='idle', stat=stat))
                    return
        if ending is None and not birth_proof and gone and stat_error == 'ENOENT':
            # The source is permanently gone: the obligation ends with a stated fact, never a guess.
            ending = _closing_only(record, 'native transcript is absent and its owner is proved gone',
                                   reference.get('transcriptPath'))
        if ending is not None:
            send(encode_frame(dict(base, index=0, last=True, records_version=records_version, stat=None,
                                   complete=False, facts={'gone': True}), ending), raw=True)
            return
        snapshot = json.loads(json.dumps(record))
        view = shadow_view(store, record, reference)
        if birth_proof:
            # Birth-proof rule B (P1 rev 13.2 §5.6): proved ready, never-turned generation with no reference, no
            # committed source step and no current-generation receipts runs only reconcile_background_tasks on its
            # read-only shadow.
            store.phase = 'effects'
            Native.reconcile_background_tasks(view)
            facts = _facts(store, sid, generation)
            frame = _birth_frame(snapshot, view.record)
            planned = [frame] if frame is not None else []
            complete = ((view.record.get('tasks') or {}).get('coverage') == 'complete'
                        and view.record.get('wake_pending') is False)
            seen = None
        else:
            _sequence_owner(store).reconcile_owned(view)
            facts = _facts(store, sid, generation)
            reason = _unfinished_for_good(store, facts, record) if gone else None
            if reason is not None:
                # Its closing frame is written though nothing else changed (an earlier run stored prefix_ok false).
                _unavailable(record, reason, reference.get('transcriptPath'))
                facts['gone'] = True
            planned = plan_frames(store, view, snapshot)
            observed = store.observation or {}
            complete = (store.observation is not None and not facts['pending'] and facts['prefix_ok'] is True)
            seen = observed.get('stat') or stat
    finally:
        store.close()  # the snapshot is released before any frame is sent
    if not planned:
        nothing_header = dict(base, type='nothing', records_version=records_version,
                              stat=seen, complete=complete, facts=facts)
        if birth_proof:
            nothing_header['birth_proof'] = True
        send(nothing_header)
        return
    for index, frame in enumerate(planned):
        if stopped():
            return
        last = index == len(planned) - 1
        frame_header = dict(base, index=index, last=last, records_version=records_version, stat=seen,
                            complete=complete, facts=facts if last else None)
        if birth_proof:
            frame_header['birth_proof'] = True
        send(encode_frame(frame_header, frame), raw=True)


# @beacon[
#   id=opc-neon-host@agy_observer_worker.main,
#   slice_labels=opc-neon-host,opc-host-core,
#   kind=ast,
#   comment=The observer's one worker process: takes the stat, runs reconcile_owned on a shadow view, streams the changed records as frames; retired by a kill when a job stalls.,
# ]
def main():
    """Serve requests from stdin until it closes; one job at a time. A ``stop`` naming the running attempt ends
    its stream between frames."""
    incoming, outgoing = sys.stdin.fileno(), sys.stdout.fileno()
    sys.stdout = sys.stderr  # nothing but messages may reach the loop's pipe
    pending_stop = set()
    _write_all(outgoing, pack({'type': 'hello', 'code': CODE, 'pid': os.getpid()}))

    def stopped_for(attempt):
        def stopped():
            while select.select([incoming], [], [], 0)[0]:
                message = read_message(incoming)
                if message is None:
                    raise SystemExit(0)
                if message[0].get('type') == 'stop':
                    pending_stop.add(message[0].get('attempt'))
            return attempt in pending_stop
        return stopped

    def send(message, payload=b'', raw=False):
        _write_all(outgoing, message if raw else pack(message, payload))

    while True:
        message = read_message(incoming)
        if message is None:
            return
        request, _ = message
        if request.get('type') != 'job':
            continue
        try:
            run_job(request, send, stopped_for(request['attempt']))
        except Exception as error:  # a failed job is an answer, never a dead worker
            send({'type': 'error', 'sid': request.get('sid'), 'generation': request.get('generation'),
                  'attempt': request.get('attempt'), 'reason': type(error).__name__ + ': ' + str(error)})
        pending_stop.clear()


class WorkerLink:
    """The loop's side of one worker process: spawn, send, receive (non-blocking pipe reads), kill."""

    def __init__(self, argv=None, *, on_message, on_exit):
        self.argv = argv or [sys.executable, '-m', 'claude_headless.agy_observer_worker']
        self.on_message, self.on_exit = on_message, on_exit
        self.process, self.pidfd, self.reader = None, None, None
        self.started_at = None

    @property
    def alive(self):
        return self.process is not None and self.process.returncode is None

    async def start(self):
        env = service_env.child_environment(os.environ)[0]
        env['PYTHONPATH'] = str(SCRIPTS) + (os.pathsep + env['PYTHONPATH'] if env.get('PYTHONPATH') else '')
        self.process = await asyncio.create_subprocess_exec(
            *self.argv, stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE, cwd=str(SCRIPTS), env=env)
        try:
            self.pidfd = os.pidfd_open(self.process.pid)  # a kill that can never reach a reused pid
        except OSError:
            self.pidfd = None
        self.started_at = time.monotonic()
        self.reader = asyncio.create_task(self._read(self.process))

    async def _read(self, process):
        try:
            while True:
                prefix = await process.stdout.readexactly(_PREFIX.size)
                header_size, payload_size = _PREFIX.unpack(prefix)
                header = json.loads(await process.stdout.readexactly(header_size))
                payload = await process.stdout.readexactly(payload_size) if payload_size else b''
                self.on_message(self, header, payload)
        except (asyncio.IncompleteReadError, ConnectionError, ValueError):
            pass
        finally:
            if process is self.process:
                self.on_exit(self)

    def send(self, header):
        if self.alive and self.process.stdin is not None:
            try:
                self.process.stdin.write(pack(header))
            except (ConnectionError, RuntimeError):
                pass

    def kill(self):
        """Retire the worker: SIGKILL by pidfd, so its job, its read transaction and its processor use end together."""
        if self.process is None:
            return
        try:
            if self.pidfd is not None:
                signal.pidfd_send_signal(self.pidfd, signal.SIGKILL)
            elif self.process.returncode is None:
                self.process.kill()
        except ProcessLookupError:
            pass
        self._release()

    async def stop(self):
        if self.process is None:
            return
        process = self.process
        if process.stdin is not None:
            process.stdin.close()
        try:
            await asyncio.wait_for(process.wait(), 2)
        except asyncio.TimeoutError:
            self.kill()
            await process.wait()
        if self.reader is not None:
            self.reader.cancel()
            await asyncio.gather(self.reader, return_exceptions=True)
        self._release()

    def _release(self):
        if self.pidfd is not None:
            os.close(self.pidfd)
            self.pidfd = None


if __name__ == '__main__':
    main()
