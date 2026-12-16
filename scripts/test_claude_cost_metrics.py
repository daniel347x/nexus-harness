"""Line F's metrics (claude_headless/metrics.py) behind K0's hooks: per-verb counters and the slow-step recorder.

Offline: an in-process host on a private socket, no session launched. Waits here are fixture budgets.
"""
import asyncio
import json
import os
import time

import pytest

from claude_headless import metrics as metrics_module
from claude_headless.client import Client
from claude_headless.host import Host
from claude_headless.metrics import BUCKETS_MS, Metrics, StepRecorder, VerbCounters, bucket_p, render
import _test_u3_host_fixture


def builder(run_dir, **kwargs):
    raise AssertionError('no session is launched in these tests')


async def until(predicate):
    async def poll():
        while not predicate():
            await asyncio.sleep(.01)
    await asyncio.wait_for(poll(), 30)  # fixture budget only


async def serving_host(tmp_path):
    # A private, schema-complete union store: a host adopts from `engine.sqlite3`, never from the live one.
    store = _test_u3_host_fixture.open_union_engine_store()
    host = Host(tmp_path / 'state', tmp_path / 'host.sock', engine_store=store, launch_builder=builder)
    serving = asyncio.create_task(host.serve())
    await until(lambda: host.socket_path.exists())
    return host, serving


async def stop(host, serving):
    serving.cancel()
    await asyncio.gather(serving, return_exceptions=True)
    host.store.db.close()
    host.engine_store.db.close()
    os.close(host.host_lock)


def test_verb_counters_count_time_buckets_and_reply_sizes():
    metrics = Metrics()
    verbs = metrics.verbs

    async def run():
        for size in (10, 300, 20):
            token = metrics.begin({'method': 'list'})
            assert verbs.inflight[asyncio.current_task()] == 'list'
            metrics.end(token, size, True)
        metrics.end(metrics.begin({'method': 'state'}), None, False)  # the reply could not be written
        metrics.end(metrics.begin({'method': 7}), 5, True)  # not a verb name
        # The task keeps its last verb until its connection ends, so a stall in the reply's own step names it.
        assert verbs.inflight[asyncio.current_task()] == '(invalid)'
        metrics.release()
        assert not verbs.inflight
    asyncio.run(run())
    rows = {row['verb']: row for row in metrics.health()['verbs']['rows']}
    assert rows['list']['count'] == 3 and rows['list']['errors'] == 0
    assert rows['list']['reply_max_bytes'] == 300 and rows['list']['reply_total_bytes'] == 330
    assert rows['list']['p99_ms'] == 1 and sum(rows['list']['buckets']) == 3  # sub-millisecond requests
    assert rows['state']['errors'] == 1 and rows['state']['lost_replies'] == 1 and rows['state']['reply_total_bytes'] == 0
    assert rows['(invalid)']['count'] == 1


def test_verb_names_are_bounded():
    verbs = VerbCounters()

    async def run():
        for index in range(metrics_module.VERB_KINDS + 5):
            verbs.end(verbs.begin({'method': f'made-up-{index}'}), 1, False)
    asyncio.run(run())
    names = {row['verb'] for row in verbs.view()}
    assert len(names) == metrics_module.VERB_KINDS + 1 and '(other)' in names


def test_bucket_percentiles():
    buckets = [0] * (len(BUCKETS_MS) + 1)
    assert bucket_p(buckets, .99) is None
    buckets[0], buckets[5] = 98, 2  # 98 under 1 ms, 2 between 20 and 50 ms
    assert bucket_p(buckets, .5) == 1 and bucket_p(buckets, .99) == 50
    buckets[-1] = 100
    assert bucket_p(buckets, .99) == f'>{BUCKETS_MS[-1]}'


def test_step_recorder_names_a_blocking_step_and_ignores_other_loops():
    recorder = StepRecorder(threshold_ms=30)

    async def blocking_step():
        time.sleep(.06)  # holds the loop's thread: one step of about 60 ms

    async def quick_step():
        await asyncio.sleep(0)

    async def run():
        assert recorder.install(asyncio.get_running_loop())
        await asyncio.create_task(blocking_step())
        for _ in range(20):
            await asyncio.create_task(quick_step())
        recorder.uninstall()
    asyncio.run(run())
    assert recorder.available is True
    assert recorder.stalls == 1 and recorder.longest['ms'] >= 55
    assert recorder.longest['step'].endswith('blocking_step')
    assert recorder.steps > 20 and recorder.busy >= .055
    view = recorder.view(uptime=1)
    assert view['by_step'][0]['count'] == 1 and view['recent'][0]['step'].endswith('blocking_step')

    async def unwatched():
        time.sleep(.01)
    asyncio.run(unwatched())  # a loop no recorder was installed for is never timed
    assert recorder.stalls == 1


def test_step_recorder_unavailable_never_raises(monkeypatch):
    recorder = StepRecorder()
    monkeypatch.setattr(metrics_module, '_ORIGINAL_RUN', None)
    handle_run = asyncio.events.Handle.__dict__['_run']
    monkeypatch.delattr(asyncio.events.Handle, '_run')
    try:
        assert recorder.install(object()) is False
        assert recorder.available is False and 'missing' in recorder.reason
    finally:
        asyncio.events.Handle._run = handle_run  # monkeypatch restores it too; explicit for the loops below


def test_host_health_carries_verbs_and_a_named_slow_step(tmp_path, monkeypatch):
    from claude_headless.antigravity import Runtime  # drain is a kept host verb's own handler

    real = Runtime.drain

    async def slow_drain(self, **kwargs):
        time.sleep(.06)  # one drain answer holding the thread for about 60 ms
        return await real(self, **kwargs)

    async def run():
        host, serving = await serving_host(tmp_path)
        try:
            assert isinstance(host.metrics, Metrics) and host.serve_parts and host.health_parts
            client = Client(host.socket_path)
            first = await client.acall('health')
            assert first['verbs']['rows'] == [] and first['slow_steps']['available'] is True
            for _ in range(3):
                await client.acall('drain')
            monkeypatch.setattr(Runtime, 'drain', slow_drain)
            await client.acall('drain')
            with pytest.raises(Exception):
                await client.acall('no-such-verb')
            return await client.acall('health')
        finally:
            await stop(host, serving)
    health = asyncio.run(run())
    rows = {row['verb']: row for row in health['verbs']['rows']}
    assert rows['health']['count'] == 1 and rows['health']['reply_max_bytes'] > 1000
    assert rows['drain']['count'] == 4 and rows['drain']['max_ms'] >= 55 and rows['drain']['errors'] == 0
    assert rows['no-such-verb']['errors'] == 1
    steps = health['slow_steps']
    stalls = [entry for entry in steps['recent'] if entry.get('verb') == 'drain']
    assert stalls and stalls[-1]['step'] == 'Host.connection' and stalls[-1]['ms'] >= 55, steps['recent']
    assert steps['busy_fraction'] is not None and steps['stalls'] >= 1
    text = render(health)
    assert 'verb' in text and 'drain' in text and 'Host.connection [drain]' in text


def test_render_for_a_host_without_metrics():
    assert 'predates them' in render({'host_pid': 1, 'socket_path': '/x', 'load': {}})


def test_oc_claude_health_prints_the_table(monkeypatch, capsys):
    """``health`` prints the whole JSON document; the table is ``metrics.render`` of that same document."""
    import oc_claude
    metrics = Metrics()

    async def one():
        metrics.end(metrics.begin({'method': 'list'}), 1234, True)
    asyncio.run(one())
    health = {'host_pid': 7, 'socket_path': '/rig/h.sock', 'load': {'loop_lag_ms_max_60s': 3.0}, **metrics.health()}

    class Connection:
        pass
    connection = Connection()
    connection.health = health
    monkeypatch.setattr(oc_claude, 'connect', lambda **kwargs: connection)
    assert oc_claude.main(['health']) == 0
    printed = json.loads(capsys.readouterr().out)
    assert printed['host_pid'] == 7
    list_row = {row['verb']: row for row in printed['verbs']['rows']}['list']
    assert list_row['count'] == 1 and list_row['reply_total_bytes'] == 1234
    assert 'slow_steps' in printed
    # --json is the same document, and the table a human wants is the renderer's view of it.
    assert oc_claude.main(['health', '--json']) == 0
    assert json.loads(capsys.readouterr().out) == printed
    text = render(health)
    assert 'pid 7' in text and 'list' in text and '1,234' in text


def test_the_table_shows_the_readers_hand_offs(monkeypatch, capsys):
    """Line B's hand-off counts ride in health.reader (item 37: the front door's requests never reach the verbs
    table): the table shows them, a failed fork says so, and --json carries them."""
    import oc_claude
    metrics = Metrics()
    reader = {'mode': 'on', 'state': 'serving', 'pid': 41, 'fork_parent_pid': 40, 'fork_parent': 'alive',
              'restarts': 1, 'queued': 3, 'held': 2, 'running': 5, 'sending': 1, 'in_flight': 4, 'handed_off': 12345,
              'refused': {'not_running': 7, 'not_answering': 2048, 'one_request': 1}, 'answered': 9999, 'busy': 300,
              'cut': 2, 'dropped': {'slow': 16, 'gone': 64, 'idle': 0}, 'later_refused': 0, 'held_peak': 9,
              'spawn_failed': 0, 'children': {'projector': {'state': 'serving', 'pid': 42, 'restarts': 0}}}
    health = {'host_pid': 7, 'socket_path': '/rig/h.sock', 'load': {}, **metrics.health(), 'reader': reader}
    text = render(health)
    for shown in ('Reader: serving', 'pid 41', 'restarts 1', 'handed off 12,345', 'not running 7',
                  'not answering 2,048', 'answered 9,999', 'busy 300', 'dropped slow 16 / gone 64', 'in flight 4',
                  'child projector: serving'):
        assert shown in text, (shown, text)
    failed = render({**health, 'reader': {'mode': 'on', 'state': 'failed', 'error': 'OSError: no fork'}})
    assert 'Reader: failed this run (OSError: no fork)' in failed

    class Connection:
        pass
    connection = Connection()
    connection.health = health
    monkeypatch.setattr(oc_claude, 'connect', lambda **kwargs: connection)
    assert oc_claude.main(['health', '--json']) == 0
    assert '"handed_off": 12345' in capsys.readouterr().out
