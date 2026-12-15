"""Sweep has no obsolete Keep activation clock or notice sender."""
import inspect
import json
from pathlib import Path

import oc_history as history
import oc_history_settings


def test_sweep_only_archives_and_exports_without_keep_activation_or_notice(monkeypatch):
    settings = oc_history_settings.load()
    con = history.open_archive(settings.archive_path)
    calls = []
    result = {'archived': 2, 'unchanged': 3, 'failed': 0, 'skipped': 0,
              'failures': [], 'source_failures': [], 'facts_error': [], 'unresolved': [],
              'incomplete': [], 'deferred': [], 'source_counts': {}, 'duration_seconds': 1.0}

    def archive(store, selection, **kwargs):
        assert store is con and selection == history.Selection()
        calls.append('archive')
        return result

    def export(store, config):
        assert store is con and config is settings
        calls.append('export')
        return {'exported': [], 'failures': []}

    monkeypatch.setattr(history, 'archive', archive)
    monkeypatch.setattr(history, 'export_archive', export)
    try:
        assert history.sweep(con, settings)['state'] == 'ok'
        assert calls == ['archive', 'export']
        assert history.meta_get(con, 'keep_rule_since') is None
        assert history.meta_get(con, 'keep_rule_card_at') is None
        assert history.meta_get(con, 'last_sweep_at') is not None
        status = json.loads((Path(settings.archive_path).parent / 'trim-status.json').read_text())
        assert status['ok'] is True and status['trimmed'] == 0
    finally:
        con.close()
    source = inspect.getsource(history.sweep)
    assert 'history_trim' not in source and '_send_keep_plan' not in source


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
