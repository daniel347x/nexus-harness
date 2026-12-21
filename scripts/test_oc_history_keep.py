"""Sweep wires F2 3-step purge_sweep with attested blocking=True and no obsolete keep clock."""
import json
from copy import deepcopy
from pathlib import Path

import pytest

import history_trim
import oc_history as history
import oc_history_settings


def test_sweep_archives_exports_and_runs_f2_sweep_purges_with_attested_blocking(monkeypatch):
    settings = oc_history_settings.load()
    con = history.open_archive(settings.archive_path)
    calls = []
    lock_modes = []
    result = {'archived': 2, 'unchanged': 3, 'failed': 0, 'skipped': 0,
              'failures': [], 'source_failures': [], 'facts_error': [], 'unresolved': [],
              'incomplete': [], 'deferred': [], 'source_counts': {}, 'duration_seconds': 1.0}

    real_lock = history.history_lock

    def track_lock(cfg, verb, *, blocking=False):
        lock_modes.append((verb, blocking))
        return real_lock(cfg, verb, blocking=blocking)

    def archive(store, selection, **kwargs):
        assert store is con and selection == history.Selection()
        calls.append('archive')
        return dict(result)

    def export(store, config):
        assert store is con and config is settings
        calls.append('export')
        return {'exported': [], 'failures': []}

    def sweep_purges(**kwargs):
        assert kwargs['_lock_held'] is True
        calls.append('sweep_purges')
        return {
            'recovered': [],
            'purged': [{'target': 'cc-1', 'engine': 'claude', 'outcome': 'purged'}],
            'withdrawn': [],
            'plan_returned': [],
            'planned': [],
            'held': [('agy-2', 'transcript_path_not_recorded')],
            'notice_key': None,
            'failures': [],
        }

    monkeypatch.setattr(history, 'history_lock', track_lock)
    monkeypatch.setattr(history, 'archive', archive)
    monkeypatch.setattr(history, 'export_archive', export)
    monkeypatch.setattr(history_trim, 'sweep_purges', sweep_purges)
    monkeypatch.setattr(history_trim, 'is_attested_sweep_unit', lambda env=None: False)
    try:
        out = history.sweep(con, settings)
        assert out['state'] == 'ok'
        assert calls == ['archive', 'export', 'sweep_purges']
        assert lock_modes == [('sweep', False)]
        assert history.meta_get(con, 'keep_rule_since') is None
        assert history.meta_get(con, 'keep_rule_card_at') is None
        assert history.meta_get(con, 'last_sweep_at') is not None
        status = json.loads((Path(settings.archive_path).parent / 'trim-status.json').read_text())
        assert status['ok'] is True and status['trimmed'] == 1
        assert status['held'] == status['purge']['held'] == 1

        # Attested oc-history-sweep.service takes blocking=True.
        monkeypatch.setattr(history_trim, 'is_attested_sweep_unit', lambda env=None: True)
        assert history.sweep(con, settings)['state'] == 'ok'
        assert lock_modes[-1] == ('sweep', True)
    finally:
        con.close()


@pytest.fixture
def sweep_case(monkeypatch):
    """Run the real sweep writer with private settings and stubbed phase results."""
    settings = oc_history_settings.load()
    con = history.open_archive(settings.archive_path)
    monkeypatch.setattr(history_trim, 'is_attested_sweep_unit', lambda env=None: False)

    def run(*, capture=None, exports=None, purge=None):
        capture = {
            'state': 'ok', 'archived': 2, 'unchanged': 3, 'failed': 0, 'skipped': 0,
            'failures': [], 'source_failures': [], 'facts_error': [], 'unresolved': [],
            'incomplete': [], 'deferred': [], 'source_counts': {}, 'duration_seconds': 1.0,
            **(capture or {}),
        }
        exports = {'exported': [], 'failures': [], **(exports or {})}
        purge = {
            'recovered': [], 'purged': [], 'withdrawn': [], 'plan_returned': [],
            'planned': [], 'held': [], 'notice_key': None, 'failures': [],
            **(purge or {}),
        }
        monkeypatch.setattr(history, 'archive', lambda *a, **k: deepcopy(capture))
        monkeypatch.setattr(history, 'export_archive', lambda *a, **k: deepcopy(exports))
        monkeypatch.setattr(history_trim, 'sweep_purges', lambda **k: deepcopy(purge))
        report = history.sweep(con, settings)
        status = json.loads((Path(settings.archive_path).parent / 'trim-status.json').read_text())
        receipt = json.loads(history.meta_get(con, 'last_sweep'))
        return report, status, receipt

    try:
        yield run
    finally:
        con.close()


@pytest.mark.parametrize('phase', ['exports', 'purge'])
def test_sweep_durable_failure_causes_match_the_bounded_summary(sweep_case, phase):
    held = [(f'cc-held-{i}', 'program_open_not_done') for i in range(422)]
    purge = {'held': held}
    exports = {}
    if phase == 'exports':
        exports['failures'] = [{'period': '2026-12', 'reason': 'Export image is unreadable'}]
    else:
        purge['failures'] = [
            {'target': f'cc-failed-{i}', 'step': 'deleting', 'reason': 'Purge failed ' * 100}
            for i in range(50)
        ]
    report, status, receipt = sweep_case(exports=exports, purge=purge)
    assert report['state'] == 'failed'
    assert status['ok'] is False
    summary = history.sweep_summary(report)
    assert receipt == summary
    assert all(status[key] == value for key, value in summary.items())
    assert status['held'] == receipt['purge']['held'] == 422
    expected_count = 1 if phase == 'exports' else 50
    assert status[phase]['failures_count'] == receipt[phase]['failures_count'] == expected_count
    assert len(receipt[phase]['failures']) == min(expected_count, 20)
    first = receipt[phase]['failures'][0]
    assert first['ids'] == ['2026-12' if phase == 'exports' else 'cc-failed-0']
    if phase == 'purge':
        assert first['step'] == 'deleting'
    assert all(len(item['reason']) <= 200 for item in receipt[phase]['failures'])
    assert report['purge']['held'] == held


def test_sweep_status_held_and_unresolved_diagnostics_are_bounded(sweep_case):
    statuses = []
    for count in (422, 42200):
        held = [(f'cc-held-{i}', 'program_open_not_done') for i in range(count)]
        unresolved = [{'key': f'capture-{i}', 'reason': 'Unresolved detail ' * 100} for i in range(100)]
        report, status, receipt = sweep_case(capture={'unresolved': unresolved}, purge={'held': held})
        assert report['state'] == 'partial' and status['ok'] is False
        assert status['held'] == receipt['purge']['held'] == count
        assert status['unresolved_count'] == 100 and len(status['unresolved']) == 20
        assert report['purge']['held'] == held and report['unresolved'] == unresolved
        for key in ('at', 'last_sweep_at', 'last_trim_at'):
            status.pop(key)
        status['held'] = status['purge']['held'] = 0
        statuses.append(status)
    assert statuses[0] == statuses[1]


@pytest.mark.parametrize('phase', ['export_archive', 'sweep_purges'])
def test_sweep_status_exception_keeps_only_observed_phases(monkeypatch, phase):
    settings = oc_history_settings.load()
    con = history.open_archive(settings.archive_path)
    capture = {'state': 'ok', 'archived': 2, 'failed': 0, 'unresolved': []}
    monkeypatch.setattr(history, 'archive', lambda *a, **k: dict(capture))
    monkeypatch.setattr(history, 'export_archive', lambda *a, **k: {'exported': [], 'failures': []})
    monkeypatch.setattr(history_trim, 'is_attested_sweep_unit', lambda env=None: False)
    message = 'Phase read refused ' * 100

    def refused(*args, **kwargs):
        raise RuntimeError(message)

    owner = history if phase == 'export_archive' else history_trim
    monkeypatch.setattr(owner, phase, refused)
    try:
        with pytest.raises(RuntimeError) as raised:
            history.sweep(con, settings)
        assert str(raised.value) == message
        status = json.loads((Path(settings.archive_path).parent / 'trim-status.json').read_text())
        assert status['ok'] is False and status['state'] == 'failed'
        assert status['archived'] == 2 and status['error'] == message[:200]
        assert ('exports' in status) == (phase == 'sweep_purges')
        assert 'purge' not in status and 'held' not in status
        assert history.meta_get(con, 'last_sweep_at') is None
        assert history.meta_get(con, 'last_sweep') is None
    finally:
        con.close()


def test_failed_sweep_has_no_false_completion_receipt(monkeypatch):
    settings = oc_history_settings.load()
    con = history.open_archive(settings.archive_path)

    def refused(*args, **kwargs):
        raise RuntimeError('source read refused')

    monkeypatch.setattr(history, 'archive', refused)
    try:
        import pytest
        with pytest.raises(RuntimeError, match='source read refused'):
            history.sweep(con, settings)
        assert history.meta_get(con, 'last_sweep_at') is None
        status = json.loads((Path(settings.archive_path).parent / 'trim-status.json').read_text())
        assert status['ok'] is False and status['error'] == 'source read refused'
    finally:
        con.close()
