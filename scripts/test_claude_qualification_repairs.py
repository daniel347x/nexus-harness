"""Contained rev-4 qualification repairs; fake native peers and no live service/model."""
import asyncio
from copy import deepcopy
import errno
import os
import sqlite3
from pathlib import Path
from types import SimpleNamespace

import pytest

from test_claude_channels import running, until
from test_claude_restart_warm import warm, invoke
from claude_headless import restart, restart_state
import oc_claude_restart as queue


@pytest.mark.parametrize('on_channels', [True, False], ids=['channels', 'pipes'])
@pytest.mark.parametrize('kind', ['enospc', 'sqlite_full', 'sqlite_full_extended', 'sqlite_io', 'io',
                                  'sqlite_busy', 'sqlite_busy_snapshot', 'sqlite_locked'])
def test_only_actual_channel_full_disk_or_lock_errors_release_without_a_zero_tick(tmp_path, on_channels, kind):
    async def scenario():
        async with running(tmp_path, proof=on_channels) as (host, session):
            if kind.startswith('sqlite_'):
                error = sqlite3.OperationalError('fixture storage failure, not matched by its words')
                error.sqlite_errorcode = {'sqlite_full': sqlite3.SQLITE_FULL,
                    'sqlite_full_extended': sqlite3.SQLITE_FULL | 0x100,
                    'sqlite_io': sqlite3.SQLITE_IOERR,
                    'sqlite_busy': sqlite3.SQLITE_BUSY,
                    'sqlite_busy_snapshot': sqlite3.SQLITE_BUSY | 0x200,  # a WAL writer's stale snapshot
                    'sqlite_locked': sqlite3.SQLITE_LOCKED}[kind]
            else:
                error = OSError(errno.ENOSPC if kind == 'enospc' else errno.EIO, 'fixture storage failure')
            full = kind in ('enospc', 'sqlite_full', 'sqlite_full_extended')
            busy = kind in ('sqlite_busy', 'sqlite_busy_snapshot', 'sqlite_locked')
            session.failed_storage(error)
            if on_channels and full:
                assert session.infrastructure_error == 'SpaceExhausted'
                assert session.channel_space_loss and session.process.paused
            elif on_channels and busy:
                assert session.infrastructure_error == 'StorageBusy' and session.process.paused
                assert not session.channel_space_loss  # nothing lost: the pause keeps every unread byte
            else:
                assert session.infrastructure_error == type(error).__name__
            volume = os.statvfs(host.root)
            assert volume.f_bavail * volume.f_frsize > 0
            host.channel_storage_tick()  # no zero-space tick has ever run
            if on_channels and full:
                assert not session.infrastructure_error and not session.process.paused
                assert session.record['retention_gap']['lost_bytes'] == {'stdout': None, 'stderr': None}
                assert session.record['protocol_attention']
                assert session.sid not in host.disk_full_sessions
            elif on_channels and busy:
                assert not session.infrastructure_error and not session.process.paused
                assert session.record['state'] != 'infrastructure_error'
                assert session.record['retention_gap']['infrastructure_error'] == 'StorageBusy'
                assert session.sid not in host.disk_full_sessions
            else:
                assert session.infrastructure_error == type(error).__name__
                session.clear_infrastructure_error('fixture explicit release, not a disk-full auto-release')
            await until(lambda: not session.infrastructure_error)
    asyncio.run(scenario())


def test_a_lock_still_held_at_the_tick_is_retried_quietly_then_released(tmp_path, monkeypatch):
    async def scenario():
        async with running(tmp_path) as (host, session):
            def busy(words):
                error = sqlite3.OperationalError(words)
                error.sqlite_errorcode = sqlite3.SQLITE_BUSY
                return error
            session.failed_storage(busy('database is locked'))
            assert session.infrastructure_error == 'StorageBusy'
            release, failures = session.clear_infrastructure_error, []
            monkeypatch.setattr(session, 'failed_storage', lambda error: failures.append(error))
            def still_locked(disposition):
                raise busy('database is locked')
            monkeypatch.setattr(session, 'clear_infrastructure_error', still_locked)
            host.channel_storage_tick()
            assert session.infrastructure_error == 'StorageBusy' and session.process.paused
            assert failures == []  # a store still locked is retried next tick, with no new incident
            monkeypatch.setattr(session, 'clear_infrastructure_error', release)
            host.channel_storage_tick()
            assert not session.infrastructure_error and not session.process.paused
    asyncio.run(scenario())


@pytest.mark.parametrize('request_id', ['warm-R', 'a-second-warm-request'])
def test_a_refused_warm_observer_reports_the_active_operations_effects(warm, request_id):
    h = warm
    invoke(h)
    with restart_state.journal(h.state_root) as owner:
        record = owner.read(h.operation_id)
        record['transition'].update(service={'state': 'starting'}, requested_transition='pending',
                                    host_stop_intended=True, phase='starting')
        owner.store.put('observer_recoveries', '', record, h.operation_id)
    before = restart_state.read_operations(h.state_root)
    kills, starts = deepcopy(h.kills), h.starts
    args = SimpleNamespace(warm=True, account=None, close_idle=False, notify_manager=False,
                           state_root=Path(h.state_root), socket_path=Path(h.client.socket_path))
    refusal = restart.RestartRefused('transition already in progress')
    report = restart.unadmitted_receipt(request_id, args, {'policy': 'none'}, refusal)
    assert report['operation_id'] == request_id and report['admitted'] is False and report['effects'] == []
    assert report['in_flight']['operation_id'] == h.operation_id
    assert any(e['kind'] == 'host_signal' for e in report['in_flight']['effects'])
    assert report['in_flight']['service']['state'] == 'starting'
    # The queue still parses the envelope under THIS request's ID; the popup observes the active one.
    text = queue.outcome_text(report, request_id)
    assert 'observing recorded operation warm-R' in text and 'still starting' in text
    assert '--status warm-R' in text and '--recover warm-R' in text
    assert 'before any host signal' not in text and 'original host was not replaced' not in text
    assert restart_state.read_operations(h.state_root) == before
    assert (h.kills, h.starts) == (kills, starts)


def test_an_unadmitted_warm_request_without_observation_does_not_infer_host_absence(tmp_path):
    args = SimpleNamespace(warm=True, account=None, close_idle=False, notify_manager=False,
                           state_root=tmp_path / 'absent-state', socket_path=tmp_path / 'absent.sock')
    report = restart.unadmitted_receipt('not-admitted', args, {'policy': 'none'}, RuntimeError('unavailable'))
    text = restart_state.warm_outcome_text(report)
    assert 'do not establish the current host state' in text
    assert 'original host was not replaced' not in text
    assert not args.state_root.exists()  # no Store initialization or other effect from observation
