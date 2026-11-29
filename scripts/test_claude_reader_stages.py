"""Where a read's time goes (line B leg 4, [ap:BQKQDF] 131): ``health.reader.stages`` times every answered request's
stages per kind (``reader.STAGES``: the core's front door to the caller hanging up), cumulative across a restarted
front, and a scratch host's trace (``CLAUDE_HOST_READER_TRACE``) names each request's caller and its stamps.

Scratch hosts run on their own socket and ext4 state root, started the real way and stopped by exact pid.
"""
import json
import os
import signal

from claude_headless import reader
from test_claude_reader_kit import call, exchange, health, seed_events, serving, start_host, stop_host, until

TIMED = ('door', 'transit', 'queue', 'to_worker', 'run', 'from_worker', 'send', 'drain', 'answer', 'total')


def _answers(sock, kind):
    rows = (health(sock)['reader']['stages']['by_kind'].get(kind) or {}).get('total') or []
    return sum(rows)


def test_each_answered_request_is_timed_by_stage_and_kind_across_a_restarted_front(tmp_path, monkeypatch):
    root, sock, trace = tmp_path / 'state', tmp_path / 'h.sock', tmp_path / 'trace'
    trace.mkdir()
    seed_events(root, 200)
    monkeypatch.setenv('CLAUDE_HOST_READER_TRACE', str(trace))
    first = start_host(root, sock, queries=2)
    try:
        stages = first['reader']['stages']
        assert reader.TRACE_ENV == 'CLAUDE_HOST_READER_TRACE'
        assert stages['order'] == list(reader.STAGES) and stages['bounds_ms'] == list(reader.STAGE_BOUNDS_MS)
        for _ in range(5):
            assert json.loads(exchange(sock, {'method': 'replay', 'params': {'limit': 10}}))['ok']
        until(lambda: _answers(sock, 'replay') == 5, timeout=10)
        stages = health(sock)['reader']['stages']
        replay = stages['by_kind']['replay']
        # Every stage of every answered replay is counted once; replay is no Catalog verb, so it has no flush.
        assert {stage: sum(replay[stage]) for stage in TIMED} == dict.fromkeys(TIMED, 5), replay
        assert 'flush' not in replay and stages['answers'] >= 5 and stages['held'] == 0
        summary = reader.stage_summary(stages)['replay']
        assert summary['total']['n'] == 5 and summary['total']['p99'] in reader.STAGE_BOUNDS_MS
        # A phase's own requests: the delta from an earlier view.
        before = stages
        assert json.loads(exchange(sock, {'method': 'replay', 'params': {'limit': 1}}))['ok']
        until(lambda: _answers(sock, 'replay') == 6, timeout=10)
        assert reader.stage_summary(health(sock)['reader']['stages'], before)['replay']['total']['n'] == 1

        # A killed front's histograms stay counted: a new front adds to them.
        front = health(sock)['reader']['pid']
        os.kill(front, signal.SIGKILL)
        until(lambda: (lambda link: serving(link) and link['pid'] != front)(health(sock)['reader']), timeout=15)
        assert call(sock, 'replay', limit=1)['events']
        until(lambda: _answers(sock, 'replay') == 7, timeout=10)

        # The trace: one line per answered request, its caller's pid (this test) and its every stamp, in order.
        lines = [json.loads(line) for path in sorted(trace.iterdir()) for line in path.read_text().splitlines()]
        heads = [line for line in lines if 'front_pid' in line]
        timed = [line for line in lines if line.get('kind') == 'replay']
        assert {line['front_pid'] for line in heads} == {front, health(sock)['reader']['pid']}
        assert len(timed) == 7 and {line['peer'] for line in timed} == {os.getpid()}
        for line in timed:
            stamps = [line[key] for key in ('took', 'at', 'received', 'gave', 'began', 'ended', 'answered', 'written',
                                            'closed')]
            assert stamps == sorted(stamps) and line['bytes'] > 0 and not line['held'], line
    finally:
        stop_host(sock)
