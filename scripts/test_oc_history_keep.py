"""P4 S1: Keep retention, the activation clock and the App-independent sweep."""
from dataclasses import replace
from datetime import datetime
import json
import os
from pathlib import Path
import shlex
import sys
from types import SimpleNamespace

import pytest

import history_capture_units as units
import history_trim as t
import oc_history as h
from test_oc_history import (CC, MS, OC, SID, archive_env, fake_oc_delete, isolated_settings,  # noqa: F401
                             mark_snapshot, trim_env, trim_rows, unmigrate_mark_store)

DAY = 86_400_000
ROOT = Path(__file__).resolve().parents[1]
REAL_SEND_KEEP_PLAN = getattr(h, '_send_keep_plan', None)


@pytest.fixture(autouse=True)
def no_manager_notice(monkeypatch):
    # A normal sweep fixture never steers a real Manager. The delivery test below
    # replaces the real sender's public dependencies instead.
    monkeypatch.setattr(h, '_send_keep_plan', lambda plan, **kw: 'delivered', raising=False)
    monkeypatch.setattr(h, 'tripwire_halt', lambda: None)


@pytest.mark.parametrize('sealed_at,since', [(MS - 8 * DAY, MS - 6 * DAY),
                                           (MS - 6 * DAY, MS - 8 * DAY)])
def test_keep_clock_uses_the_later_of_the_seal_and_activation(trim_env, sealed_at, since):
    e = trim_env
    h.meta_set(e.con, 'keep_rule_since', since)
    eligible_at = max(sealed_at, since) + 7 * DAY

    def plan(at):
        return t.plan(at, con=e.con, sources=e.sources, host=e.host,
                           workflowy_factory=lambda: e.wf, pins=e.pins,
                           ledger={'ABC123': {'sealed_at': sealed_at, 'seal': '[ap:SEALED]'}})

    before = plan(eligible_at - 1)
    assert before['programs'][0]['eligible_at'] == eligible_at
    assert not before['eligible'] and {r['rule'] for r in trim_rows(before).values()} == {'R2'}
    assert set(plan(eligible_at)['eligible']) == {CC, OC}
    assert h.meta_get(e.con, 'keep_rule_since') == str(since)


@pytest.mark.parametrize('seal_days', [1, 14])
def test_activation_grace_is_seven_days_even_when_the_seal_age_is_overridden(trim_env, seal_days):
    e = trim_env
    h.meta_set(e.con, 'keep_rule_since', MS - 6 * DAY)
    ledger = {'ABC123': {'sealed_at': MS - 40 * DAY, 'seal': '[ap:SEALED]'}}

    def plan(at):
        return t.plan(at, con=e.con, sources=e.sources, host=e.host,
                           workflowy_factory=lambda: e.wf, pins=e.pins, ledger=ledger,
                           older_than_days=seal_days)

    assert plan(MS)['programs'][0]['eligible_at'] == MS + DAY
    assert plan(MS)['eligible'] == []
    assert set(plan(MS + DAY)['eligible']) == {CC, OC}


def test_keep_or_a_program_star_holds_the_program_and_the_marks_are_unchanged(trim_env):
    e = trim_env
    e.pins.set('program:ABC123')
    before = mark_snapshot()
    plan = e.plan()
    assert plan['eligible'] == []
    assert plan['programs'][0]['exclusion'] == {
        'rule': 'R4', 'reason': 'program is starred', 'blocked_by': 'program:ABC123'}
    assert plan['summary']['checks']['held_units'] == 1
    assert mark_snapshot() == before
    e.pins.mark('program:ABC123', 'keep')
    before = mark_snapshot()
    plan = e.plan()
    assert plan['eligible'] == []
    assert plan['programs'][0]['exclusion'] == {
        'rule': 'R4', 'reason': 'program is kept', 'blocked_by': 'program:ABC123'}
    assert plan['summary']['checks']['held_units'] == 1
    assert mark_snapshot() == before
    e.pins.set('program:ABC123', False)
    assert set(e.plan()['eligible']) == {CC, OC}
    from engine.mark import MarkMigrationPendingError
    unmigrate_mark_store()   # the store stops being readable: the plan fails closed, never trims
    with pytest.raises(MarkMigrationPendingError):
        e.plan()


def test_first_sweep_starts_the_clock_not_the_capture_or_a_dry_run(trim_env, monkeypatch):
    e = trim_env
    monkeypatch.setattr(h, 'now_ms', lambda: MS)
    before = mark_snapshot()
    e.run(dry_run=True)
    h.capture(e.con, sources=e.sources, telemetry=e.telemetry)
    assert h.meta_get(e.con, 'keep_rule_since') is None
    h.meta_set(e.con, 'seals_backfilled_at', MS)
    calls = fake_oc_delete(e, monkeypatch)
    cfg = replace(h.oc_history_settings.load(), trim_enabled=True)
    result = h.sweep(e.con, cfg, sources=e.sources, telemetry=e.telemetry,
                     workflowy_factory=lambda: e.wf, host=e.host, pins=e.pins)
    assert h.meta_get(e.con, 'keep_rule_since') == str(MS)
    assert h.meta_get(e.con, 'keep_rule_card_at') == str(MS)
    assert result['trim']['deleted'] == [] and calls == []
    assert result['trim']['plan']['programs'][0]['eligible_at'] == MS + 7 * DAY
    monkeypatch.setattr(h, 'now_ms', lambda: MS + 7 * DAY)
    result = h.sweep(e.con, cfg, sources=e.sources, telemetry=e.telemetry,
                     workflowy_factory=lambda: e.wf, host=e.host, pins=e.pins)
    assert result['trim']['deleted'] == [OC] and calls == [SID]
    assert h.meta_get(e.con, 'keep_rule_since') == str(MS)
    assert mark_snapshot() == before


def test_first_keep_plan_is_sent_once_and_a_failed_delivery_is_not_marked(trim_env, monkeypatch):
    e = trim_env
    clock, notices = {'at': MS}, []
    monkeypatch.setattr(h, 'now_ms', lambda: clock['at'])
    h.meta_set(e.con, 'seals_backfilled_at', MS)
    cfg = replace(h.oc_history_settings.load(), trim_enabled=True)

    def send(plan, **kwargs):
        notices.append(plan)
        return 'delivered' if len(notices) > 1 else 'failed'

    monkeypatch.setattr(h, '_send_keep_plan', send, raising=False)
    for day in range(3):
        clock['at'] = MS + day * DAY
        h.sweep(e.con, cfg, sources=e.sources, telemetry=e.telemetry,
                workflowy_factory=lambda: e.wf, host=e.host, pins=e.pins)
        if day == 0:
            assert h.meta_get(e.con, 'keep_rule_card_at') is None
    assert len(notices) == 2
    assert h.meta_get(e.con, 'keep_rule_card_at') == str(MS + DAY)


def test_the_real_notice_uses_only_the_existing_manager_delivery(trim_env, monkeypatch, capsys):
    import oc_managers
    import oc_steer

    seen = []
    messages = {}
    from engine.room import Room
    monkeypatch.setattr(Room, 'open', classmethod(lambda cls: SimpleNamespace(
        store=SimpleNamespace(close=lambda: None),
        mail_get=lambda *a, **k: ({'ok': True, 'data': messages['row']} if messages else
                                {'ok': False, 'error': {'code': 'not_found'}}))))
    state = {'current': {'number': '999'}, 'programs_ask': {'id': None}}

    async def manager_state(*, who, env):
        assert who == {'kind': 'session', 'label': 'History Keep plan'} and env == {}
        return state

    async def send(args, text, handle, *, who, state):
        assert args.archive_notice is True and args.live_recipient_only is True
        assert args.file == '-' and handle == args.manager
        seen.append(text)
        assert args.mail_key == 'history:keep-plan:1'
        messages['row'] = {'id': 42, 'state': 'delivered'}
        args.on_dispatch({'backend': 'mail', 'mail_id': 42})
        return 0

    monkeypatch.setattr(oc_managers, 'manager_state', manager_state)
    monkeypatch.setattr(oc_steer, 'run_manager', send)
    assert callable(REAL_SEND_KEEP_PLAN)
    assert REAL_SEND_KEEP_PLAN(trim_env.plan(), delivery={'attempt_seq': 1, 'mail_id': None}) == 'delivered'
    assert len(seen) == 1 and 'Please put this first dated plan to Dan' in seen[0]
    assert 'Eligibility date' in seen[0] and '[ap:ABC123]' in seen[0] and 'bytes' in seen[0]
    assert capsys.readouterr().out == ''


def test_sweep_records_trim_counts_and_an_atomic_daily_status(trim_env, monkeypatch):
    e = trim_env
    monkeypatch.setattr(h, 'now_ms', lambda: MS)
    h.meta_set(e.con, 'seals_backfilled_at', MS)
    h.meta_set(e.con, 'keep_rule_since', MS - 8 * DAY)
    h.meta_set(e.con, 'keep_rule_card_at', MS - 8 * DAY)
    fake_oc_delete(e, monkeypatch)
    cfg = replace(h.oc_history_settings.load(), trim_enabled=True)
    replaced, original = [], os.replace

    def atomic(source, destination):
        if Path(destination).name == 'trim-status.json':
            value = json.loads(Path(source).read_text())
            assert value['ok'] and Path(source).parent == Path(destination).parent
            replaced.append(value)
        return original(source, destination)

    monkeypatch.setattr(h.os, 'replace', atomic)
    result = h.sweep(e.con, cfg, sources=e.sources, telemetry=e.telemetry,
                     workflowy_factory=lambda: e.wf, host=e.host, pins=e.pins)
    assert result['trim']['deleted'] == [OC]
    assert h.meta_get(e.con, 'last_trim_at') == str(MS)
    counts = json.loads(h.meta_get(e.con, 'last_trim'))
    assert counts == {'trimmed': 1, 'held': {}, 'failed': 0}
    value = json.loads((Path(cfg.archive_path).parent / 'trim-status.json').read_text())
    assert value == replaced[-1] and value['trimmed'] == 1 and value['held'] == {} and value['failed'] == 0
    assert value['ok'] is True and value['error'] is None
    for key in ('at', 'last_trim_at', 'last_sweep_at'):
        assert datetime.fromisoformat(value[key].replace('Z', '+00:00')).utcoffset().total_seconds() == 0
    report = h.status(cfg)
    assert report['last_trim_at'] == str(MS) and json.loads(report['last_trim']) == counts


def test_a_failed_sweep_publishes_failed_status_without_a_false_completion(trim_env, monkeypatch):
    e = trim_env
    monkeypatch.setattr(h, 'now_ms', lambda: MS)

    def fail(*args, **kwargs):
        raise OSError('fixture archive failed')

    monkeypatch.setattr(h, 'archive', fail)
    cfg = h.oc_history_settings.load()
    with pytest.raises(OSError, match='fixture archive failed'):
        h.sweep(e.con, cfg, sources=e.sources)
    value = json.loads((Path(cfg.archive_path).parent / 'trim-status.json').read_text())
    assert value['ok'] is False and 'fixture archive failed' in value['error']
    assert value['last_sweep_at'] is None and value['last_trim_at'] is None
    assert h.meta_get(e.con, 'last_sweep_at') is None and h.meta_get(e.con, 'last_trim_at') is None


def test_sweep_cleans_only_day_old_hidden_original_temps(trim_env, monkeypatch):
    e = trim_env
    monkeypatch.setattr(h, 'now_ms', lambda: MS)
    h.meta_set(e.con, 'seals_backfilled_at', MS)
    cfg = h.oc_history_settings.load()
    folder = Path(cfg.originals_dir) / '2026-10'
    folder.mkdir(parents=True)
    values = {'.old.tar.gz-killed.tmp': MS - 2 * DAY, '.fresh.tar.gz-active.tmp': MS - DAY + 1,
              'ordinary.tmp': MS - 2 * DAY, 'original.tar.gz': MS - 2 * DAY}
    for name, at in values.items():
        path = folder / name
        path.write_bytes(b'original evidence')
        os.utime(path, (at / 1000, at / 1000))
    h.sweep(e.con, cfg, sources=e.sources, telemetry=e.telemetry)
    assert not (folder / '.old.tar.gz-killed.tmp').exists()
    assert all((folder / name).read_bytes() == b'original evidence' for name in values if not name.startswith('.old'))


def test_sweep_is_a_persistent_idle_oneshot_and_the_app_scheduler_is_removed():
    service = (units.HERE / 'systemd/oc-history-sweep.service').read_text()
    timer = (units.HERE / 'systemd/oc-history-sweep.timer').read_text()
    assert 'Type=oneshot' in service and 'TimeoutStartSec=14400' in service
    assert 'IOSchedulingClass=idle' in service and 'history sweep' in service
    assert 'Persistent=true' in timer and 'OnCalendar=daily' in timer
    assert not (ROOT / 'transcription-pane/history_sweep.py').exists()
    assert not (ROOT / 'transcription-pane/tests/test_history_sweep.py').exists()
    assert 'HistorySweep' not in (ROOT / 'transcription-pane/server.py').read_text()


def test_installer_table_has_capture_sweep_and_the_census():
    assert units.UNIT_PAIRS == (
        ('oc-history-capture.service', 'oc-history-capture.timer'),
        ('oc-history-sweep.service', 'oc-history-sweep.timer'),
        ('oc-census.service', 'oc-census.timer'))


def test_the_timer_command_trims_scratch_history_without_the_app(trim_env, monkeypatch, capsys):
    e = trim_env
    monkeypatch.setattr(h, 'now_ms', lambda: MS)
    h.meta_set(e.con, 'seals_backfilled_at', MS)
    h.meta_set(e.con, 'keep_rule_since', MS - 8 * DAY)
    h.meta_set(e.con, 'keep_rule_card_at', MS - 8 * DAY)
    cfg = replace(h.oc_history_settings.load(), trim_enabled=True)
    monkeypatch.setattr(h.oc_history_settings, 'load', lambda: cfg)
    monkeypatch.setattr(h, 'Sources', lambda: e.sources)
    monkeypatch.setattr(h, 'Telemetry', lambda metrics: e.telemetry)
    actual = t.run
    monkeypatch.setattr(t, 'run', lambda *a, **kw: actual(
        *a, **{**kw, 'host': e.host, 'pins': e.pins, 'workflowy_factory': lambda: e.wf}))
    calls = fake_oc_delete(e, monkeypatch)
    service = (units.HERE / 'systemd/oc-history-sweep.service').read_text()
    command = shlex.split(next(line.removeprefix('ExecStart=') for line in service.splitlines()
                               if line.startswith('ExecStart=')))
    assert command[-2:] == ['history', 'sweep']
    app_modules = {name: sys.modules.get(name) for name in ('server', 'history_sweep')}
    assert h.main(command[-1:]) == 0
    assert all(sys.modules.get(name) is module for name, module in app_modules.items())
    assert calls == [SID]
    assert e.con.execute('SELECT pruned_at FROM sessions WHERE key=?', (OC,)).fetchone()[0] is not None
    assert json.loads(capsys.readouterr().out)['trim']['deleted'] == 1
