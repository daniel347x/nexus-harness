"""Fix θ (DECISION [ap:NAH43J]): ``last_activity_at`` dates the session's own last activity, its launch, an input or a
frame of its own, and never the host's own traffic: a warm restart's adoption and its catch-up readback, a
collection's readback and ``end_session``, a control. Every reader takes the field as that (the cards' recency, the
lists, the Manager App's Recently finished, the boom, ``managers``). Supervision's silence clock is its own,
``NativeSession.seen_at``.

Both sync modes (``CLAUDE_HOST_SYNC``, a scratch host's override) on real scratch host processes and the inert
stand-in CLI of ``test_claude_adoption``; the journal rule on a bare store. No login, model or Workflowy."""
import asyncio
import json
import os
from pathlib import Path
import signal
import time
from types import SimpleNamespace
import uuid

import pytest

from claude_headless import syncer
from claude_headless.catalog import rules
from claude_headless.collection import collect_session
from claude_headless.store import Store
from test_claude_adoption import (IDLE, Scratch, caught_up, emit, host_store_record, incidents, kill_child, line,
                                  result_frame, rows_of, serving, write_record)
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


def own_pushes(host, sid, after_adoption):
    """The times of the session's own session_state_changed pushes, before (or after) the adoption: read from the
    journal's event rows, never from the rule under test."""
    rows = rows_of(host, sid)
    adopted = min(row['seq'] for row in rows if row['kind'] == 'generation_adopted')
    return [row['time'] for row in rows if (row['seq'] > adopted) == after_adoption and row['kind'] == 'native_frame'
            and json.loads(row['detail']).get('subtype') == 'session_state_changed']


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
        time.sleep(1.2)  # the restart's moment is measurably later than any real activity
        scratch.stop_host(signal.SIGTERM)  # a warm restart: the CLIs keep running

        async def scenario():
            started = time.time()
            async with serving(scratch) as host:
                for row in rows:
                    session = host.sessions[row['native_uuid']]
                    await caught_up(host, session)
                    assert rows_of(host, session.sid, 'gap_readback_observed')  # the readback was answered
                    real = own_pushes(host, session.sid, after_adoption=False)[-1]
                    assert real < started
                    assert session.record['last_activity_at'] == real  # never the adoption or its readback
                    await until(lambda: (host.store.get('sessions', session.sid) or {}).get('last_activity_at') == real)
                    stored = host.store.get('sessions', session.sid)
                    await until(lambda: card_recency(host, session.sid) == rules.recency(stored))
                    assert rules.recency(stored) < started  # the list window, Recently finished, the boom, managers
        asyncio.run(scenario())


def test_new_output_the_cli_wrote_while_no_host_ran_counts_when_the_catch_up_reads_it(tmp_path, sync):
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

        async def scenario():
            started = time.time()
            async with serving(scratch) as host:
                session = host.sessions[row['native_uuid']]
                await caught_up(host, session)
                assert rows_of(host, session.sid, 'gap_readback_observed')
                read = own_pushes(host, session.sid, after_adoption=True)[-1]  # the idle push the catch-up read
                assert read >= started
                assert session.record['last_activity_at'] == read
                await until(lambda: (host.store.get('sessions', session.sid) or {}).get('last_activity_at') == read)
        asyncio.run(scenario())


def test_the_fixed_host_start_repairs_stamps_an_older_host_wrote_for_its_own_traffic(tmp_path, sync):
    """An older host stamped its restart's readback into every adopted record. The next start takes each walked
    record's stamp from its journal, adopted or not: the one adopted again and the one whose process died while no
    host ran (reconstructed as exited) alike."""
    with Scratch(tmp_path) as scratch:
        scratch.start()
        adopted, ended = scratch.launch(), scratch.launch()
        for row in (adopted, ended):
            turn(scratch, row)
        scratch.stop_host(signal.SIGTERM)
        kill_child(scratch, ended)
        stamp = time.time() + 3600  # the older host's restart stamp: later than any activity of either session
        for row in (adopted, ended):
            write_record(scratch, {**host_store_record(scratch, row), 'last_activity_at': stamp})

        async def scenario():
            async with serving(scratch) as host:
                session = host.sessions[adopted['native_uuid']]
                real = own_pushes(host, session.sid, after_adoption=False)[-1]
                assert session.record['last_activity_at'] == real  # repaired before the adoption built the session
                await caught_up(host, session)
                assert session.record['last_activity_at'] == real
                gone = ended['native_uuid']
                await until(lambda: (host.store.get('sessions', gone) or {}).get('owner') == 'gone')
                record = host.store.get('sessions', gone)
                pushes = [r['time'] for r in rows_of(host, gone) if r['kind'] == 'native_frame'
                          and json.loads(r['detail']).get('subtype') == 'session_state_changed']
                assert record['last_activity_at'] == pushes[-1] < stamp
                await until(lambda: (host.store.get('sessions', session.sid) or {}).get('last_activity_at') == real)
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
            assert rows_of(host, session.sid, 'collection_readback_requested')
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


T = 1_800_000_000.0


def journal(tmp_path):
    """A bare store holding one session's journal: its launch, an input, a turn ending at T+3, then an older host's
    restart over it (adoption, a readback answered by control_response and the task snapshot, stderr, an
    incident), all of it later."""
    store = Store(tmp_path / 'state')
    sid = str(uuid.uuid4())
    events = [('launch_intent', {'execution_id': 'cc-' + sid}, 0),
              ('stdin_intent', {'intent_kind': 'user', 'message_uuid': 'm'}, 1),
              ('native_frame', {'type': 'result', 'subtype': 'success'}, 2),
              ('native_frame', {'type': 'system', 'subtype': 'session_state_changed'}, 3),
              ('generation_adopted', {'pid': 1, 'alive': True}, 100),
              ('stdin_intent', {'intent_kind': 'control', 'request_id': 'r'}, 101),
              ('gap_readback_requested', {'request_id': 'r'}, 101),
              ('stdin_written', {'intent_kind': 'control', 'request_id': 'r'}, 102),
              ('native_frame', {'type': 'control_response'}, 103),
              ('native_frame', {'type': 'system', 'subtype': 'background_tasks_changed'}, 103),
              ('stderr_bytes', {}, 104),
              ('gap_readback_observed', {'request_id': 'r', 'answered': True}, 105),
              ('adoption_caught_up', {'read_through': 1}, 105),
              ('incident', {'category': 'fixture'}, 106)]
    with store.batch():
        for kind, detail, at in events:
            store.event(sid, 1, kind, detail, arrival_time=T + at)
    return SimpleNamespace(store=store, root=store.root, syncer=None), sid


def test_rederive_lowers_a_stamp_no_activity_justifies_to_the_newest_activity_event(tmp_path):
    host, sid = journal(tmp_path)
    try:
        record = {'native_uuid': sid, 'generation': 1, 'state': 'ready', 'owner': 'host',
                  'process_witness': {'pid': 1}, 'last_activity_at': T + 103.002}  # the readback answer's stamp
        assert syncer.rederive(host, record) is True
        assert record['last_activity_at'] == T + 3
        record['last_activity_at'] = T + 3
        assert syncer.rederive(host, record) is False  # steady state: the live stamp is its event's own time
    finally:
        host.store.db.close()


def test_rederive_after_an_unclean_group_run_raises_a_trailing_stamp_only_to_activity(tmp_path):
    host, sid = journal(tmp_path)
    root = os.path.realpath(host.root)
    syncer._rederive_roots.add(root)  # as a start finds sync_run after kill -9
    try:
        record = {'native_uuid': sid, 'generation': 1, 'state': 'ready', 'owner': 'host',
                  'process_witness': {'pid': 1}, 'last_activity_at': T + 1}  # a held write the crash lost
        assert syncer.rederive(host, record) is True
        assert record['last_activity_at'] == T + 3  # the turn's end, never the restart's events after it
    finally:
        syncer._rederive_roots.discard(root)
        host.store.db.close()


def test_rederive_leaves_a_record_whose_journal_holds_no_activity(tmp_path):
    store = Store(tmp_path / 'state')
    try:
        sid = str(uuid.uuid4())
        with store.batch():
            store.event(sid, 1, 'generation_adopted', {'pid': 1}, arrival_time=T + 100)
        record = {'native_uuid': sid, 'generation': 1, 'last_activity_at': T + 50}
        assert syncer.rederive(SimpleNamespace(store=store, root=store.root, syncer=None), record) is False
        assert record['last_activity_at'] == T + 50
    finally:
        store.db.close()
