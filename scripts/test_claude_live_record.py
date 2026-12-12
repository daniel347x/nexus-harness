"""A later host takes over the live channel generation with the surviving Phase 2 control facts.

fixtures/claude_live_v1 is a generation written once, at the commit its WRITER file names: mid-turn, a permission
decided and never written, a Workflowy call left unresolved, a background task, and a stdout suffix no host read,
ending inside a frame. The frozen fixture bytes are never regenerated. The staging copy supplies active Workflowy
associations and outcomes through their Phase 2 table; Phase 3 deliberately drops legacy event and permission rows.
Run by every piece touching host.py, store.py, supervision.py, controls.py or workflowy.py. Seconds, no model.
"""
import asyncio
import base64
import hashlib
import json
import os
from pathlib import Path
import shutil
import sqlite3
import subprocess
import sys
import time
import uuid

from claude_headless import channels
import claude_headless.host as host_module
from claude_headless.host import Host, owner_lock, witness
from claude_headless.store import Store, private_dir
from test_claude_headless_host import auth, builder, until

HERE = Path(__file__).resolve()
FIXTURE = HERE.parent / 'fixtures' / 'claude_live_v1'
FROZEN_SHA256 = '01de109fea87e2d598337efdedb36136a38ed36265fda19e406a0d672dd9413a'
GENERATION = 1
UNRESOLVED_KEY = 'nxi1-eaca70c4-a73f-4dcc-b168-03549621f6c1'


def frozen_digest():
    """Every fixture byte, so a regenerated fixture cannot pass quietly."""
    digest = hashlib.sha256()
    for path in sorted(item for item in FIXTURE.rglob('*') if item.is_file()):
        digest.update(path.relative_to(FIXTURE).as_posix().encode() + b'\0' + path.read_bytes() + b'\0')
    return digest.hexdigest()


def frozen_control_facts():
    """Read fixed test data before staging the current typed authority, never migrate a runtime legacy table."""
    db = sqlite3.connect(':memory:')
    try:
        db.executescript((FIXTURE / 'rows.sql').read_text(encoding='utf-8'))
        permissions = [json.loads(row[0]) for row in db.execute('SELECT body FROM permissions ORDER BY rowid')]
        outcomes = [json.loads(row[0]) for row in db.execute(
            "SELECT detail FROM events WHERE kind='workflowy_invocation_outcome' ORDER BY seq")]
        return permissions, outcomes
    finally:
        db.close()


def stage(tmp_path):
    """The fixture under a fresh root: FIFO created, a stand-in holding the files, pid and witness stamped.
    Phase 2 control facts are staged explicitly; the frozen source files remain untouched."""
    record = json.loads((FIXTURE / 'record.json').read_text(encoding='utf-8'))
    root, sid = private_dir(tmp_path / 'state'), record['native_uuid']
    private_dir(root / sid)
    run = private_dir(root / sid / f'g{GENERATION:06d}')
    for path in (FIXTURE / 'generation').iterdir():
        shutil.copyfile(path, run / path.name)
    os.mkfifo(run / 'stdin.fifo', 0o600)
    lock = owner_lock(root / sid / 'owner.lock')
    fds = [os.open(run / 'stdin.fifo', os.O_RDWR)] + [os.open(run / name, os.O_WRONLY | os.O_APPEND)
                                                      for name in ('stdout.bin', 'stderr.bin')]
    child = subprocess.Popen([sys.executable, '-u', str(HERE), '--stand-in', str(run)], stdin=fds[0], stdout=fds[1],
                             stderr=fds[2], start_new_session=True, pass_fds=(lock,))
    for fd in (*fds, lock):
        os.close(fd)
    record.update(pid=child.pid, process_witness=witness(child.pid))
    db = sqlite3.connect(root / 'host.sqlite3')
    db.executescript((FIXTURE / 'rows.sql').read_text(encoding='utf-8'))
    db.execute('INSERT INTO sessions VALUES (?,?)', (sid, json.dumps(record, ensure_ascii=False)))
    db.commit()
    db.close()
    permissions, outcomes = frozen_control_facts()
    store = Store(root)
    try:
        for decision in permissions:
            invocation = decision.get('workflowy_invocation')
            if invocation is None:
                continue
            store.workflowy_invocation_put(sid, GENERATION, invocation, decision=decision)
            for outcome in outcomes:
                if outcome['invocation_id'] == invocation['invocation_id']:
                    store.workflowy_invocation_put(sid, GENERATION, invocation, outcome=outcome)
    finally:
        store.db.close()
    return root, sid, run, record, child


def written(run):
    """Every frame that reached the FIFO, exact bytes, beside the test's own emit instructions."""
    path = run / 'fifo.log'
    frames = [raw + b'\n' for raw in path.read_bytes().split(b'\n') if raw] if path.exists() else []
    return [raw for raw in frames if json.loads(raw).get('request', {}).get('subtype') != 'fixture_emit']


def emit(run, data):
    fd = os.open(run / 'stdin.fifo', os.O_WRONLY | os.O_NONBLOCK)
    try:
        os.write(fd, (json.dumps({'type': 'control_request', 'request_id': str(uuid.uuid4()), 'request': {
            'subtype': 'fixture_emit', 'data': base64.b64encode(data).decode()}}) + '\n').encode())
    finally:
        os.close(fd)


def test_the_fixture_is_the_one_the_writer_commit_wrote():
    assert frozen_digest() == FROZEN_SHA256, 'never regenerate this fixture: a red below is a protocol question'
    assert (FIXTURE / 'WRITER').read_text(encoding='utf-8').startswith(
        'writer commit 4f84d3e3f41f064b91e5b0b17f0479e3802ca8fc')


def test_a_later_host_takes_over_the_first_hosts_live_generation(tmp_path, monkeypatch):
    root, sid, run, record, child = stage(tmp_path)
    observed, original_frame = [], host_module.NativeSession.frame

    def frame(session, data, offset, length, **options):
        observed.append((offset, data))
        return original_frame(session, data, offset, length, **options)
    monkeypatch.setattr(host_module.NativeSession, 'frame', frame)
    monkeypatch.setattr(host_module, 'probe_workflowy_invocation',
                        lambda url, bearer: {'protocol': 1, 'instance_id': 'next-daemon'})
    permissions, _ = frozen_control_facts()
    decided = next(row for row in permissions if row['request_id'] == 'perm-pending-write')
    start = 3702  # the fixture's committed stream end: everything after it was written with no host

    async def scenario():
        host = Host(root, tmp_path / 'host.sock', builder, auth)
        serving = asyncio.create_task(host.serve())
        try:
            session = host.sessions[sid]
            assert session.process.pid == child.pid and session.generation == GENERATION and session.lock_fd is None
            assert record['context_binding_sha256'] == session.record['context_binding_sha256']
            assert host.warm == {'adopted': ['cc-' + sid], 'ended': [], 'pipe': [], 'uncertain': []}
            await until(lambda: any(json.loads(raw).get('request', {}).get('subtype') == 'initialize' for raw in written(run)))

            # The suffix was parsed once from its start; the partial frame stays unindexed, to be read again.
            size = (run / 'stdout.bin').stat().st_size
            suffix = (run / 'stdout.bin').read_bytes()[start:].rpartition(b'\n')[0]
            frames = [json.loads(line) for line in suffix.splitlines() if line]
            assert [frame.get('uuid') for frame in frames if frame.get('type') == 'assistant'] == ['fixture-suffix-assistant']
            partial = (run / 'stdout.bin').read_bytes().rindex(b'\n') + 1
            assert channels.stream_end(host.store, sid, GENERATION, 'stdout') == partial < size
            assert channels.stream_end(host.store, sid, GENERATION, 'stderr') == (run / 'stderr.bin').stat().st_size
            assert not session.record.get('protocol_attention')

            # A real CLI finishes a frame before it writes another: the readback's answer waits for that.
            (run / 'release').write_bytes(b'')
            from test_claude_adoption import caught_up
            await caught_up(host, session)
            assert not session.record.get('pending_native_requests')
            whole = [data for offset, data in observed if offset == partial]
            assert len(whole) == 1 and json.loads(whole[0])['uuid'] == 'fixture-partial'
            assert not session.record.get('protocol_attention')

            # The retired non-Workflowy permission row is not read or migrated. Only the suffix's current request
            # and one hook-free readback are answered; no user input is replayed.
            sent = written(run)
            assert decided['response_raw'].encode() + b'\n' not in sent
            frames = [json.loads(raw) for raw in sent]
            assert sorted(frame['response']['request_id'] for frame in frames if frame['type'] == 'control_response') == [
                'perm-in-suffix']
            readback, = [frame for frame in frames if frame['type'] == 'control_request']
            assert readback['request']['subtype'] == 'initialize' and 'hooks' not in readback['request']
            assert len(frames) == 2

            # What was committed keeps its meaning: live turn, task, receipt.
            live = session.record
            assert (live['owner'], live['state'], live['primary_turn_open']) == ('host', 'ready', True)
            assert list(live['background_tasks']) == ['task-doorbell'] and live['background_unsettled']
            assert live['pending_message_uuids'] == record['pending_message_uuids']
            receipt = host.store.get('receipts', sid, record['pending_message_uuids'][0])
            assert receipt['status'] == 'started' and not host.store.records('recoveries', sid)

            # JSON gave the signature back as a list: left so, this reissue would mint a fresh key.
            assert all(type(call['signature']) is tuple for call in session.workflowy_invocations.calls.values())
            emit(run, ('{"type":"control_request","request_id":"perm-reissue","request":{"subtype":"can_use_tool",'
                       '"tool_name":"mcp__workflowy__node","tool_use_id":"toolu_reissue","input":'
                       '{"verb":"edit","params":{"count":1.50,"note":"雪"}}}}\n').encode())
            await until(lambda: any(json.loads(raw).get('response', {}).get('request_id') == 'perm-reissue'
                                    for raw in written(run)))
            answer = next(json.loads(raw) for raw in written(run)
                          if json.loads(raw).get('response', {}).get('request_id') == 'perm-reissue')
            nexus = answer['response']['response']['updatedInput']['params']['_nexus']
            assert nexus == {'protocol': 1, 'invocation_id': UNRESOLVED_KEY, 'intent': 'recover'}
            assert witness(child.pid) == session.record['process_witness']  # never signalled
            assert channels.stream_end(host.store, sid, GENERATION, 'stdout') == session.process.stdout.checkpoint
        finally:
            host.supervisor_task.cancel()
            session = host.sessions.get(sid)
            if session is not None:
                for task in (*session.tasks, *session.control_tasks):
                    task.cancel()
                await asyncio.gather(*session.tasks, *session.control_tasks, return_exceptions=True)
                session.process.close_readers()
                session.process.stdin.close()
            serving.cancel()
            await asyncio.gather(serving, return_exceptions=True)
            host.store.db.close()
            os.close(host.host_lock)
    try:
        asyncio.run(scenario())
    finally:
        if child.poll() is None:
            child.kill()  # exact owned stand-in
            child.wait(timeout=5)


def stand_in(run):
    """Holds the generation's stdio and speaks just enough protocol; a real CLI's frames are the fixture's."""
    def output(frame):
        os.write(1, (json.dumps(frame, ensure_ascii=False) + '\n').encode())
    for raw in sys.stdin.buffer:
        with (run / 'fifo.log').open('ab', buffering=0) as log:
            log.write(raw)
        frame = json.loads(raw)
        if frame['type'] != 'control_request':
            continue
        request = frame['request']
        if request['subtype'] == 'fixture_emit':
            os.write(1, base64.b64decode(request['data']))
        elif request['subtype'] == 'initialize':
            while not (run / 'release').exists():
                time.sleep(.01)
            os.write(1, '\xaa'.encode('latin-1') + b'"}]}}\n')  # the rest of the frame the fixture stops inside
            output({'type': 'control_response', 'response': {'subtype': 'success', 'request_id': frame['request_id'],
                    'response': {'pid': os.getpid(), 'session_state': 'running', 'claude_code_version': '2.1.300',
                                 'account': {'subscriptionType': 'Claude Max'}}}})
            output({'type': 'system', 'subtype': 'background_tasks_changed',
                    'tasks': [{'task_id': 'task-doorbell', 'run_id': 'run-1'}]})
        else:
            output({'type': 'control_response', 'response': {'subtype': 'success', 'request_id': frame['request_id'],
                                                             'response': {}}})


if __name__ == '__main__':
    stand_in(Path(sys.argv[2]))
