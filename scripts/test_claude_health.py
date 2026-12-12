"""U4.5 committed health counters and quiet load facts; synthetic stores only."""
import asyncio
import json
from pathlib import Path
import tempfile

import pytest

from test_claude_rows_backfill import close, host_at


def test_health_load_is_additive_and_uses_existing_bound_receipt_instant(tmp_path):
    from claude_headless.client import Client
    from claude_headless.host import Host
    from test_claude_headless_host import auth, builder, until
    async def scenario():
        with tempfile.TemporaryDirectory(prefix='lag-') as sockets:
            host = Host(tmp_path / 'state', Path(sockets) / 'h.sock', builder, auth)
            serving = None
            try:
                before = await host.dispatch({'method': 'health'})
                assert before['load']['startup']['bound_at'] is None
                load = (await host.dispatch({'method': 'health'}))['load']
                assert set(load) == {'loop_lag_ms_max_60s', 'rows_behind_sets', 'rows_behind_events',
                                     'startup', 'wal_bytes', 'free_bytes', 'sessions_held', 'sessions_running'}
                assert load['sessions_held'] == load['sessions_running'] == 0   # nothing launched in this fixture
                assert load['rows_behind_sets'] in (None, 0) and load['rows_behind_events'] in (None, 0)  # unknown or none queued
                assert before['load']['loop_lag_ms_max_60s'] == 0
                serving = asyncio.create_task(host.serve())
                await until(lambda: host.start_receipt.get('phase') == 'bound')
                reply = await Client(host.socket_path).acall('health')
                receipt = json.loads((host.root / 'host-start-receipt.json').read_text())
                assert reply['load']['startup']['bound_at'] == receipt['observed_at']
                assert receipt['phase'] == 'bound'
                assert all(type(reply['load']['startup'][key]) in (int, float) and
                    reply['load']['startup'][key] >= 0 for key in ('store_open_ms', 'migrate_ms', 'reconstruct_ms'))
                assert type(reply['load']['wal_bytes']) is int and reply['load']['wal_bytes'] >= 0
                assert type(reply['load']['free_bytes']) is int and reply['load']['free_bytes'] > 0
                bound = reply['load']['startup']['bound_at']
                host.publish_start_receipt('ready')
                assert host.load_health()['startup']['bound_at'] == bound
                reply['load']['startup'].clear()
                assert host.load_health()['startup']['bound_at'] == bound
            finally:
                if serving is not None:
                    serving.cancel()
                    await asyncio.gather(serving, return_exceptions=True)
                close(host)
    asyncio.run(scenario())


def test_startup_names_first_stream_end_seed_and_ordinary_second_start(tmp_path):
    from test_claude_forget import ended
    host = host_at(tmp_path)
    try:
        record = ended(host, owner='unknown', state='ownership_unknown')  # unproved: startup walks it
        host.store.event(record['native_uuid'], 1, 'ignored')
        close(host)
        host = host_at(tmp_path)
        first = host.load_health()['startup']
        assert first['stream_ends_seeded'] == 3  # stdout/stderr/stdin, each in the reconstruct transaction.
        assert (first['reconstructed'], first['finished_skipped']) == (1, 0)
        assert first['bound_at'] is None
        close(host)
        host = host_at(tmp_path)
        second = host.load_health()['startup']
        assert second['stream_ends_seeded'] == 0
        # Proved gone by its walk: settled, so the start by index does not even read it (line E, [ap:BQKQDF] 95).
        assert (second['reconstructed'], second['finished_skipped'], second['walk']) == (0, 0, 'index')
        assert all(second[key] >= 0 for key in ('store_open_ms', 'migrate_ms', 'reconstruct_ms'))
    finally:
        close(host)


def test_loop_lag_ticker_reports_wake_lateness_and_expires_old_maximum(tmp_path, monkeypatch):
    import claude_headless.host as module
    host = host_at(tmp_path)
    now, wakes = [0.0], []
    try:
        assert module.LOOP_LAG_TICK_SECONDS == 1 and module.LOOP_LAG_WINDOW_SECONDS == 60
        host.monotonic = lambda: now[0]
        async def sleep(delay):
            wakes.append(delay)
            assert delay == 1
            if len(wakes) == 4:
                raise asyncio.CancelledError()
            now[0] += delay + (2.25 if len(wakes) == 1 else .125)
        monkeypatch.setattr(module.asyncio, 'sleep', sleep)
        with pytest.raises(asyncio.CancelledError):
            asyncio.run(host.measure_loop_lag())
        assert host.load_health()['loop_lag_ms_max_60s'] == 2250
        now[0] = 64
        assert host.load_health()['loop_lag_ms_max_60s'] == 125
        now[0] = 66
        assert host.load_health()['loop_lag_ms_max_60s'] == 0
        # Load never changes a control/list's semantics, even with a large observed stall.
        assert asyncio.run(host.dispatch({'method': 'list', 'params': {'all': True}})) == []
    finally:
        close(host)


def test_serve_owns_and_cancels_the_single_lag_ticker_at_shutdown(tmp_path):
    from claude_headless.host import Host
    from test_claude_headless_host import auth, builder, until
    async def scenario():
        with tempfile.TemporaryDirectory(prefix='lag-') as sockets:
            host = Host(tmp_path / 'state', Path(sockets) / 'h.sock', builder, auth)
            serving = asyncio.create_task(host.serve())
            try:
                await until(lambda: host.loop_lag_task is not None)
                await asyncio.sleep(0)
                assert not host.loop_lag_task.done()
                assert host.loop_lag_samples == host.loop_lag_samples.__class__()
            finally:
                serving.cancel()
                await asyncio.gather(serving, return_exceptions=True)
                assert host.loop_lag_task.cancelled()
                assert host.supervisor_task.done()
                # The inline rows-backfill worker is retired in file mode; when absent there is nothing to cancel.
                assert host.rows_backfill_task is None or host.rows_backfill_task.done()
                close(host)
    asyncio.run(scenario())
