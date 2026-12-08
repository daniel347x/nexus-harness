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

    run_real = subprocess.run

    def run(argv, *, input=None, capture_output, text, timeout):
        box.calls.append(tuple(argv))
        stdout = ''
        if argv[:2] == ['sudo', '-n']:
            if box.rejected:
                return subprocess.CompletedProcess(argv, 1, '', 'test sudo refusal')
            if argv[2] == 'install':
                path = tmp_path / argv[-1].rsplit('/', 1)[-1]
                assert str(path) == argv[-1] and argv[3:6] == ['-T', '-m', '0644']
                return run_real(argv[2:], capture_output=True, text=True, timeout=5)
            if argv[2] in ('tee', 'chmod'):  # the existing backup unit file writer
                path = tmp_path / argv[-1].rsplit('/', 1)[-1]
                assert str(path) == argv[-1] and path.name in backup.UNITS
                if argv[2] == 'tee':
                    path.write_bytes(input.encode('utf-8'))
                else:
                    path.chmod(int(argv[-2], 8))
            elif argv[2:] == ['systemctl', 'daemon-reload']:
                box.loaded, box.needs_reload = True, False
            elif argv[2:5] == ['systemctl', 'enable', '--now']:
                assert all((tmp_path / name).exists() for name in argv[5:])
                if any(timer in argv[5:] for _, timer in units.UNIT_PAIRS):
                    assert box.loaded and (tmp_path / units.SERVICE).exists()
                    box.active = box.enabled = True
            else:
                pytest.fail(f'unexpected sudo command: {argv}')
        elif argv[:2] == ['systemctl', 'show'] and argv[2].startswith('--property='):
            def row(name):
                exists = box.loaded and (tmp_path / name).exists()
                load = 'loaded' if exists else 'not-found'
                timer = name in {timer for _, timer in units.UNIT_PAIRS}
                active = 'active' if exists and timer and box.active else 'inactive'
                unit_file = ('enabled' if box.enabled else 'disabled') if timer else 'static'
                reload_needed = 'yes' if box.needs_reload else 'no'
                return (f'Id={name}\nLoadState={load}\nActiveState={active}\n'
                        f'UnitFileState={unit_file if exists else ""}\nNeedDaemonReload={reload_needed}\n')
            stdout = '\n'.join(row(name) for name in argv[3:])
        else:
            assert argv[:2] in (['systemctl', 'list-timers'], ['systemctl', 'show'])
        return subprocess.CompletedProcess(argv, 0, stdout, '')

    monkeypatch.setattr(units.subprocess, 'run', run)
    return box


def test_history_installer_previews_then_installs_the_three_pairs_once(systemd, tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(history.oc_history_settings, 'load', lambda: pytest.fail('installer opened History settings'))
    assert history.main(['install-capture', '--dry-run']) == 0
    assert capsys.readouterr().out.count('would install') == 6
    assert not list(tmp_path.iterdir()) and not systemd.calls

    assert history.main(['install-capture']) == 0
    service = (tmp_path / units.SERVICE).read_text()
    timer = (tmp_path / units.TIMER).read_text()
    assert 'User=dev\nGroup=staff\nEnvironment="HOME=/home/with space%%"\n' in service
    canonical = units.stable_entry('scripts/oc.sh', origin=units.__file__)
    assert f'ExecStart=/bin/bash "{canonical}" history capture\n' in service
    assert '/var/lib/opencode-companion/runtime' not in service
    assert 'OnCalendar=*:10/15\nPersistent=true\n' in timer
    assert all(stat.S_IMODE((tmp_path / name).stat().st_mode) == 0o644 for name in units.UNITS)
    assert [cmd[:6] + cmd[-1:] if cmd[2] == 'install' else cmd for cmd in systemd.calls] == [
        *(('sudo', '-n', 'install', '-T', '-m', '0644', str(tmp_path / name)) for name in units.UNITS),
        ('sudo', '-n', 'systemctl', 'daemon-reload'),
        *(('sudo', '-n', 'systemctl', 'enable', '--now', timer) for _, timer in units.UNIT_PAIRS),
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
    assert [cmd[-1] for cmd in systemd.calls if cmd[:3] == ('sudo', '-n', 'install')] == [str(tmp_path / units.TIMER)]

    systemd.enabled = False
    systemd.calls.clear()
    units.install_capture_units()
    assert systemd.enabled
    assert [cmd[2:] for cmd in systemd.calls if cmd[0] == 'sudo'] == [
        ('systemctl', 'enable', '--now', timer) for _, timer in units.UNIT_PAIRS]

    systemd.needs_reload = True
    systemd.calls.clear()
    units.install_capture_units()
    assert not systemd.needs_reload
    assert [cmd[2:] for cmd in systemd.calls if cmd[0] == 'sudo'] == [
        ('systemctl', 'daemon-reload'),
        *(('systemctl', 'enable', '--now', timer) for _, timer in units.UNIT_PAIRS),
    ]


def test_install_reports_root_and_sudo_errors_without_enabling(systemd, monkeypatch, capsys):
    monkeypatch.setattr(units.os, 'geteuid', lambda: 0)
    assert history.main(['install-capture']) == 1
    assert 'not as root' in capsys.readouterr().err and not systemd.calls
    monkeypatch.setattr(units.os, 'geteuid', lambda: 1001)
    systemd.rejected = True
    assert history.main(['install-capture']) == 1
    assert 'test sudo refusal' in capsys.readouterr().err
    assert len(systemd.calls) == 1 and systemd.calls[0][:3] == ('sudo', '-n', 'install')


def test_installs_over_a_mask_without_writing_through_it(systemd, tmp_path):
    referent = tmp_path / 'stand-in-for-dev-null'
    referent.write_bytes(b'not a unit file')
    timer = tmp_path / units.TIMER
    timer.symlink_to(referent)
    units.install_capture_units()
    assert not timer.is_symlink() and 'OnCalendar=*:10/15' in timer.read_text()
    assert referent.read_bytes() == b'not a unit file'


def test_backup_setup_also_installs_history_capture(systemd, tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(backup, 'load_config', lambda _: {'user': 'dev', 'home': '/home/dev'})
    assert backup.main(['units']) == 0
    assert not list(tmp_path.iterdir())
    assert backup.main(['units', '--install']) == 0
    assert {path.name for path in tmp_path.iterdir()} == set(backup.UNITS + units.UNITS)
    assert ('sudo', '-n', 'systemctl', 'enable', '--now', units.TIMER) in systemd.calls
    assert ('sudo', '-n', 'systemctl', 'enable', '--now', *backup.TIMERS) in systemd.calls
    assert units.SERVICE in capsys.readouterr().out


def test_render_units_from_a_snapshot_names_the_canonical_checkout(tmp_path, monkeypatch):
    commit = 'a' * 40
    checkout = tmp_path / 'canonical checkout'
    (checkout / 'scripts').mkdir(parents=True)
    snap = tmp_path / 'runtime' / 'opencode-companion' / commit
    (snap / 'scripts').mkdir(parents=True)
    (snap / '.published-source.json').write_text(json.dumps({
        'schema': 1, 'repository': 'opencode-companion', 'remote': 'origin', 'branch': 'main',
        'commit': commit, 'tree': 'b' * 40, 'root': str(snap), 'checkout': str(checkout)}), encoding='utf-8')
    monkeypatch.setattr(units, '__file__', str(snap / 'scripts' / 'history_capture_units.py'))
    rendered = units._render_units()
    service = rendered[units.SERVICE]
    assert f'ExecStart=/bin/bash "{checkout}/scripts/oc.sh" history capture\n' in service
    assert str(snap) not in service and '/var/lib/opencode-companion/runtime' not in service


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


def test_render_census_unit_includes_s11_source_prune_step(systemd, tmp_path):
    rendered = units._render_units()
    census_service = rendered['oc-census.service']
    canonical = units.stable_entry('scripts/oc.sh', origin=units.__file__)
    exec_lines = [line for line in census_service.splitlines() if line.startswith('ExecStart=')]
    assert exec_lines[0] == f'ExecStart=-/usr/bin/timeout 1800 /bin/bash "{canonical}" step --pack'
    assert exec_lines[1] == f'ExecStart=-/usr/bin/timeout 600 /bin/bash "{canonical}" source prune --worktrees'
    assert exec_lines[2] == f'ExecStart=/bin/bash "{canonical}" census'
    assert 'source prune --e-worktrees' in exec_lines[3]
    assert '/var/lib/opencode-companion/runtime' not in census_service
