"""Sweep wires F2 3-step purge_sweep with attested blocking=True and no obsolete keep clock."""
import json
from pathlib import Path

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
        assert status['held'] == {'agy-2': 'transcript_path_not_recorded'}

        # Attested oc-history-sweep.service takes blocking=True.
        monkeypatch.setattr(history_trim, 'is_attested_sweep_unit', lambda env=None: True)
        assert history.sweep(con, settings)['state'] == 'ok'
        assert lock_modes[-1] == ('sweep', True)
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
