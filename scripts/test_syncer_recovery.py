"""C20 host-side fault injection: actual durability worker, bounded recovery and independent watch retirement."""
import asyncio
import os
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from claude_headless import channels, syncer
from test_claude_syncer_group import hosted, launch, mode  # noqa: F401
from test_claude_headless_host import until


def test_slow_cycle_keeps_running_and_retires_watches_without_tick(tmp_path, mode):
    mode('group')
    async def scenario():
        async with hosted(tmp_path) as host:
            session = await launch(host, tmp_path)
            sync = host.syncer
            sync.hold.set()
            with host.store.deferred():
                session.event('fixture pending durability')
            waiter = asyncio.create_task(sync.durable())
            await asyncio.sleep(.03)
            sync.last_cycle = time.monotonic() - 6
            sync._tick()
            assert sync.state == 'running' and sync.mode == 'group'
            assert sync.syncer_lag and sync.durability_degraded and not waiter.done()
            # An exact detached generation watch, retired directly while the durability worker is held.
            run = tmp_path / 'state' / 'retired' / 'g000001'
            run.mkdir(parents=True)
            path = run / 'stdout.bin'
            path.write_bytes(b'tail')
            reader = SimpleNamespace(path=path, offset=4, fd=os.open(path, os.O_RDONLY), at_end=None)
            assert sync.watch(reader)
            outcome = sync.release_session_watches('cc-retired', 1, reader_ids=[id(reader)], timeout_s=.05)
            assert outcome == {'retired': 1, 'remaining': 0, 'busy': False}
            os.close(reader.fd)
            sync.hold.clear()
            await asyncio.wait_for(waiter, 5)
            await until(lambda: not sync.syncer_lag and not sync.durability_degraded)
    asyncio.run(scenario())


def test_actual_worker_death_recovers_three_times_then_fails_barriers(tmp_path, mode, monkeypatch):
    mode('group')
    async def scenario():
        async with hosted(tmp_path) as host:
            sync = host.syncer
            real = sync._cycle
            remaining = 3
            def broken(woke=None):
                nonlocal remaining
                if remaining:
                    remaining -= 1
                    raise OSError('injected worker death')
                return real(woke)
            monkeypatch.setattr(sync, '_cycle', broken)
            sync._kick()
            await until(lambda: sync.worker_restarts == 3 and sync.cycles > 0)
            await asyncio.wait_for(sync.durable(), 5)
            def dies(woke=None):
                raise OSError('injected exhausted worker')
            monkeypatch.setattr(sync, '_cycle', dies)
            with host.store.deferred():
                host.store.meta_set('fixture pending durability', {'value': 1})
            pending = asyncio.create_task(sync.durable())
            sync._kick()
            await until(lambda: sync.state == 'unhealthy')
            assert sync.worker_restarts == 3 and sync.host_durability_unhealthy
            with pytest.raises(OSError, match='host_durability_unhealthy'):
                await pending
            with pytest.raises(OSError, match='host_durability_unhealthy'):
                await sync.durable()
            assert sync.mode == 'group' and sync.durability_health()['state'] == 'unhealthy'
    asyncio.run(scenario())


def test_busy_watch_waits_on_condition_and_generation_isolation(tmp_path, mode):
    mode('group')
    async def scenario():
        async with hosted(tmp_path) as host:
            sync = host.syncer
            readers = []
            for gen in (1, 2):
                run = host.root / 'retired' / f'g{gen:06d}'
                run.mkdir(parents=True)
                path = run / 'stderr.bin'
                path.write_bytes(b'x')
                reader = SimpleNamespace(path=path, offset=1, fd=os.open(path, os.O_RDONLY), at_end=None)
                sync.watch(reader)
                readers.append(reader)
            entry = sync.entries[id(readers[0])]
            with sync.lock:
                entry.busy = True
            began = time.monotonic()
            got = sync.release_session_watches('retired', 1, timeout_s=.01)
            assert got == {'retired': 0, 'remaining': 1, 'busy': True}
            assert time.monotonic() - began < .2
            def release():
                time.sleep(.02)
                with sync.watch_condition:
                    entry.busy = False
                    sync.watch_condition.notify_all()
            thread = threading.Thread(target=release)
            thread.start()
            got = sync.release_session_watches('retired', 1, timeout_s=.2)
            thread.join()
            assert got == {'retired': 1, 'remaining': 0, 'busy': False}
            assert id(readers[1]) in sync.entries
            sync.release_session_watches('retired', 2)
            for reader in readers:
                os.close(reader.fd)
    asyncio.run(scenario())
