"""P2 [ap:DSXMTG] §4.5, H2.2: deny, effective calls, and one complete per-execution scan."""
import asyncio
import copy
import json
from pathlib import Path
import threading
from types import SimpleNamespace

import pytest

from claude_headless import antigravity
from claude_headless.agy_context import Transcript
from claude_headless.agy_shadow import ShadowStore, shadow_view
from claude_headless.antigravity import Native, Runtime
from claude_headless.store import Store
from test_agy_context import model_row, record_at, source_at


@pytest.fixture
def seat(tmp_path):
    store = Store(tmp_path / 'host')
    host = SimpleNamespace(store=store, changed=asyncio.Event(), syncer=None)
    runtime = Runtime(host)
    record = record_at(tmp_path)
    record.update(state='ready', setup_complete=True, own_turn='idle', fully_idle=True,
                  tasks={'coverage': 'complete', 'items': []}, wake_pending=False, pending_inputs=[])
    session = Native(runtime, record, 'fixture binding', None)
    runtime.sessions[session.sid] = session
    session.save()
    yield runtime, session
    store.db.close()


def card(session):
    from claude_headless.card_writer import neon_card
    return neon_card(session.record, source=session.transcript.source())


def planner(step=0):
    return model_row(step, tool_calls=[{'name': 'schedule', 'args': {'DurationSeconds': 60}}])


def pre(runtime, session, call_id='schedule-1'):
    payload = {'toolCall': {'id': call_id, 'name': 'schedule', 'args': {'DurationSeconds': 60}}}
    return asyncio.run(runtime.pre_tool(session, payload, json.dumps(payload), {}, 'hook-1'))


def test_a_denied_pre_tool_use_is_not_effective_when_the_deny_is_honoured(seat, monkeypatch):
    runtime, session = seat
    monkeypatch.setattr(antigravity, 'SCHEDULE_DENY_HONOURED', True, raising=False)
    answer = json.loads(pre(runtime, session))
    assert answer == {'decision': 'deny', 'reason':
                      'native schedule is not available to harness seats; wake through background waits'}
    pre(runtime, session)
    assert session.record['schedule_denied'] == [
        {'tool_call_id': 'schedule-1', 'generation': 1, 'hook_cursor': 'hook-1'}]
    assert session.record.get('native_schedules', []) == []


def test_a_post_tool_use_is_effective_and_keeps_its_source(seat):
    _runtime, session = seat
    call = {'id': 'schedule-1', 'name': 'schedule', 'args': {'DurationSeconds': 60}}
    antigravity.note_schedule(session.record, call, 1, 'post-1', source='hook')
    antigravity.note_schedule(session.record, call, 1, 'post-2', source='hook')
    kept = session.record['native_schedules']
    assert len(kept) == 1 and kept[0]['source'] == 'hook'
    assert card(session)['schedule']['calls'][0]['source'] == 'hook'


def test_an_unhonoured_deny_is_effective(seat, monkeypatch):
    runtime, session = seat
    monkeypatch.setattr(antigravity, 'SCHEDULE_DENY_HONOURED', False, raising=False)
    pre(runtime, session)
    assert len(session.record['native_schedules']) == 1
    assert session.record['native_schedules'][0]['source'] == 'hook'


def test_a_planner_row_retains_typed_tool_names(seat, tmp_path):
    _runtime, session = seat
    reference = source_at(tmp_path, session.record, [planner()])
    session.transcript.observe(reference)
    assert session.transcript.rows()[0]['tool_names'] == ['schedule']


def test_two_requests_against_one_denial_give_one_effective_call(seat, tmp_path, monkeypatch):
    runtime, session = seat
    monkeypatch.setattr(antigravity, 'SCHEDULE_DENY_HONOURED', True, raising=False)
    session.record['schedule_scan'] = {'requests': {}, 'prefix_through': -1, 'live_from': None}
    reference = source_at(tmp_path, session.record, [planner(), planner(1)])
    runtime.reconcile_owned(session.view(reference))
    pre(runtime, session)
    result = card(session)['schedule']
    assert result['coverage'] == 'complete' and result['denied'] == 1
    assert result['calls'] == [
        {'key': 'transcript:1:0', 'generation': 1, 'kind': 'unknown', 'source': 'transcript'}]


def test_a_request_before_its_pre_tool_use_is_never_latched(seat, tmp_path, monkeypatch):
    runtime, session = seat
    monkeypatch.setattr(antigravity, 'SCHEDULE_DENY_HONOURED', True, raising=False)
    session.record['schedule_scan'] = {'requests': {}, 'prefix_through': -1, 'live_from': None}
    reference = source_at(tmp_path, session.record, [planner()])
    runtime.reconcile_owned(session.view(reference))
    assert len(card(session)['schedule']['calls']) == 1
    assert not session.record.get('native_schedules')
    pre(runtime, session)
    assert card(session)['schedule']['calls'] == []


def test_an_unscanned_generation_has_unknown_coverage(seat):
    _runtime, session = seat
    session.record.pop('schedule_scan', None)
    assert card(session)['schedule']['coverage'] == 'unknown'


def capture(session, generation, rows, *, attached_from=None, attached_step=None):
    run = Path(session.record['run_dir']).parent / f'generation-{generation}'
    run.mkdir(parents=True, exist_ok=True)
    path = run / f'transcript-{generation}.bin'
    raw = b''.join((json.dumps(row) + '\n').encode() for row in rows)
    path.write_bytes(raw)
    source = {'generation': generation, 'offset': len(raw), 'last_step': rows[-1]['step_index'] if rows else -1,
              'capture_path': str(path)}
    if attached_from is not None:
        source.update(attached_from_generation=attached_from, attached_prior_last_step=attached_step)
    session.store.agy_put('source', session.sid, source, generation)
    return path


@pytest.mark.parametrize('capture_state', ['present', 'missing', 'short', 'empty', 'no source'])
def test_an_earlier_generation_is_scanned_from_its_retained_transcript(seat, capture_state):
    runtime, session = seat
    path = capture(session, 1, [] if capture_state == 'empty' else [planner()])
    if capture_state == 'missing':
        path.unlink()
    elif capture_state == 'short':
        path.write_bytes(b'')
    elif capture_state == 'no source':
        session.store.db.execute("DELETE FROM agy_records WHERE kind='source' AND host_uuid=?", (session.sid,))
        session.store.db.commit()
    session.record.update(generation=2, generation_history=[{'generation': 1}])
    session.record['schedule_scan'] = {'requests': {}, 'prefix_through': -1,
                                       'live_from': 0 if capture_state in ('empty', 'no source') else 1}
    session.transcript = Transcript(session.store, session.record)
    session.save()
    asyncio.run(runtime.scan_schedule_prefix(session))
    result = card(session)['schedule']
    assert result['coverage'] == ('unknown' if capture_state in ('missing', 'short') else 'complete')
    assert len(result['calls']) == (1 if capture_state == 'present' else 0)
    if result['calls']:
        assert result['calls'][0]['generation'] == 1


def test_the_current_generation_prefix_is_scanned(seat, tmp_path):
    runtime, session = seat
    capture(session, 1, [planner(), model_row(1)])
    # This is a resident pre-H2 generation: no live accounting has run on its earlier rows.
    session.save()
    asyncio.run(runtime.scan_schedule_prefix(session))
    assert session.record['schedule_scan']['requests'] == {'0': 1}
    assert session.record['schedule_scan']['prefix_through'] == 1
    assert card(session)['schedule']['coverage'] == 'complete'


def test_overlapping_captures_keep_the_origin_generation(seat):
    runtime, session = seat
    capture(session, 1, [planner()])
    capture(session, 2, [planner(), planner(1)], attached_from=1, attached_step=0)
    capture(session, 3, [planner(), planner(1), planner(2)], attached_from=2, attached_step=1)
    session.record['generation'] = 3
    session.transcript = Transcript(session.store, session.record)
    session.save()
    asyncio.run(runtime.scan_schedule_prefix(session))
    assert session.record['schedule_scan']['requests'] == {'0': 1, '1': 2, '2': 3}


def test_a_rerun_never_counts_twice(seat, tmp_path):
    runtime, session = seat
    session.record['schedule_scan'] = {'requests': {}, 'prefix_through': -1, 'live_from': None}
    reference = source_at(tmp_path, session.record, [planner(), planner(1)])
    runtime.reconcile_owned(session.view(reference))
    before = copy.deepcopy(session.record['schedule_scan'])
    assert before['requests'] == {'0': 1, '1': 1}
    assert before['live_from'] == 0
    runtime.reconcile_owned(session.view(reference))
    assert session.record['schedule_scan'] == before
    shadow = ShadowStore(session.store.root / 'host.sqlite3')
    try:
        record = shadow.agy_get('execution', session.sid)
        view = shadow_view(shadow, record, reference)
        runtime.reconcile_owned(view)
        assert record['schedule_scan'] == before
    finally:
        shadow.close()


def test_a_lost_earlier_capture_stays_unknown_even_when_a_later_capture_overlaps_it(seat):
    runtime, session = seat
    capture(session, 1, [planner()]).unlink()
    capture(session, 2, [planner(), planner(1)], attached_from=1, attached_step=0)
    session.record['generation'] = 2
    session.transcript = Transcript(session.store, session.record)
    session.save()
    asyncio.run(runtime.scan_schedule_prefix(session))
    assert session.record['schedule_scan']['lost'] == [1]
    assert card(session)['schedule']['coverage'] == 'unknown'


def test_a_prefix_merge_preserves_a_live_request_added_during_the_scan(seat, monkeypatch):
    runtime, session = seat
    session.record['schedule_scan'] = {'requests': {'4': 1}, 'prefix_through': -1, 'live_from': 4}

    async def threaded(function, *args, **kwargs):
        session.record['schedule_scan']['requests']['5'] = 1
        return {'requests': {'0': 1}, 'prefix_through': 3, 'lost': []}

    monkeypatch.setattr(asyncio, 'to_thread', threaded)
    asyncio.run(runtime.scan_schedule_prefix(session))
    assert session.record['schedule_scan']['requests'] == {'0': 1, '4': 1, '5': 1}
    assert session.record['schedule_scan']['prefix_through'] == 3


def test_the_prefix_parser_runs_off_the_loop(seat, monkeypatch):
    runtime, session = seat
    parser, threads = antigravity._scan_schedule_prefix, []

    def measured(*args):
        threads.append(threading.get_ident())
        return parser(*args)

    monkeypatch.setattr(antigravity, '_scan_schedule_prefix', measured)
    asyncio.run(runtime.scan_schedule_prefix(session))
    assert threads and threads[0] != threading.get_ident()


def test_legacy_normalized_rows_are_not_claimed_as_live_coverage(seat):
    runtime, session = seat
    session.store.agy_put('native', session.sid, {
        'generation': 1, 'status': 'DONE', 'normalized': {
            'step_index': 0, 'type': 'PLANNER_RESPONSE', 'source': 'MODEL', 'cursor': 'legacy',
            'content_texts': []}}, 'legacy')
    reference = {'conversationId': session.record['native_session_id']}
    runtime.reconcile_owned(session.view(reference))
    assert session.record['schedule_scan']['live_from'] is None
    assert card(session)['schedule']['coverage'] == 'unknown'
