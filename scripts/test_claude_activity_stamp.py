"""Fix θ (DECISION [ap:NAH43J]): ``last_activity_at`` dates the session's own last activity, its launch, an input or a
frame of its own, and never the host's own traffic: a warm restart's adoption and its catch-up readback, a
collection's readback and ``end_session``, a control. Every reader takes the field as that (the cards' recency, the
lists, the Manager App's Recently finished, the boom, ``managers``). Supervision's silence clock is its own,
``NativeSession.seen_at``.

Both sync modes (``CLAUDE_HOST_SYNC``, a scratch host's override) on real scratch host processes and the inert
stand-in CLI of ``test_claude_adoption``; the journal rule exercised directly. No login, model or Workflowy."""
import asyncio
import json
from pathlib import Path
import signal
import time

import pytest

from claude_headless import syncer
from claude_headless.catalog import rules
from claude_headless.collection import collect_session
from claude_headless.host import NativeSession
from test_claude_adoption import (IDLE, Scratch, caught_up, emit, host_frames, incidents, line,
                                  result_frame, serving)
from test_claude_headless_host import until


@pytest.fixture(params=['inline', 'group'])
def sync(request, monkeypatch):
    """The sync mode of every scratch host the test starts: the subprocess host and the in-process one alike."""
    monkeypatch.setenv(syncer.ENV_KEY, request.param)
    previous = syncer.start_override(None)
    yield request.param
    syncer.start_override(previous)


def turn(scratch, row, text='finish a turn'):
    """One completed turn: the stand-in echoes the input, then its result and its idle push."""
    mid = scratch.send(row, text)
    scratch.wait(lambda: scratch.client.call('receipt', execution_id=row['execution_id'], message_uuid=mid).get(
        'completed'))
    return mid


def answered_readback(host, row):
    """The real native initialize readback and its surviving typed control receipt."""
    readbacks = [frame for frame in host_frames(row) if frame.get('type') == 'control_request'
                 and frame.get('request', {}).get('subtype') == 'initialize'
                 and 'hooks' not in frame['request']]
    assert readbacks
    return host.store.get('controls', row['native_uuid'], readbacks[-1]['request_id'])['status'] == 'success'


def card_recency(host, sid):
    row = host.store.db.execute('SELECT recency FROM cards WHERE sid=?', (sid,)).fetchone()
    return None if row is None else row[0]


# ------------------------------------------------------------------------------------------- the warm restart

def test_a_warm_restart_and_its_catch_up_readback_leave_idle_sessions_at_their_real_last_activity(tmp_path, sync):
    """The forks Dan watches finish and stay idle but owned; a warm restart adopts each one and reads it back. Its
    record, its card and every reader keep the session's own last activity, never the restart's moment."""
    with Scratch(tmp_path) as scratch:
        scratch.start()
        rows = [scratch.launch(), scratch.launch()]
        for row in rows:
            turn(scratch, row)
        activity = {row['native_uuid']: scratch.state(row)['last_activity_at'] for row in rows}
        time.sleep(1.2)  # the restart's moment is measurably later than any real activity
        scratch.stop_host(signal.SIGTERM)  # a warm restart: the CLIs keep running

        async def scenario():
            started = time.time()
            async with serving(scratch) as host:
                for row in rows:
                    session = host.sessions[row['native_uuid']]
                    await caught_up(host, session)
                    assert answered_readback(host, row)
                    real = activity[session.sid]
                    assert real < started
                    assert session.record['last_activity_at'] == real  # never the adoption or its readback
                    await until(lambda: (host.store.get('sessions', session.sid) or {}).get('last_activity_at') == real)
                    stored = host.store.get('sessions', session.sid)
                    await until(lambda: card_recency(host, session.sid) == rules.recency(stored))
                    assert rules.recency(stored) < started  # the list window, Recently finished, the boom, managers
        asyncio.run(scenario())


def test_new_output_the_cli_wrote_while_no_host_ran_counts_when_the_catch_up_reads_it(tmp_path, sync, monkeypatch):
    """Output the CLI wrote between the two hosts is the session's own activity: the catch-up's read dates it (its
    frames' arrival), and the readback that follows does not move it again."""
    with Scratch(tmp_path) as scratch:
        scratch.start()
        row = scratch.launch()
        mid = scratch.send(row, 'hold the turn open')
        scratch.wait(lambda: scratch.state(row).get('primary_turn_open') is True)
        scratch.stop_host(signal.SIGTERM)
        emit(row, line({'type': 'assistant', 'uuid': 'missed-assistant', 'parent_tool_use_id': None, 'message': {
            'id': 'm1', 'role': 'assistant', 'model': 'claude-haiku-5-5', 'content': [{'type': 'text', 'text': 'x'}]}}))
        emit(row, line(result_frame(mid)) + line(IDLE))
        stdout = Path(row['run_dir'], 'stdout.bin')
        scratch.wait(lambda: b'missed-assistant' in stdout.read_bytes() and b'"result"' in stdout.read_bytes())
        arrivals, original = [], NativeSession.frame

        def frame(session, data, offset, length, **options):
            if data is not None and json.loads(data).get('subtype') == 'session_state_changed':
                arrivals.append(options['arrival_time'])
            return original(session, data, offset, length, **options)
        monkeypatch.setattr(NativeSession, 'frame', frame)

        async def scenario():
            started = time.time()
            async with serving(scratch) as host:
                session = host.sessions[row['native_uuid']]
                await caught_up(host, session)
                assert answered_readback(host, row)
                read = arrivals[-1]  # the idle push's actual direct-frame arrival, not the rule under test
                assert read >= started
                assert session.record['last_activity_at'] == read
                await until(lambda: (host.store.get('sessions', session.sid) or {}).get('last_activity_at') == read)
        asyncio.run(scenario())



# --------------------------------------------------------------------------------- supervision, its own clock

def test_a_warm_restart_over_idle_sessions_raises_no_long_silence_and_a_live_turn_is_still_watched(tmp_path, sync):
    """Supervision is unchanged: an idle session is not watched for silence, so no restart makes one raise
    long_silence; a turn still open across the restart is watched from the attach and recovers on its output."""
    with Scratch(tmp_path) as scratch:
        scratch.start()
        idle = scratch.launch()
        turn(scratch, idle)
        live = scratch.launch()
        mid = scratch.send(live, 'hold the turn open')
        scratch.wait(lambda: scratch.state(live).get('primary_turn_open') is True)
        scratch.stop_host(signal.SIGTERM)

        async def scenario():
            async with serving(scratch, silence_threshold=2) as host:
                quiet, open_turn = host.sessions[idle['native_uuid']], host.sessions[live['native_uuid']]
                for session in (quiet, open_turn):
                    await caught_up(host, session)
                await host.supervisor.tick()
                assert not incidents(host, quiet.sid, 'long_silence')
                assert not incidents(host, open_turn.sid, 'long_silence')
                await asyncio.sleep(2.3)
                await host.supervisor.tick()
                assert not incidents(host, quiet.sid, 'long_silence')
                assert len(incidents(host, open_turn.sid, 'long_silence')) == 1  # its silence is still seen
                emit(live, line(result_frame(mid)) + line(IDLE))
                await until(lambda: incidents(host, open_turn.sid, 'silence_recovered'))
                assert not incidents(host, quiet.sid, 'silence_recovered')
        asyncio.run(scenario())


# ------------------------------------------------------------------------------------------------ collection

def test_a_collection_s_readback_and_end_session_never_stamp_last_activity(tmp_path):
    """The collector's readback, its end_session and their replies are the host's own traffic: a collected session
    keeps its own last activity (its collection used to date it about three hours late)."""
    from test_claude_lifecycle import setup, teardown

    async def run():
        host, serving_task, session, clock = await setup(tmp_path)
        try:
            before = session.record['last_activity_at']
            await asyncio.sleep(.05)
            clock.value += host.collector.grace_for('manager') + 1
            assert await collect_session(host, session)
            await until(lambda: session.record.get('owner') == 'gone')
            proof = session.record['collection_proof']
            assert proof['request_id'] and proof['response_cursor'] and proof['snapshot_cursor']
            assert session.record['close_reason'] == 'collected'
            assert session.record['last_activity_at'] == before
            assert host.store.get('sessions', session.sid)['last_activity_at'] == before
        finally:
            await teardown(host, serving_task)
    asyncio.run(run())


# ---------------------------------------------------------------------------------------- the journal's rule

ACTIVITY = [
    ('launch_intent', {'execution_id': 'cc-x'}, True),
    ('stdin_intent', {'intent_kind': 'user', 'message_uuid': 'm'}, True),
    ('stdin_intent', {'intent_kind': 'control', 'request_id': 'r'}, False),
    ('native_frame', {'type': 'assistant'}, True),
    ('native_frame', {'type': 'stream_event'}, True),
    ('native_frame', {'type': 'result', 'subtype': 'success'}, True),
    ('native_frame', {'type': 'system', 'subtype': 'session_state_changed'}, True),
    ('native_frame', {'type': 'system', 'subtype': 'task_notification'}, True),
    ('native_frame', {'type': 'control_request'}, True),  # a permission or hook ask, inside a turn
    ('native_frame', {'type': 'control_response'}, False),  # the answer to the host's own request
    ('native_frame', {'type': 'system', 'subtype': 'background_tasks_changed'}, False),  # a readback's snapshot
    ('unknown_frame', {'type': 'a_future_type'}, True),
    ('unsupported_frame', {'reason': 'over 64 MiB parsing limit; raw retained'}, True),
    ('malformed_frame', {'unterminated': False}, True),
    *[(kind, {}, False) for kind in ('generation_adopted', 'gap_readback_requested', 'gap_readback_observed',
                                      'adoption_caught_up', 'stdin_written', 'stderr_bytes', 'incident',
                                      'collection_readback_requested', 'input_close_authorized', 'process_collected',
                                      'stdout_eof', 'stderr_eof', 'process_exit', 'process_started')],
]


@pytest.mark.parametrize('kind,detail,expected', ACTIVITY, ids=[f'{k}-{d.get("type") or d.get("intent_kind") or ""}'
                                                                f'-{d.get("subtype") or ""}' for k, d, _ in ACTIVITY])
def test_one_rule_names_the_session_s_own_activity(kind, detail, expected):
    from claude_headless.supervision import activity_event
    assert activity_event(kind, detail) is expected
