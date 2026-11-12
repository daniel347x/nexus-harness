"""The host's call-timing sidecar (claude_headless/call_timing.py): request start, first output and stream end
of each primary model call, one line at message_stop; a backlog read or an unwritable line drops the timing,
never a turn. Bounded waits here are fixture budgets, not host deadlines."""
import asyncio
import json
from datetime import datetime, timezone

from claude_headless import channels
from claude_headless.call_timing import TIMING_DIR, CallTimings
from test_claude_headless_host import setup, teardown

T = 1_794_000_000.0
SID = '33333333-3333-4333-8333-333333333333'


def call_frames(mid='msg_A', at=T, requesting=True, ttft=600):
    frames = [({'type': 'system', 'subtype': 'status', 'status': 'requesting'}, at)] if requesting else []
    return frames + [
        ({'type': 'stream_event', 'api_message_id': mid, 'ttft_ms': ttft,
          'event': {'type': 'message_start', 'message': {'id': mid, 'usage': {'input_tokens': 2,
              'cache_read_input_tokens': 9000, 'cache_creation_input_tokens': 10}}}}, at + .7),
        ({'type': 'stream_event', 'api_message_id': mid,
          'event': {'type': 'content_block_start', 'content_block': {'type': 'thinking'}}}, at + .75),
        ({'type': 'stream_event', 'api_message_id': mid,
          'event': {'type': 'content_block_delta', 'delta': {'type': 'thinking_delta'}}}, at + 2),
        ({'type': 'stream_event', 'api_message_id': mid,
          'event': {'type': 'content_block_start', 'content_block': {'type': 'tool_use'}}}, at + 3),
        ({'type': 'stream_event', 'api_message_id': mid,
          'event': {'type': 'message_delta', 'usage': {'output_tokens': 300}}}, at + 9),
        ({'type': 'stream_event', 'api_message_id': mid, 'event': {'type': 'message_stop'}}, at + 9.5),
    ]


def lines(root):
    return [json.loads(line) for path in sorted((root / TIMING_DIR).glob('*.jsonl'))
            for line in path.read_text().splitlines()]


def feed(timings, frames, offset=None, backlog_end=0):
    for event, at in frames:
        timings.observe(event, at, offset, backlog_end)


def test_one_line_per_primary_call_with_its_clocks_in_the_stop_days_file(tmp_path):
    timings = CallTimings(tmp_path, SID, 2)
    feed(timings, call_frames())
    assert lines(tmp_path) == [{'mid': 'msg_A', 'sid': SID, 'generation': 2, 'requested_at': T,
        'started_at': T + .7, 'ttft_ms': 600, 'first_output_at': T + .75, 'stopped_at': T + 9.5}]
    day = datetime.fromtimestamp(T + 9.5, timezone.utc).strftime('%Y-%m-%d')
    assert [p.name for p in (tmp_path / TIMING_DIR).iterdir()] == [day + '.jsonl']


def test_agent_child_frames_neither_time_nor_disturb_the_primary_call(tmp_path):
    timings = CallTimings(tmp_path, SID, 1)
    frames = call_frames()
    child = [({**event, 'parent_tool_use_id': 'toolu_child'}, at) for event, at in call_frames('msg_child')]
    feed(timings, frames[:3] + child + frames[3:])
    assert [line['mid'] for line in lines(tmp_path)] == ['msg_A']
    assert lines(tmp_path)[0]['first_output_at'] == T + .75


def test_a_retry_after_a_broken_stream_carries_only_native_ttft(tmp_path):
    timings = CallTimings(tmp_path, SID, 1)
    broken = [frame for frame in call_frames('msg_broken')  # stopped with no message_delta, as on 2.1.300
              if (frame[0].get('event') or {}).get('type') != 'message_delta']
    feed(timings, broken)
    timings.observe({'type': 'system', 'subtype': 'api_retry', 'attempt': 1}, T + 10)
    feed(timings, call_frames('msg_retry', T + 11, requesting=False, ttft=450))
    first, second = lines(tmp_path)
    assert (first['mid'], first['requested_at']) == ('msg_broken', T)
    assert (second['mid'], second['requested_at'], second['ttft_ms']) == ('msg_retry', None, 450)


def test_a_turn_result_clears_a_request_that_never_streamed(tmp_path):
    timings = CallTimings(tmp_path, SID, 1)
    timings.observe({'type': 'system', 'subtype': 'status', 'status': 'requesting'}, T - 50)
    timings.observe({'type': 'result', 'subtype': 'error_during_execution'}, T - 40)
    feed(timings, call_frames(requesting=False))
    assert lines(tmp_path)[0]['requested_at'] is None


def test_backlog_frames_carry_no_live_time_so_their_call_is_dropped(tmp_path):
    timings = CallTimings(tmp_path, SID, 1)
    frames = call_frames('msg_backlog')
    feed(timings, frames[:4], offset=100, backlog_end=500)
    feed(timings, frames[4:], offset=600, backlog_end=500)
    timings.observe(*call_frames('msg_late_start')[0], 100, 500)  # a backlog `requesting` is no start
    feed(timings, call_frames('msg_late_start')[1:], offset=700, backlog_end=500)
    feed(timings, call_frames('msg_live', T + 20), offset=800, backlog_end=500)
    assert [(line['mid'], line['requested_at']) for line in lines(tmp_path)] == [
        ('msg_late_start', None), ('msg_live', T + 20)]


def test_an_unwritable_or_absent_folder_drops_the_line_and_never_raises(tmp_path):
    (tmp_path / TIMING_DIR).write_text('a file where the folder belongs')
    timings = CallTimings(tmp_path, SID, 1)
    feed(timings, call_frames())
    assert timings.call is None
    timings = CallTimings(None, SID, 1)
    feed(timings, call_frames())
    timings.observe({'type': 'stream_event', 'event': None}, T)  # malformed frames are not its business either
    timings.observe({'type': 'stream_event', 'event': {'type': 'message_stop'}}, 'not a time')


def test_a_channel_reader_marks_bytes_already_written_at_start_and_at_rewind(tmp_path):
    path = tmp_path / 'stdout.bin'
    path.write_bytes(b'0123456789')
    reader = channels.Reader(object(), path, 4)
    try:
        assert reader.backlog_end == 10
        with path.open('ab') as stream:
            stream.write(b'abcde')
        reader.reset(4)
        assert reader.backlog_end == 15
    finally:
        channels.os.close(reader.fd)


def test_host_frames_write_the_sidecar_and_respect_the_reader_backlog(tmp_path):
    async def scenario():
        host, serving, client, row, session = await setup(tmp_path)
        try:
            offset = 10**9
            def frame(event, at):
                nonlocal offset
                data = json.dumps(event).encode()
                with session.store.batch():
                    session.frame(data, offset, len(data) + 1, arrival_time=at)
                offset += len(data) + 1
            for event, at in call_frames('msg_host'):
                frame(event, at)
            assert lines(host.root) == [{'mid': 'msg_host', 'sid': session.sid, 'generation': session.generation,
                'requested_at': T, 'started_at': T + .7, 'ttft_ms': 600, 'first_output_at': T + .75,
                'stopped_at': T + 9.5}]
            assert session.record['last_completed_model_call']['message_id'] == 'msg_host'
            session.process.stdout.backlog_end = 2 * 10**9  # as a channel reader adopting written bytes
            for event, at in call_frames('msg_backlog', T + 30):
                frame(event, at)
            assert [line['mid'] for line in lines(host.root)] == ['msg_host']
        finally:
            await teardown(host, serving)
    asyncio.run(scenario())
