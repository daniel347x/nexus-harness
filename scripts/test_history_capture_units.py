"""Exercise the real renderers and CLI dispatch with a fake systemd and a temporary unit directory."""
import json
import stat
import subprocess
from types import SimpleNamespace

import pytest

import history_capture_units as units
import oc_backup as backup
import oc_history as history


@pytest.fixture
def systemd(tmp_path, monkeypatch):
    box = SimpleNamespace(calls=[], loaded=False, active=False, enabled=False, needs_reload=False, rejected=False)
    monkeypatch.setattr(units, 'UNIT_DIR', tmp_path)
    monkeypatch.setattr(backup, 'UNIT_DIR', tmp_path)
    monkeypatch.setattr(units.os, 'geteuid', lambda: 1001)
    monkeypatch.setattr(units.pwd, 'getpwuid',
                        lambda uid: SimpleNamespace(pw_name='dev', pw_gid=2222, pw_dir='/home/with space%'))
    monkeypatch.setattr(units.grp, 'getgrgid', lambda gid: SimpleNamespace(gr_name={2222: 'staff'}[gid]))

    def run(argv, *, input=None, capture_output, text, timeout):
        box.calls.append(tuple(argv))
        stdout = ''
        if argv[:2] == ['sudo', '-n']:
            if box.rejected:
                return subprocess.CompletedProcess(argv, 1, '', 'test sudo refusal')
            if argv[2] == 'tee':
                path = tmp_path / argv[-1].rsplit('/', 1)[-1]
                assert str(path) == argv[-1]
                path.write_bytes(input.encode('utf-8'))
            elif argv[2] == 'chmod':
                path = tmp_path / argv[-1].rsplit('/', 1)[-1]
                assert str(path) == argv[-1] and path.exists()
                path.chmod(int(argv[-2], 8))
            elif argv[2:] == ['systemctl', 'daemon-reload']:
                box.loaded, box.needs_reload = True, False
            elif argv[2:5] == ['systemctl', 'enable', '--now']:
                assert all((tmp_path / name).exists() for name in argv[5:])
                if units.TIMER in argv[5:]:
                    assert box.loaded and (tmp_path / units.SERVICE).exists()
                    box.active = box.enabled = True
            else:
                pytest.fail(f'unexpected sudo command: {argv}')
        elif argv[:2] == ['systemctl', 'show'] and argv[2].startswith('--property='):
            def row(name):
                exists = box.loaded and (tmp_path / name).exists()
                load = 'loaded' if exists else 'not-found'
                active = 'active' if exists and name == units.TIMER and box.active else 'inactive'
                unit_file = ('enabled' if box.enabled else 'disabled') if name == units.TIMER else 'static'
                reload_needed = 'yes' if box.needs_reload else 'no'
                return (f'Id={name}\nLoadState={load}\nActiveState={active}\n'
                        f'UnitFileState={unit_file if exists else ""}\nNeedDaemonReload={reload_needed}\n')
            stdout = '\n'.join(row(name) for name in argv[3:])
        else:
            assert argv[:2] in (['systemctl', 'list-timers'], ['systemctl', 'show'])
        return subprocess.CompletedProcess(argv, 0, stdout, '')

    monkeypatch.setattr(units.subprocess, 'run', run)
    return box


def test_history_installer_previews_then_installs_the_pair_once(systemd, tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(history.oc_history_settings, 'load', lambda: pytest.fail('installer opened History settings'))
    assert history.main(['install-capture', '--dry-run']) == 0
    assert capsys.readouterr().out.count('would install') == 2
    assert not list(tmp_path.iterdir()) and not systemd.calls

    assert history.main(['install-capture']) == 0
    service = (tmp_path / units.SERVICE).read_text()
    timer = (tmp_path / units.TIMER).read_text()
    assert 'User=dev\nGroup=staff\nEnvironment="HOME=/home/with space%%"\n' in service
    assert f'ExecStart=/bin/bash "{units.HERE / "oc.sh"}" history capture\n' in service
    assert 'OnCalendar=*:10/15\nPersistent=true\n' in timer
    assert all(stat.S_IMODE((tmp_path / name).stat().st_mode) == 0o644 for name in units.UNITS)
    assert systemd.calls == [
        ('sudo', '-n', 'tee', str(tmp_path / units.SERVICE)),
        ('sudo', '-n', 'chmod', '0644', str(tmp_path / units.SERVICE)),
        ('sudo', '-n', 'tee', str(tmp_path / units.TIMER)),
        ('sudo', '-n', 'chmod', '0644', str(tmp_path / units.TIMER)),
        ('sudo', '-n', 'systemctl', 'daemon-reload'),
        ('sudo', '-n', 'systemctl', 'enable', '--now', units.TIMER),
    ]
    assert 'enabled and started' in capsys.readouterr().out
    systemd.calls.clear()
    assert history.main(['install-capture', '--dry-run']) == 0
    assert 'unit files unchanged' in capsys.readouterr().out and not systemd.calls
    assert history.main(['install-capture']) == 0
    assert 'unchanged (enabled and active)' in capsys.readouterr().out
    assert len(systemd.calls) == 1 and systemd.calls[0][:2] == ('systemctl', 'show')


def test_updates_only_changed_unit_and_recovers_without_a_rewrite(systemd, tmp_path):
    units.install_capture_units()
    (tmp_path / units.TIMER).write_text('old timer')
    systemd.calls.clear()
    units.install_capture_units()
    assert [cmd[-1] for cmd in systemd.calls if cmd[:3] == ('sudo', '-n', 'tee')] == [str(tmp_path / units.TIMER)]

    systemd.enabled = False
    systemd.calls.clear()
    units.install_capture_units()
    assert systemd.enabled
    assert [cmd[2:] for cmd in systemd.calls if cmd[0] == 'sudo'] == [('systemctl', 'enable', '--now', units.TIMER)]

    systemd.needs_reload = True
    systemd.calls.clear()
    units.install_capture_units()
    assert not systemd.needs_reload
    assert [cmd[2:] for cmd in systemd.calls if cmd[0] == 'sudo'] == [
        ('systemctl', 'daemon-reload'), ('systemctl', 'enable', '--now', units.TIMER),
    ]


def test_install_reports_root_and_sudo_errors_without_enabling(systemd, monkeypatch, capsys):
    monkeypatch.setattr(units.os, 'geteuid', lambda: 0)
    assert history.main(['install-capture']) == 1
    assert 'not as root' in capsys.readouterr().err and not systemd.calls
    monkeypatch.setattr(units.os, 'geteuid', lambda: 1001)
    systemd.rejected = True
    assert history.main(['install-capture']) == 1
    assert 'test sudo refusal' in capsys.readouterr().err
    assert len(systemd.calls) == 1 and systemd.calls[0][:3] == ('sudo', '-n', 'tee')


def test_backup_setup_also_installs_history_capture(systemd, tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(backup, 'load_config', lambda _: {'user': 'dev', 'home': '/home/dev'})
    assert backup.main(['units']) == 0
    assert not list(tmp_path.iterdir())
    assert backup.main(['units', '--install']) == 0
    assert {path.name for path in tmp_path.iterdir()} == set(backup.UNITS + units.UNITS)
    assert ('sudo', '-n', 'systemctl', 'enable', '--now', units.TIMER) in systemd.calls
    assert ('sudo', '-n', 'systemctl', 'enable', '--now', *backup.TIMERS) in systemd.calls
    assert units.SERVICE in capsys.readouterr().out


def test_history_status_reports_timer_separately_from_last_capture(systemd, monkeypatch, capsys):
    monkeypatch.setattr(history.oc_history_settings, 'load', lambda: None)
    monkeypatch.setattr(history, 'status', lambda _: {'capture_state': 'never'})

    def check(status):
        assert history.main(['status']) == 0
        assert json.loads(capsys.readouterr().out) == {'capture_state': 'never', 'capture_timer': status}

    check('missing')
    units.install_capture_units()
    capsys.readouterr()
    check('enabled')
    systemd.active = False
    check('inactive')
    systemd.enabled = False
    check('disabled')
