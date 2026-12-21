"""Strict fail-closed loader tests for oc_history_settings and config/session-history.json."""
from dataclasses import asdict
import json
from pathlib import Path
from unittest.mock import patch

import pytest

import oc_history_settings as settings
REPOSITORY_CONFIG = settings.CONFIG_PATH


KEPT_KEYS = {
    'view_window_days',
    'view_wide_window_days',
    # [ap:40QKKD] rev 5 §6.1/§8.2: retention_days added (DR-20261221-016 / M-26901).
    'retention_days',
    'export_grain',
    'export_dir',
    'originals_dir',
    'archive_path',
    'library_dir',
    'lock_dir',
    'measure_dir',
    'measure_keep',
    'trim_plans_keep',
    'seals_dock',
}
RETIRED_KEYS = (
    'trim_enabled',
    'idle_unsealed_days',
    'universe_idle_scan_minutes',
    'sweep_idle_hours',
    'sweep_every_hours',
    'sweep_start_delay_minutes',
    'sweep_check_minutes',
    'trim_sealed_days',
    'trim_freestanding_days',
    'trim_program_idle_days',
    'retention_rules_enabled',
    'seal_board',
    'window_work_days',
    'day_zone',
    'release_grace_days',
    'idle_release_after_days',
)
DELETED_MARK_SYMBOLS = (
    'MARK_STORAGE',
    'MARK_FILES',
    'FOLDER_MARKS',
)
DELETED_SETTINGS_ATTRS = (
    'problems',
    'item_favorites_dir',
    'app_marks_dir',
    'mark_path',
    'mark_lock',
    'item_favorites_lock',
    'cutover_dir',
)


def scratch_config(tmp_path, **values):
    return {'library_dir': str(tmp_path / 'library'), 'lock_dir': str(tmp_path / 'locks'), **values}


def expanded_defaults(home):
    values = {
        key: value.replace('~/', str(home) + '/') if isinstance(value, str) else value
        for key, value in settings.DEFAULTS.items()
    }
    values['originals_dir'] = values['export_dir'] + '/' + values['originals_dir']
    return values


def test_defaults_and_repository_file_have_exact_12_kept_keys(tmp_path, monkeypatch):
    monkeypatch.setenv('HOME', str(tmp_path))
    repository = json.loads(REPOSITORY_CONFIG.read_text(encoding='utf-8'))
    assert set(repository) == KEPT_KEYS
    assert set(settings.DEFAULTS) == KEPT_KEYS
    # [ap:40QKKD] rev 5 §6.1/§8.2: 12 prior kept keys + retention_days (7 in repo, None in DEFAULTS).
    assert len(repository) == 13
    # Zero §3.9.7 daily/carry retention keys added in 7a
    assert not any('daily' in k or 'carry' in k for k in repository)
    assert not any('daily' in k or 'carry' in k for k in settings.DEFAULTS)
    assert repository == {
        **settings.DEFAULTS,
        'retention_days': 7,
        'library_dir': '/mnt/e/__daniel347x/__Files/ManagerLibrary',
        'lock_dir': '~/.local/state/opencode-companion/transcription-pane',
    }

    loaded = settings.load(path=REPOSITORY_CONFIG)
    loaded_dict = asdict(loaded)
    assert set(loaded_dict) == KEPT_KEYS
    assert loaded_dict == {
        **expanded_defaults(tmp_path),
        'retention_days': 7,
        'library_dir': '/mnt/e/__daniel347x/__Files/ManagerLibrary',
        'lock_dir': str(tmp_path / '.local/state/opencode-companion/transcription-pane'),
    }
    assert loaded.originals_dir == '/mnt/e/__daniel347x/__Files/ManagerLibrary/history/full-originals'


def test_settings_refuses_malformed_json_and_no_env_or_mark_storage(tmp_path, monkeypatch):
    # Deleted flat-file mark storage and retired Settings surface are gone
    for sym in DELETED_MARK_SYMBOLS:
        assert not hasattr(settings, sym)
    loaded = settings.load()
    for attr in DELETED_SETTINGS_ATTRS:
        assert not hasattr(loaded, attr)
    for key in RETIRED_KEYS:
        assert key not in settings.DEFAULTS
        assert not hasattr(loaded, key)

    # Ambient OC_SESSION_HISTORY_CONFIG is completely ignored
    alt = tmp_path / 'env-override.json'
    alt.write_text(json.dumps(scratch_config(tmp_path, view_window_days=99)), encoding='utf-8')
    monkeypatch.setenv('OC_SESSION_HISTORY_CONFIG', str(alt))
    repo_loaded = settings.load()
    assert repo_loaded.view_window_days == 7
    assert settings.load(path=alt).view_window_days == 99

    # Missing file raises FileNotFoundError (no DEFAULTS fallback)
    with pytest.raises(FileNotFoundError):
        settings.load(path=tmp_path / 'absent.json')

    # Unreadable file raises OSError (no DEFAULTS fallback)
    with patch.object(Path, 'read_text', side_effect=PermissionError('unreadable')):
        with pytest.raises(PermissionError):
            settings.load(path=alt)

    # Malformed JSON raises JSONDecodeError / ValueError
    malformed = tmp_path / 'bad.json'
    malformed.write_text('{bad json', encoding='utf-8')
    with pytest.raises(json.JSONDecodeError):
        settings.load(path=malformed)

    # Non-dict JSON root raises ValueError
    non_obj = tmp_path / 'array.json'
    non_obj.write_text('[]', encoding='utf-8')
    with pytest.raises(ValueError, match='expected a JSON object'):
        settings.load(path=non_obj)

    # Unknown typo or retired key raises ValueError (zero silent drop)
    typo = tmp_path / 'typo.json'
    typo.write_text(json.dumps({'view_window_dayz': 10}), encoding='utf-8')
    with pytest.raises(ValueError, match='unknown setting key'):
        settings.load(path=typo)

    for retired in RETIRED_KEYS:
        retired_cfg = tmp_path / f'retired-{retired}.json'
        retired_cfg.write_text(json.dumps({retired: 1}), encoding='utf-8')
        with pytest.raises(ValueError, match='unknown setting key'):
            settings.load(path=retired_cfg)


@pytest.mark.parametrize(
    'key,value',
    [
        ('view_window_days', '7'),
        ('view_window_days', True),
        ('view_wide_window_days', False),
        ('lock_dir', None),
        ('export_grain', []),
        ('measure_dir', 30),
        ('measure_keep', True),
        ('measure_keep', '30'),
        ('trim_plans_keep', True),
        ('trim_plans_keep', '3'),
        ('seals_dock', 123),
    ],
)
def test_wrong_type_raises_loudly_without_default_fallback(tmp_path, key, value):
    config = tmp_path / 'wrong-type.json'
    config.write_text(json.dumps(scratch_config(tmp_path, **{key: value})), encoding='utf-8')
    with pytest.raises(ValueError, match=f'{key}: wrong type'):
        settings.load(path=config)


@pytest.mark.parametrize(
    'value,expected',
    [
        (None, '{export}/full-originals'),
        ('kept', '{export}/kept'),
        ('~/elsewhere', '{home}/elsewhere'),
        ('/absolute/originals', '/absolute/originals'),
    ],
)
def test_originals_follow_export_dir_unless_absolute(tmp_path, monkeypatch, value, expected):
    config = tmp_path / 'settings.json'
    payload = scratch_config(tmp_path, export_dir='~/exports', **({'originals_dir': value} if value else {}))
    config.write_text(json.dumps(payload), encoding='utf-8')
    monkeypatch.setenv('HOME', str(tmp_path))
    loaded = settings.load(path=config)
    assert loaded.originals_dir == expected.format(export=tmp_path / 'exports', home=tmp_path)


def test_explicit_path_override_and_config_path_resolution(tmp_path, monkeypatch):
    repo_cfg = tmp_path / 'repository.json'
    repo_cfg.write_text(json.dumps(scratch_config(tmp_path, view_window_days=12, measure_keep=45)), encoding='utf-8')
    explicit_cfg = tmp_path / 'explicit.json'
    explicit_cfg.write_text(json.dumps(scratch_config(tmp_path, archive_path='~/archive.sqlite3')), encoding='utf-8')
    monkeypatch.setattr(settings, 'CONFIG_PATH', repo_cfg)
    monkeypatch.setenv('HOME', str(tmp_path))

    repo_loaded = settings.load()
    assert repo_loaded.view_window_days == 12
    assert repo_loaded.measure_keep == 45

    explicit_loaded = settings.load(path=explicit_cfg)
    assert explicit_loaded.view_window_days == settings.DEFAULTS['view_window_days']
    assert explicit_loaded.archive_path == str(tmp_path / 'archive.sqlite3')


def test_no_numeric_range_gates_on_kept_keys(tmp_path, monkeypatch):
    config = tmp_path / 'no-gates.json'
    config.write_text(
        json.dumps(
            scratch_config(
                tmp_path,
                view_window_days=-1,
                view_wide_window_days=0.5,
                measure_dir='~/measure',
                measure_keep=0.25,
                trim_plans_keep=-0.25,
                export_grain='custom',
            )
        ),
        encoding='utf-8',
    )
    monkeypatch.setenv('HOME', str(tmp_path))
    loaded = settings.load(path=config)
    assert loaded.view_window_days == -1
    assert loaded.view_wide_window_days == 0.5
    assert loaded.measure_dir == str(tmp_path / 'measure')
    assert loaded.measure_keep == 0.25
    assert loaded.trim_plans_keep == -0.25
    assert loaded.export_grain == 'custom'
    assert 'measure_dir' in settings._PATH_KEYS
    assert 'measure_keep' not in settings._PATH_KEYS
    assert 'trim_plans_keep' not in settings._PATH_KEYS


def test_home_expands_at_load_not_import(tmp_path, monkeypatch):
    config = tmp_path / 'partial.json'
    config.write_text(json.dumps({'lock_dir': '~/locks'}), encoding='utf-8')
    for home in (tmp_path / 'one', tmp_path / 'two'):
        monkeypatch.setenv('HOME', str(home))
        assert settings.load(path=config).lock_dir == str(home / 'locks')
    assert not (tmp_path / 'one').exists()


def test_history_status_and_help_omit_retired_trim_enabled(tmp_path, monkeypatch):
    import oc_history

    monkeypatch.setenv('HOME', str(tmp_path))
    cfg = tmp_path / 'history-12.json'
    cfg.write_text(
        json.dumps(scratch_config(tmp_path, archive_path=str(tmp_path / 'archive.sqlite3'))),
        encoding='utf-8',
    )
    loaded = settings.load(path=cfg)
    st = oc_history.status(loaded)
    assert set(st['settings']) == KEPT_KEYS
    # [ap:40QKKD] rev 5 §6.1/§8.2: 12 prior kept keys + retention_days.
    assert len(st['settings']) == 13
    assert 'trim_enabled' not in st['settings']

    for flag in (False, True):
        bad = tmp_path / f'retired-bool-{flag}.json'
        bad.write_text(json.dumps({'trim_enabled': flag}), encoding='utf-8')
        with pytest.raises(ValueError, match='unknown setting key'):
            settings.load(path=bad)

    help_text = (REPOSITORY_CONFIG.parents[1] / 'transcription-pane' / 'static' / 'help-content.js').read_text(
        encoding='utf-8'
    )
    assert 'trim_enabled' not in help_text
    trim_start = help_text.index("id: 'ab-s-trim'")
    trim_end = help_text.index("id: 'ab-s-restore'", trim_start)
    trim_block = help_text[trim_start:trim_end]
    fields_block = trim_block[trim_block.index('fields:'):]
    assert "['The switch'" not in trim_block
    assert 'removed' not in fields_block.lower()
    assert 'retired' not in fields_block.lower()
    assert not (tmp_path / 'two').exists()
