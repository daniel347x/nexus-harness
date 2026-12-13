"""The one loader's defaults, override precedence and nonblocking diagnostics."""
from dataclasses import asdict
import json
from pathlib import Path
from unittest.mock import patch

import pytest

import oc_history_settings as settings


def scratch_config(tmp_path, **values):
    return {'library_dir': str(tmp_path / 'library'), 'lock_dir': str(tmp_path / 'locks'), **values}


def expanded_defaults(home):
    values = {key: value.replace('~/', str(home) + '/') if isinstance(value, str) else value
              for key, value in settings.DEFAULTS.items()}
    values['originals_dir'] = values['export_dir'] + '/' + values['originals_dir']
    return values


def test_defaults_and_repository_file(tmp_path, monkeypatch):
    monkeypatch.setenv('HOME', str(tmp_path))
    monkeypatch.delenv('OC_SESSION_HISTORY_CONFIG', raising=False)
    repository = json.loads(settings.CONFIG_PATH.read_text())
    assert repository == {**settings.DEFAULTS, 'trim_enabled': True,
                          'library_dir': '/mnt/e/__daniel347x/__Files/ManagerLibrary',
                          'lock_dir': '~/.local/state/opencode-companion/transcription-pane'}
    loaded = asdict(settings.load())
    assert loaded.pop('problems') == ()
    assert loaded == {**expanded_defaults(tmp_path), 'trim_enabled': True,
                      'library_dir': repository['library_dir'],
                      'lock_dir': str(tmp_path / '.local/state/opencode-companion/transcription-pane')}
    assert len(loaded) == 28
    assert loaded['trim_program_idle_days'] == 7  # a program not sealed: idle this long before its newest activity
    assert loaded['retention_rules_enabled'] is False and loaded['trim_plans_keep'] == 3
    library = settings.load()
    assert library.item_favorites_dir == '/mnt/e/__daniel347x/__Files/ManagerLibrary/item-favorites'
    assert library.app_marks_dir == '/mnt/e/__daniel347x/__Files/ManagerLibrary/app-marks'
    assert loaded['originals_dir'] == '/mnt/e/__daniel347x/__Files/ManagerLibrary/history/full-originals'


@pytest.mark.parametrize('value,expected', [(None, '{export}/full-originals'), ('kept', '{export}/kept'),
                                            ('~/elsewhere', '{home}/elsewhere'), ('/absolute/originals', '/absolute/originals')])
def test_originals_follow_export_dir_unless_absolute(tmp_path, monkeypatch, value, expected):
    config = tmp_path / 'settings.json'
    config.write_text(json.dumps(scratch_config(tmp_path, export_dir='~/exports',
                                               **({'originals_dir': value} if value else {}))))
    monkeypatch.setenv('OC_SESSION_HISTORY_CONFIG', str(config))
    monkeypatch.setenv('HOME', str(tmp_path))
    loaded = settings.load()
    assert loaded.originals_dir == expected.format(export=tmp_path / 'exports', home=tmp_path)
    assert not loaded.problems


def test_repository_override(tmp_path, monkeypatch):
    config = tmp_path / 'repository.json'
    config.write_text(json.dumps(scratch_config(tmp_path, view_window_days=12, trim_enabled=True)))
    monkeypatch.delenv('OC_SESSION_HISTORY_CONFIG', raising=False)
    monkeypatch.setattr(settings, 'CONFIG_PATH', config)
    assert settings.load().view_window_days == 12
    assert settings.load().trim_enabled is True
    assert settings.load().idle_unsealed_days == settings.DEFAULTS['idle_unsealed_days']


def test_env_file_replaces_repository_override(tmp_path, monkeypatch):
    repository, alternate = tmp_path / 'repository.json', tmp_path / 'alternate.json'
    repository.write_text(json.dumps(scratch_config(tmp_path, view_window_days=25)))
    alternate.write_text(json.dumps(scratch_config(tmp_path, sweep_every_hours=3, archive_path='~/archive.sqlite3')))
    monkeypatch.setattr(settings, 'CONFIG_PATH', repository)
    monkeypatch.setenv('OC_SESSION_HISTORY_CONFIG', str(alternate))
    monkeypatch.setenv('HOME', str(tmp_path))
    loaded = settings.load()
    assert loaded.view_window_days == settings.DEFAULTS['view_window_days']
    assert loaded.sweep_every_hours == 3
    assert loaded.archive_path == str(tmp_path / 'archive.sqlite3')


def test_unknown_key_ignored_and_no_range_gate(tmp_path, monkeypatch):
    config = tmp_path / 'settings.json'
    config.write_text(json.dumps(scratch_config(tmp_path, view_window_dayz=100, view_window_days=-1,
                                               sweep_every_hours=0.25, export_grain='custom')))
    monkeypatch.setenv('OC_SESSION_HISTORY_CONFIG', str(config))
    loaded = settings.load()
    assert loaded.view_window_days == -1
    assert loaded.sweep_every_hours == 0.25
    assert loaded.export_grain == 'custom'
    assert not loaded.problems
    assert not hasattr(loaded, 'view_window_dayz')


@pytest.mark.parametrize('key,value', [('view_window_days', '7'), ('sweep_idle_hours', True),
                                     ('trim_enabled', 1), ('lock_dir', None), ('export_grain', []),
                                     ('measure_dir', 30), ('measure_keep', True), ('measure_keep', '30'),
                                     ('retention_rules_enabled', 1), ('trim_plans_keep', True), ('trim_plans_keep', '3')])
def test_wrong_type_defaults_and_records_problem(tmp_path, monkeypatch, capsys, key, value):
    config = tmp_path / 'settings.json'
    config.write_text(json.dumps(scratch_config(tmp_path, **{key: value})))
    monkeypatch.setenv('OC_SESSION_HISTORY_CONFIG', str(config))
    monkeypatch.setenv('HOME', str(tmp_path))
    loaded = settings.load()
    assert getattr(loaded, key) == expanded_defaults(tmp_path)[key]
    assert len(loaded.problems) == 1 and key in loaded.problems[0]
    assert capsys.readouterr().out == ''


@pytest.mark.parametrize('contents', [None, '{bad json', '[]'])
def test_missing_or_malformed_file_means_defaults(tmp_path, monkeypatch, contents):
    config = tmp_path / 'settings.json'
    if contents is not None:
        config.write_text(contents)
    monkeypatch.setenv('OC_SESSION_HISTORY_CONFIG', str(config))
    monkeypatch.setenv('HOME', str(tmp_path))
    values = asdict(settings.load())
    values.pop('problems')
    assert values == expanded_defaults(tmp_path)


def test_unreadable_file_means_defaults(tmp_path, monkeypatch):
    monkeypatch.setenv('HOME', str(tmp_path))
    with patch.object(Path, 'read_text', side_effect=PermissionError('unreadable')):
        values = asdict(settings.load())
    assert values.pop('problems')
    assert values == expanded_defaults(tmp_path)


def test_home_expands_at_load_not_import(tmp_path, monkeypatch):
    monkeypatch.setenv('OC_SESSION_HISTORY_CONFIG', str(tmp_path / 'absent.json'))
    monkeypatch.setitem(settings.DEFAULTS, 'lock_dir', '~/.local/state/opencode-companion/transcription-pane')
    for home in (tmp_path / 'one', tmp_path / 'two'):
        monkeypatch.setenv('HOME', str(home))
        assert settings.load().lock_dir.startswith(str(home) + '/')


def test_mark_paths_and_locks(tmp_path):
    loaded = settings.load()
    assert settings.MARK_FILES == {key: entry['file'] for key, entry in settings.MARK_STORAGE.items()}
    assert settings.FOLDER_MARKS == frozenset(
        key for key, entry in settings.MARK_STORAGE.items() if entry['is_folder'])
    assert all(type(entry['is_folder']) is bool for entry in settings.MARK_STORAGE.values())
    assert settings.MARK_FILES == {
        'stars': 'session-pins.json', 'showcase': 'sidebar-showcase.json',
        'bookmarks': 'program-bookmarks.json', 'session_notes': 'session-notes.json', 'names': 'session-names.json',
        'first_messages': 'first-messages.json', 'view_roots': 'view-roots.json',
        'cards': 'program-cards', 'seals': 'program-seals.jsonl', 'round_reads': 'round-reads',
        'view_saved': 'view-saved.json', 'model_choices': 'model-choices.json', 'item_tags': 'item-tags.json',
    }
    assert settings.FOLDER_MARKS == {'cards', 'round_reads'}
    assert loaded.app_marks_dir == str(tmp_path / 'library/app-marks')
    for name, filename in settings.MARK_FILES.items():
        assert loaded.mark_path(name) == str(tmp_path / 'library/app-marks' / filename)
        folder = name in ('cards', 'round_reads')
        assert loaded.mark_lock(name) == str(tmp_path / 'locks' / (filename if folder else filename + '.lock'))
    assert loaded.mark_lock('round_reads') == str(tmp_path / 'locks/round-reads')
    assert loaded.mark_lock('view_saved') == str(tmp_path / 'locks/view-saved.json.lock')
    assert loaded.item_favorites_lock == str(tmp_path / 'locks/item-favorites.lock')
    assert loaded.cutover_dir == str(tmp_path / 'locks/marks-cutover')
    assert not (tmp_path / 'library').exists()  # loading has no write side effect
    assert not (tmp_path / 'locks').exists()


@pytest.mark.parametrize('method', ['mark_path', 'mark_lock'])
def test_unknown_mark_name(method):
    with pytest.raises(KeyError):
        getattr(settings.load(), method)('unknown')


def test_lock_dir_expands_from_config(tmp_path, monkeypatch):
    config = tmp_path / 'history.json'
    config.write_text(json.dumps(scratch_config(tmp_path, lock_dir='~/locks')))
    monkeypatch.setenv('OC_SESSION_HISTORY_CONFIG', str(config))
    monkeypatch.setenv('HOME', str(tmp_path))
    assert settings.load().lock_dir == str(tmp_path / 'locks')


def test_removed_mark_paths_have_no_surface():
    loaded = settings.load()
    repository = json.loads(settings.CONFIG_PATH.read_text())
    for name in ('pins_path', 'seal_ledger_path', 'marks_dir'):
        assert not hasattr(loaded, name)
        assert name not in settings.DEFAULTS and name not in settings._PATH_KEYS and name not in repository


def test_measure_settings_share_expansion_and_no_range_gates(tmp_path, monkeypatch):
    config = tmp_path / 'measure-settings.json'
    config.write_text(json.dumps(scratch_config(tmp_path, measure_dir='~/measure', measure_keep=0.25)))
    monkeypatch.setenv('HOME', str(tmp_path))
    monkeypatch.setenv('OC_SESSION_HISTORY_CONFIG', str(config))
    loaded = settings.load()
    assert loaded.measure_dir == str(tmp_path / 'measure')
    assert loaded.measure_keep == 0.25
    assert not loaded.problems
    assert 'measure_dir' in settings._PATH_KEYS and 'measure_keep' not in settings._PATH_KEYS


def test_plan_retention_settings_are_additive_and_have_no_range_gate(tmp_path, monkeypatch):
    config = tmp_path / 'plan-settings.json'
    config.write_text(json.dumps(scratch_config(tmp_path, retention_rules_enabled=True, trim_plans_keep=-0.25)))
    monkeypatch.setenv('OC_SESSION_HISTORY_CONFIG', str(config))
    loaded = settings.load()
    assert loaded.retention_rules_enabled is True and loaded.trim_plans_keep == -0.25
    assert not loaded.problems and loaded.measure_keep == 30
    assert 'retention_rules_enabled' not in settings._PATH_KEYS and 'trim_plans_keep' not in settings._PATH_KEYS
