"""Frame-ordered native identity and evidence-only retraction, without real Neon."""
import asyncio
import hashlib
import json
from pathlib import Path
from types import SimpleNamespace
import uuid
import oc_landing

import pytest

from claude_headless.antigravity import Native, Runtime, work_status
from claude_headless.store import Store
from test_agy_context import record_at
from test_agy_runtime import Harness, PEER, observation_wait, settled_state, until
from test_agy_warm_adoption import WarmHarness, controls


MISMATCH = 'ACP update names another native conversation'


def update(native, size=1048576):
    return {'jsonrpc': '2.0', 'method': 'session/update', 'params': {
        'sessionId': native, 'update': {'sessionUpdate': 'usage_update', 'size': size}}}


def encoded(frames):
    return b''.join((json.dumps(frame) + '\n').encode() for frame in frames)


@pytest.fixture
def owner(tmp_path):
    store = Store(tmp_path / 'store')
    record = record_at(tmp_path)
    runtime = Runtime(SimpleNamespace(store=store, changed=asyncio.Event(), syncer=None))
    session = Native(runtime, record, None, None)
    try:
        yield session
    finally:
        store.db.close()


@pytest.mark.parametrize('chunking', ['one read', 'separate reads', 'split frame'])
def test_session_new_identity_is_committed_in_frame_order(owner, chunking):
    """Run the actual stdout loop while its session/new RPC waiter cannot resume."""
    async def scenario():
        native = owner.record['native_session_id']
        owner.record['native_session_id'] = None
        response = {'jsonrpc': '2.0', 'id': 'new RPC', 'result': {'sessionId': native}}
        frames = [response, update(native)]
        raw = encoded(frames)
        if chunking == 'one read':
            chunks = [raw]
        elif chunking == 'separate reads':
            chunks = [encoded(frames[:1]), encoded(frames[1:])]
        else:
            cut = len(encoded(frames[:1])) + 12
            chunks = [raw[:cut], raw[cut:]]

        class Reader:
            async def read(self, size):
                return chunks.pop(0) if chunks else b''

        owner.process = SimpleNamespace(stdout=Reader())

        async def setup_waiter():
            answer = await owner.rpc('session/new', {}, rpc_id='new RPC')
            # The old setup assignment occurs only when this coroutine resumes.
            owner.record['native_session_id'] = answer['sessionId']

        waiter = asyncio.create_task(setup_waiter())
        await until(lambda: 'new RPC' in owner.pending)
        seen = []
        original = owner.project

        def project(frame, cursor):
            original(frame, cursor)
            seen.append(owner.record.get('native_session_id'))

        owner.project = project
        await owner.stdout()
        await waiter
        assert not owner.record.get('protocol_unknown_reason'), owner.record
        assert seen == [native, native]  # Not just the later setup assignment.
        assert owner.record['reported_window'] == 1048576
        control = owner.store.agy_get('control', owner.sid, 'new RPC')
        assert control['status'] == 'responded' and control['response'] == response
        assert Path(owner.record['run_dir'], 'stdout.bin').read_bytes() == raw
    asyncio.run(scenario())


def test_unknown_identity_does_not_claim_a_foreign_conversation(owner):
    native = owner.record['native_session_id']
    owner.record['native_session_id'] = None
    owner.project(update(native, 12345), 1)
    assert not owner.record.get('protocol_unknown_reason')
    assert owner.record['native_session_id'] is None  # An update is not session/new authority.
    assert owner.record['reported_window'] == 12345


def test_known_foreign_identity_still_latches(owner):
    before = owner.record['reported_window']
    owner.project(update('a genuinely different native conversation', 12345), 1)
    assert owner.record['protocol_unknown_reason'] == MISMATCH
    assert owner.record['reported_window'] == before
    assert work_status(owner.record, {'results': []})['phase'] == 'unknown'
    owner.project(update(owner.record['native_session_id']), 2)
    assert owner.record['protocol_unknown_reason'] == MISMATCH


@pytest.mark.parametrize('fault', ['missing id', 'SessionStart disagreement'])
def test_setup_keeps_its_native_identity_validation(tmp_path, fault):
    async def scenario():
        rig = Harness(tmp_path)
        if fault == 'missing id':
            rig.peer.write_text(PEER.replace(
                'answer = {"sessionId": native, "configOptions": options()}',
                'answer = {"sessionId": "", "configOptions": options()}'))
        else:
            builder = rig.builder

            def conflicting_candidate(record, binding):
                record['setup_native_candidate'] = 'another SessionStart candidate'
                return builder(record, binding)
            rig.host.antigravity.builder = conflicting_candidate
        await rig.start()
        try:
            _, session = await rig.launch()
            assert not session.record.get('setup_complete')
            error = session.record['terminal_error']['message']
            assert ('no conversation identity' if fault == 'missing id' else 'different native identities') in error
        finally:
            await rig.finish()
    asyncio.run(scenario())


@pytest.mark.parametrize('fault', ['none', 'foreign', 'partial', 'malformed', 'not an object',
                                   'bad params', 'missing file', 'empty', 'no named frame',
                                   'unknown identity', 'other reason', 'short prefix',
                                   'unretained bytes', 'bare CR separator', 'non UTF-8 JSON'])
def test_reconstruction_retracts_only_a_disproved_mismatch(owner, fault):
    record = owner.record
    native = record['native_session_id']
    frames = [
        {'jsonrpc': '2.0', 'id': 'new RPC', 'result': {'sessionId': native}},
        update(native), {'jsonrpc': '2.0', 'method': 'fixture/no session'},
    ]
    raw = encoded(frames)
    record['protocol_unknown_reason'] = MISMATCH
    if fault == 'foreign':
        raw += encoded([update('a genuinely different native conversation')])
    elif fault == 'partial':
        raw += b'{"params":{"sessionId":'
    elif fault == 'malformed':
        raw += b'{broken}\n'
    elif fault == 'bare CR separator':
        raw += b'{}\r{}\n'  # This is one invalid frame, not two valid ACP lines.
    elif fault == 'non UTF-8 JSON':
        raw += '{}'.encode('utf-16') + b'\n'
    elif fault == 'not an object':
        raw += b'[]\n'
    elif fault == 'bad params':
        raw += b'{"params":[]}\n'
    elif fault == 'empty':
        raw = b''
    elif fault == 'no named frame':
        raw = encoded(frames[:1])
    elif fault == 'unknown identity':
        record['native_session_id'] = None
    elif fault == 'other reason':
        record['protocol_unknown_reason'] = 'An unrelated unresolved protocol observation'
    elif fault == 'short prefix':
        record['acp_offsets'] = {'stdout': len(raw) + 1, 'stderr': 0}
    elif fault == 'unretained bytes':
        record['unretained_stdout_bytes'] = 1
    path = Path(record['run_dir'], 'stdout.bin')
    if fault != 'missing file':
        path.write_bytes(raw)
    prior = record['protocol_unknown_reason']
    owner.runtime.reconstruct(record)  # Legacy records are re-evaluated too, without a writer.
    stored = owner.store.agy_get('execution', owner.sid)
    events = owner.store.db.execute(
        "SELECT body FROM agy_events WHERE host_uuid=? AND kind='native identity mismatch retracted'",
        (owner.sid,)).fetchall()
    assert owner.runtime.sessions == {}
    if fault == 'none':
        assert 'protocol_unknown_reason' not in stored
        assert len(events) == 1
        proof = json.loads(events[0][0])
        assert proof['native_session_id'] == native and proof['reason'] == MISMATCH
        assert proof['frames'] == 3 and proof['named_frames'] == 1
        assert proof['bytes'] == len(raw) and proof['sha256'] == hashlib.sha256(raw).hexdigest()
        owner.runtime.reconstruct(stored)
        assert owner.store.db.execute(
            "SELECT COUNT(*) FROM agy_events WHERE kind='native identity mismatch retracted'").fetchone()[0] == 1
    else:
        assert stored['protocol_unknown_reason'] == prior and not events


def test_fresh_setup_burst_finishes_and_collects_normally(tmp_path, monkeypatch):
    async def scenario():
        rig = Harness(tmp_path)
        # Like real retained setup bursts, emit response and update in one write.
        rig.peer.write_text(PEER.replace(
            '        answer = {"sessionId": native, "configOptions": options()}',
            '''        answer = {"sessionId": native, "configOptions": options()}
        burst = [{"jsonrpc": "2.0", "id": frame["id"], "result": answer},
                 {"jsonrpc": "2.0", "method": "session/update", "params": {
                     "sessionId": native, "update": {"sessionUpdate": "usage_update", "size": 1048576}}}]
        os.write(1, "".join(json.dumps(item) + "\\n" for item in burst).encode())
        continue'''))
        await rig.start()
        try:
            _, session = await rig.launch()
            assert session.record['setup_complete']
            assert not session.record.get('protocol_unknown_reason')
            import oc_agy
            mid = str(uuid.uuid4())
            boundary = oc_landing.result_boundary(session.record['execution_id'], session.record['socket'], mid)
            session.record['labels']['result_boundary'] = json.dumps(boundary)
            session.save()
            await rig.client.acall('antigravity', operation='send',
                execution_id=session.record['execution_id'], generation=1, message_uuid=mid,
                original='ordinary work', submitted='ordinary work')
            await until(lambda: rig.host.store.agy_get('receipt', session.sid, mid).get('completed'))
            assert settled_state(rig.host.antigravity, session.record['execution_id'])['phase'] == 'done'
            observed = SimpleNamespace(runtime=rig.host.antigravity, record=session.record, boundary=boundary,
                                       session=session)
            wait = observation_wait(observed, monkeypatch, tmp_path)
            assert wait() == 0
            control = rig.host.store.agy_records('control', session.sid)
            assert sum(row.get('method') == 'session/new' for row in control) == 1
            assert sum(row.get('method') == 'session/prompt' for row in control) == 1
        finally:
            await rig.finish()
    asyncio.run(scenario())


@pytest.mark.parametrize('foreign', [False, True], ids=['disproved latch', 'real foreign frame'])
def test_warm_reconstruction_rechecks_headers_without_replay(tmp_path, foreign):
    async def scenario():
        rig = WarmHarness(tmp_path)
        await rig.start()
        try:
            _, first = await rig.launch()
            mid = str(uuid.uuid4())
            await rig.client.acall('antigravity', operation='send',
                execution_id=first.record['execution_id'], generation=1, message_uuid=mid,
                original='ordinary work', submitted='ordinary work')
            await until(lambda: (tmp_path / 'continue.waiting').exists())
            native, pid = first.record['native_session_id'], first.record['pid']
            run = Path(first.record['run_dir'])
            first.record['protocol_unknown_reason'] = MISMATCH
            first.save()
            before = (run / 'stdin.bin').read_bytes()
            await rig.depart()
            if foreign:
                with (run / 'stdout.bin').open('ab') as stream:
                    stream.write(encoded([update('a genuinely different native conversation')]))
            await rig.replace()
            second = rig.host.antigravity.sessions[first.sid]
            assert (second.record['native_session_id'], second.record['pid']) == (native, pid)
            assert second.record['owner'] == 'owned'
            assert bool(second.record.get('protocol_unknown_reason')) == foreign
            assert second.writes.empty() and not second.prompt_tasks
            assert (run / 'stdin.bin').read_bytes() == before
            assert len(controls(rig.host.store, first.sid, 'session/new')) == 1
            assert len(controls(rig.host.store, first.sid, 'session/prompt')) == 1
            (tmp_path / 'continue').write_text('Finish the original fixture input.')
            await until(lambda: rig.host.store.agy_get('receipt', first.sid, mid).get('completed'))
            state = settled_state(rig.host.antigravity, first.record['execution_id'])
            # P2 rev 2.6 row 11: idle complete work with protocol_unknown_reason reads attention.
            assert state['phase'] == ('attention' if foreign else 'done')
        finally:
            await rig.finish()
    asyncio.run(scenario())
