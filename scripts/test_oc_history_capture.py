"""History's 15-minute capture and its run lock (oc.sh history capture, plan [ap:UT4IK9] §3.4).

Synthetic sources only, through test_oc_history's fixtures (tempfile folders and the OC_SESSION_HISTORY_CONFIG
override): no live transcript, host, API, archive, export folder or Library is read or written.
"""
from dataclasses import replace
import fcntl
import json
import os
from pathlib import Path
import re
import threading

import pytest

import history_trim as t
import oc_history as h
from test_oc_history import (CC, MS, OC, FakeSources, FakeTelemetry, archive_env, body, fake_oc_delete,  # noqa: F401
                             isolated_settings, oc_error, oc_info, record, trim_env)

SYSTEMD = Path(__file__).resolve().parent / 'systemd'


def settings():
    return h.oc_history_settings.load()


def capture(e, monkeypatch, capsys, sources=None):
    """One `oc.sh history capture` through main, on the fixture's sources; (exit code, its one stdout record)."""
    monkeypatch.setattr(h, 'Sources', lambda: sources or e.sources)
    monkeypatch.setattr(h, 'Telemetry', lambda metrics: e.telemetry)
    code = h.main(['capture'])
    lines = [line for line in capsys.readouterr().out.splitlines() if line.startswith('history capture ')]
    assert len(lines) == 1
    return code, json.loads(lines[0].removeprefix('history capture '))


def meta(con):
    return dict(con.execute('SELECT key,value FROM meta').fetchall())


def hold_lock(holder):
    """Another process's hold on History's run lock: an independent open file description, as flock sees it."""
    path = Path(settings().lock_dir) / h.HISTORY_LOCK_NAME
    path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(path, os.O_RDWR | os.O_CREAT, 0o600)
    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    os.ftruncate(fd, 0)
    os.pwrite(fd, json.dumps(holder).encode(), 0)
    return fd


def blocked(sources):
    """Sources whose OpenCode list waits for release: a run caught inside its lock."""
    entered, release = threading.Event(), threading.Event()
    original = sources.opencode_sessions

    def wait_then_list():
        entered.set()
        assert release.wait(20)
        return original()
    sources.opencode_sessions = wait_then_list
    return entered, release


def test_capture_copies_open_conversations_the_sweep_leaves_for_later(archive_env, monkeypatch, capsys):
    e = archive_env
    monkeypatch.setattr(h, 'now_ms', lambda: MS + 60000)   # both conversations were active a minute ago
    h.meta_set(e.con, 'seals_backfilled_at', MS)
    swept = h.sweep(e.con, sources=e.sources, telemetry=e.telemetry)
    assert swept['archived'] == 0 and swept['skipped'] == 2   # the daily sweep keeps its 24-hour idle rule
    code, summary = capture(e, monkeypatch, capsys)
    assert code == 0 and summary['state'] == 'ok' and summary['archived'] == 2 and summary['failed'] == 0
    assert summary['source_counts'] == {'claude': 1, 'subagents': 0, 'opencode': 1}
    assert {r[0] for r in e.con.execute('SELECT key FROM sessions')} == {CC, OC}
    code, summary = capture(e, monkeypatch, capsys)
    assert code == 0 and summary['archived'] == 0 and summary['unchanged'] == 2   # equal witnesses write nothing
    with e.path.open('ab') as f:
        f.write((json.dumps(record('user', 'still talking')) + '\n').encode())
    code, summary = capture(e, monkeypatch, capsys)
    assert summary['archived'] == 1 and body(e.con, CC)[-1]['text'] == 'still talking'


def test_capture_writes_no_image_seal_trim_plan_or_last_sweep_at(archive_env, monkeypatch, capsys):
    e = archive_env

    def forbidden(name):
        return lambda *a, **kw: pytest.fail(f'the capture called {name}')
    for name in ('finish_archive_run', 'export_archive', 'backfill_seals', 'refresh_seals'):
        monkeypatch.setattr(h, name, forbidden(name))
    for name in ('run', 'plan', '_write_plan', '_write_originals'):
        monkeypatch.setattr(t, name, forbidden(name))
    monkeypatch.setattr(h.oc_seal_ledger, 'append', forbidden('oc_seal_ledger.append'))
    code, summary = capture(e, monkeypatch, capsys)
    assert code == 0 and summary['archived'] == 2
    s = settings()
    assert not Path(s.export_dir).exists() and not Path(s.originals_dir).exists()   # no image, no full original
    assert not list(Path(s.archive_path).parent.glob('prune-plan-*.json'))
    written = meta(e.con)
    assert not {'last_sweep_at', 'last_sweep', 'last_export_at', 'seals_backfilled_at'} & set(written)
    assert {'last_capture_at', 'last_capture', 'capture_incomplete'} <= set(written)
    assert e.con.execute('SELECT count(*) FROM sessions WHERE pruned_at IS NOT NULL').fetchone()[0] == 0


def test_the_archive_verb_still_fails_on_a_half_written_line_with_the_reason_capture_reads(archive_env, monkeypatch, capsys):
    """Today's behaviour, unchanged: IncompleteTranscript lands in failures and the verb exits 1."""
    e = archive_env
    h.meta_set(e.con, 'seals_backfilled_at', MS)
    with e.path.open('ab') as f:
        f.write(b'{"type":"user","uuid":"late"')
    monkeypatch.setattr(h, 'Sources', lambda: e.sources)
    monkeypatch.setattr(h, 'Telemetry', lambda metrics: e.telemetry)
    assert h.main(['archive', '--session', CC]) == 1
    result = json.loads(capsys.readouterr().out)
    assert result['failures'] == [{'key': CC, 'reason': 'incomplete-last-line'}]


def test_a_half_written_last_line_is_a_skip_the_next_run_takes(archive_env, monkeypatch, capsys):
    e = archive_env
    line = (json.dumps(record('user', 'late prompt')) + '\n').encode()
    with e.path.open('ab') as f:
        f.write(line[:25])
    code, summary = capture(e, monkeypatch, capsys)
    assert code == 0 and summary['state'] == 'ok' and summary['failed'] == 0
    assert summary['incomplete'] == 1 and summary['incomplete_ids'] == [CC] and summary['archived'] == 1   # OpenCode
    assert e.con.execute('SELECT count(*) FROM sessions WHERE key=?', (CC,)).fetchone()[0] == 0
    assert list(json.loads(meta(e.con)['capture_incomplete'])) == [CC]
    with e.path.open('ab') as f:
        f.write(line[25:])
    code, summary = capture(e, monkeypatch, capsys)
    assert code == 0 and summary['archived'] == 1 and summary['incomplete'] == 0
    assert h.stored_turns(e.con, CC)[1][-1]['text'] == 'late prompt'
    assert json.loads(meta(e.con)['capture_incomplete']) == {}


def test_a_last_line_that_stays_half_written_fails_the_capture(archive_env, monkeypatch, capsys):
    e = archive_env
    clock = {'now': MS}
    monkeypatch.setattr(h, 'now_ms', lambda: clock['now'])
    with e.path.open('ab') as f:
        f.write(b'{"type":"user","uuid":"torn"')
    assert capture(e, monkeypatch, capsys)[0] == 0
    clock['now'] += 15 * 60000
    code, summary = capture(e, monkeypatch, capsys)   # unchanged since the last run: the writer stopped mid-line
    assert code == 1 and summary['state'] == 'failed' and summary['incomplete'] == 0
    assert summary['failures'][0]['ids'] == [CC] and 'unchanged since the last capture' in summary['failures'][0]['reason']
    assert h.status(settings())['capture_state'] == 'failed'
    # Still growing, still torn: a skip, until it has been torn for an hour.
    with e.path.open('ab') as f:
        f.write(b',"more":"')
    clock['now'] += 15 * 60000
    code, summary = capture(e, monkeypatch, capsys)
    assert code == 0 and summary['incomplete'] == 1
    with e.path.open('ab') as f:
        f.write(b'still')
    clock['now'] += h.CAPTURE_TORN_LIMIT_MS
    code, summary = capture(e, monkeypatch, capsys)
    assert code == 1 and summary['failures'][0]['reason'].startswith('incomplete-last-line since ')


@pytest.mark.parametrize('fault', ['host', 'opencode', 'projects'])
def test_a_source_the_capture_cannot_read_is_a_failure_never_nothing_changed(archive_env, monkeypatch, capsys, fault):
    e = archive_env
    sources = e.sources
    if fault == 'host':
        sources.host_error = 'host unavailable'
    elif fault == 'opencode':
        def down():
            raise OSError('connection refused')
        sources.opencode_sessions = down
    else:
        sources = FakeSources(e.tmp / 'no-such-projects', e.sources.infos, e.sources.messages, e.sources.records)
    code, summary = capture(e, monkeypatch, capsys, sources)
    assert code == 1 and summary['state'] == 'failed' and summary['failed'] >= 1
    assert h.status(settings())['capture_state'] == 'failed'


def test_a_conversation_deleted_by_its_owner_mid_run_is_gone_not_a_failure(archive_env, monkeypatch, capsys):
    e = archive_env

    def deleted_after_the_list(sid):   # a throwaway session, deleted between the list and its message read
        e.sources.infos = []
        raise oc_error(404)
    monkeypatch.setattr(e.sources, 'opencode_messages', deleted_after_the_list)
    code, summary = capture(e, monkeypatch, capsys)
    assert code == 0 and summary['state'] == 'ok' and summary['failed'] == 0
    assert summary['gone'] == 1 and summary['gone_ids'] == [OC] and summary['archived'] == 1   # the Claude one
    # A read error on a session that still exists stays a failure.
    e.sources.infos = [oc_info()]

    def broken(sid):
        raise oc_error(500)
    monkeypatch.setattr(e.sources, 'opencode_messages', broken)
    code, summary = capture(e, monkeypatch, capsys)
    assert code == 1 and summary['gone'] == 0 and summary['failures'][0]['ids'] == [OC]


def test_status_shows_the_last_capture_and_a_stopped_one(archive_env, monkeypatch, capsys):
    e = archive_env
    assert h.status(settings())['capture_state'] == 'never'
    clock = {'now': MS}
    monkeypatch.setattr(h, 'now_ms', lambda: clock['now'])
    assert capture(e, monkeypatch, capsys)[0] == 0
    report = h.status(settings())
    assert report['capture_state'] == 'ok' and report['capture_age_minutes'] == 0
    assert report['last_capture_at'] == str(MS) and json.loads(report['last_capture'])['archived'] == 2
    clock['now'] += (h.CAPTURE_STALE_MINUTES + 1) * 60000
    assert h.status(settings())['capture_state'] == 'stale'


def test_capture_summary_keeps_existing_phase_timings_without_host_payloads():
    result = {
        'state': 'ok', 'duration_seconds': 123.456,
        'metrics': {'host_seconds': 1.234, 'opencode_seconds': 2.345,
                    'telemetry_seconds': 100.567, 'host_calls': [{'large': 'payload'}]},
    }
    summary = h.capture_summary(result)
    assert summary['timing_seconds'] == {'host': 1.23, 'opencode': 2.35, 'telemetry': 100.57}
    assert 'host_calls' not in summary
    assert h.capture_summary({'state': 'ok', 'duration_seconds': 0})['timing_seconds'] == {}


def test_capture_finishes_while_a_sweeps_archive_is_still_blocked(archive_env, monkeypatch, capsys):
    e = archive_env
    h.meta_set(e.con, 'seals_backfilled_at', MS)
    sweep_sources = FakeSources(e.tmp / 'projects', e.sources.infos, e.sources.messages, e.sources.records)
    entered, release = blocked(sweep_sources)
    outcome = {}

    def run_sweep():
        con = h.open_archive(settings().archive_path)
        try:
            outcome['result'] = h.sweep(con, sources=sweep_sources, telemetry=FakeTelemetry())
        except BaseException as error:  # noqa: BLE001 — reported by the assertion below
            outcome['error'] = error
        finally:
            con.close()
    thread = threading.Thread(target=run_sweep)
    thread.start()
    try:
        assert entered.wait(20)
        code, summary = capture(e, monkeypatch, capsys)
        assert code == 0 and summary['state'] == 'ok' and summary['archived'] == 2
        assert 'last_capture_at' in meta(e.con) and 'last_sweep_at' not in meta(e.con)
        assert thread.is_alive() and not release.is_set()  # capture did not wait for maintenance
    finally:
        release.set()
        thread.join(20)
    assert 'error' not in outcome and outcome['result']['unchanged'] == 2 and outcome['result']['failed'] == 0
    assert 'last_sweep_at' in meta(e.con)
    code, summary = capture(e, monkeypatch, capsys)   # released: the next run captures
    assert code == 0 and summary['state'] == 'ok' and summary['unchanged'] == 2


def test_sweep_runs_beside_capture_but_still_honors_a_legacy_run_lock(archive_env, monkeypatch, capsys):
    e = archive_env
    h.meta_set(e.con, 'seals_backfilled_at', MS)
    capture_sources = FakeSources(e.tmp / 'projects', e.sources.infos, e.sources.messages, e.sources.records)
    entered, release = blocked(capture_sources)
    monkeypatch.setattr(h, 'Sources', lambda: capture_sources)
    monkeypatch.setattr(h, 'Telemetry', lambda metrics: e.telemetry)
    outcome = {}
    thread = threading.Thread(target=lambda: outcome.setdefault('code', h.main(['capture'])))
    thread.start()
    try:
        assert entered.wait(20)
        result = h.sweep(e.con, sources=e.sources, telemetry=e.telemetry)
        assert thread.is_alive() and not release.is_set()
    finally:
        release.set()
        thread.join(20)
    assert outcome['code'] == 0 and result['failed'] == 0 and 'last_sweep_at' in meta(e.con)
    printed = capsys.readouterr()
    assert 'history sweep: waiting' not in printed.err
    assert json.loads(printed.out.removeprefix('history capture '))['state'] == 'ok'
    # A sweep that outwaits its limit exits 1, writes no last_sweep_at and is run again at the App's next check.
    e.con.execute("DELETE FROM meta WHERE key='last_sweep_at'")
    monkeypatch.setattr(h, 'HISTORY_LOCK_WAIT_SECONDS', 0.2)
    fd = hold_lock({'verb': 'capture', 'pid': 4242, 'since': '2026-11-24T06:10:00+00:00'})
    try:
        monkeypatch.setattr(h, 'Sources', lambda: e.sources)
        assert h.main(['sweep']) == 1
        out = json.loads(capsys.readouterr().out)
        assert 'the capture (pid 4242' in out['skipped'] and 'last_sweep_at' not in meta(e.con)
    finally:
        os.close(fd)


@pytest.mark.parametrize('via', ['prune', 'sweep'])
def test_capture_runs_at_a_trim_deletion_without_changing_the_trimmed_copy(trim_env, monkeypatch, capsys, via):
    e = trim_env
    h.meta_set(e.con, 'seals_backfilled_at', MS)
    h.meta_set(e.con, 'keep_rule_since', MS - 8 * 86400000)
    h.meta_set(e.con, 'keep_rule_card_at', MS - 8 * 86400000)
    seen = []

    def capture_at_the_deletion(sid):   # the timer's capture is another process: here, another thread
        thread = threading.Thread(target=lambda: seen.append(capture(e, monkeypatch, capsys)))
        thread.start()
        thread.join(20)
    fake_oc_delete(e, monkeypatch, after=capture_at_the_deletion)
    if via == 'prune':
        result = e.run()
    else:
        result = h.sweep(e.con, replace(settings(), trim_enabled=True), sources=e.sources, telemetry=e.telemetry,
                         workflowy_factory=lambda: e.wf, host=e.host, pins=e.pins)['trim']
    assert result['deleted'] == [OC] and not result['failures']
    (code, summary), = seen
    assert code == 0 and summary['state'] == 'ok'
    assert e.con.execute('SELECT pruned_at FROM sessions WHERE key=?', (OC,)).fetchone()[0] is not None
    assert capture(e, monkeypatch, capsys)[1]['state'] == 'ok'   # released after the run


def test_a_real_prune_waits_for_the_lock_and_a_dry_run_does_not(trim_env, monkeypatch, capsys):
    e = trim_env
    monkeypatch.setattr(h, 'HISTORY_LOCK_WAIT_SECONDS', 0.2)
    fd = hold_lock({'verb': 'capture', 'pid': 4242, 'since': 'now'})
    try:
        assert e.run(dry_run=True)['plan']['eligible']   # a dry run only reads: no lock
        with pytest.raises(h.HistoryBusy, match=r'the capture \(pid 4242'):
            e.run()
        assert e.con.execute('SELECT count(*) FROM sessions WHERE pruned_at IS NOT NULL').fetchone()[0] == 0
    finally:
        os.close(fd)

    def busy(**kw):
        raise h.HistoryBusy({'verb': 'capture', 'pid': 7, 'since': 'now'})
    monkeypatch.setattr(t, 'run', busy)
    assert h.main(['prune']) == 1
    assert 'nothing was trimmed: run the same command again' in capsys.readouterr().out


def test_the_lock_is_never_on_a_mounted_windows_drive(tmp_path):
    with pytest.raises(RuntimeError, match='flock is unreliable'):
        with h.history_lock(replace(settings(), lock_dir='/mnt/e/no-such-history-lock-dir'), 'capture'):
            pytest.fail('locked on /mnt')
    assert not Path('/mnt/e/no-such-history-lock-dir').exists()


def test_the_units_run_the_capture_five_minutes_before_each_15_minute_backup():
    service = (SYSTEMD / 'oc-history-capture.service').read_text(encoding='utf-8')
    timer = (SYSTEMD / 'oc-history-capture.timer').read_text(encoding='utf-8')
    backup = (SYSTEMD / 'wsl-backup-15m.timer').read_text(encoding='utf-8')
    assert set(re.findall(r'@[A-Z_]+@', service)) == {'@USER@', '@HOME@', '@OC_SH@'} and not re.findall('@', timer)
    assert 'ExecStart=/bin/bash "@OC_SH@" history capture\n' in service and 'Type=oneshot' in service
    assert int(re.search(r'TimeoutStartSec=(\d+)', service).group(1)) < 15 * 60
    assert re.search(r'^OnCalendar=\*:10/15$', timer, re.M) and re.search(r'^OnCalendar=\*:0/15$', backup, re.M)
    assert 'Persistent=true' in timer
