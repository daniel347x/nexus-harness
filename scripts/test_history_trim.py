"""The collapsed concrete trim surface, without the deleted adapter machinery."""
from pathlib import Path

import history_trim as trim
import oc_history
import oc_history_settings


def test_no_adapter_or_legacy_policy_surface_remains():
    assert all(not hasattr(trim, name) for name in (
        '_TrimAdapter', 'ClaudeTrim', 'OpenCodeTrim', 'NeonTrim', '_trim_adapters',
        '_freestanding_keeps', '_program_trim_state', '_active_session_references',
        '_escalation_state', '_write_originals'))


def test_live_trim_refuses_before_creating_an_archive_or_original(tmp_path):
    settings = oc_history_settings.load()
    result = trim.run(settings=settings, dry_run=False)
    assert result['deleted'] == []
    assert result['failures'][0]['code'] == 'trim_pending_design_rev'
    assert not Path(settings.archive_path).exists()
    assert not Path(settings.originals_dir).exists()


def test_live_delete_doors_refuse_without_reading_configuration(monkeypatch, capsys):
    def unexpected():
        raise AssertionError('a live deletion refusal does not need configuration')

    monkeypatch.setattr(oc_history_settings, 'load', unexpected)
    assert trim.run(dry_run=False)['failures'][0]['code'] == 'trim_pending_design_rev'
    assert oc_history.main(['prune']) == 1
    assert oc_history.main(['purge', '--key', 'opencode:ses_named', '--apply']) == 1
    assert 'trim_pending_design_rev' in capsys.readouterr().out
