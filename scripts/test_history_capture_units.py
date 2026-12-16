"""Exercise the real unit renderers and installer with a fake systemd and a temporary unit directory."""
import json
import re
import stat
import subprocess
from types import SimpleNamespace

import pytest

import history_capture_units as units
import oc_history as history


@pytest.fixture
def systemd(tmp_path, monkeypatch):
    box = SimpleNamespace(calls=[], loaded=False, active=False, enabled=False, needs_reload=False, rejected=False)
    monkeypatch.setattr(units, 'UNIT_DIR', tmp_path)
    monkeypatch.setattr(units.os, 'geteuid', lambda: 1001)
    monkeypatch.setattr(
        units.pwd,
        'getpwuid',
        lambda uid: SimpleNamespace(pw_name='dev', pw_gid=2222, pw_dir='/home/with space%'),
    )
    monkeypatch.setattr(units.grp, 'getgrgid', lambda gid: SimpleNamespace(gr_name={2222: 'staff'}[gid]))

    run_real = subprocess.run

    def run(argv, *, input=None, capture_output=False, text=False, **kwargs):
        assert 'timeout' not in kwargs, f'unapproved subprocess timeout passed: {kwargs}'
        box.calls.append(tuple(argv))
        stdout = ''
        if argv[:2] == ['sudo', '-n']:
            if box.rejected:
                return subprocess.CompletedProcess(argv, 1, '', 'test sudo refusal')
            if argv[2] == 'install':
                path = tmp_path / argv[-1].rsplit('/', 1)[-1]
                assert str(path) == argv[-1] and argv[3:6] == ['-T', '-m', '0644']
                return run_real(argv[2:], capture_output=True, text=True)
            if argv[2:] == ['systemctl', 'daemon-reload']:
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
                return (
                    f'Id={name}\nLoadState={load}\nActiveState={active}\n'
                    f'UnitFileState={unit_file if exists else ""}\nNeedDaemonReload={reload_needed}\n'
                )

            stdout = '\n'.join(row(name) for name in argv[3:])
        else:
            pytest.fail(f'unexpected command: {argv}')
        return subprocess.CompletedProcess(argv, 0, stdout, '')

    monkeypatch.setattr(units.subprocess, 'run', run)
    return box


def test_history_installer_previews_then_installs_the_four_pairs_once(systemd, tmp_path, monkeypatch, capsys):
    assert ('oc-archive-daily.service', 'oc-archive-daily.timer') in units.UNIT_PAIRS
    assert len(units.UNIT_PAIRS) == 4 and len(units.UNITS) == 8

    monkeypatch.setattr(history.oc_history_settings, 'load', lambda: pytest.fail('installer opened History settings'))
    assert history.main(['install-capture', '--dry-run']) == 0
    assert capsys.readouterr().out.count('would install') == 8
    assert not list(tmp_path.iterdir()) and not systemd.calls

    assert history.main(['install-capture']) == 0
    service = (tmp_path / units.SERVICE).read_text()
    timer = (tmp_path / units.TIMER).read_text()
    daily_service = (tmp_path / 'oc-archive-daily.service').read_text()
    daily_timer = (tmp_path / 'oc-archive-daily.timer').read_text()
    assert 'User=dev\nGroup=staff\nEnvironment="HOME=/home/with space%%"\n' in service
    assert 'User=dev\nGroup=staff\nEnvironment="HOME=/home/with space%%"\n' in daily_service
    canonical = units.stable_entry('scripts/oc.sh', origin=units.__file__)
    assert f'ExecStart=/bin/bash "{canonical}" history capture\n' in service
    assert f'"{canonical}"' in daily_service
    assert 'OnCalendar=*-*-* 19:00:00 UTC\n' in daily_timer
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
        ('systemctl', 'enable', '--now', timer) for _, timer in units.UNIT_PAIRS
    ]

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


def test_render_units_from_a_snapshot_names_the_canonical_checkout(tmp_path, monkeypatch):
    commit = 'a' * 40
    checkout = tmp_path / 'canonical checkout'
    (checkout / 'scripts').mkdir(parents=True)
    snap = tmp_path / 'runtime' / 'opencode-companion' / commit
    (snap / 'scripts').mkdir(parents=True)
    (snap / '.published-source.json').write_text(
        json.dumps(
            {
                'schema': 1,
                'repository': 'opencode-companion',
                'remote': 'origin',
                'branch': 'main',
                'commit': commit,
                'tree': 'b' * 40,
                'root': str(snap),
                'checkout': str(checkout),
            }
        ),
        encoding='utf-8',
    )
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


def test_units_declare_type_and_one_literal_deadline_with_basis():
    for name, kind, key, floor in (
        ('oc-history-capture.service', 'oneshot', 'TimeoutStartSec', 3600),
        ('oc-history-sweep.service', 'oneshot', 'TimeoutStartSec', 14400),
        ('oc-archive-daily.service', 'exec', 'RuntimeMaxSec', 72000),
    ):
        lines = (units.HERE / 'systemd' / name).read_text().splitlines()
        assert f'Type={kind}' in lines
        values = [line for line in lines if line.startswith(key + '=')]
        assert len(values) == 1
        value = values[0].split('=', 1)[1]
        assert re.fullmatch(r'[0-9]+', value) and int(value) >= floor
        assert lines[lines.index(values[0]) - 1].startswith('# deadline basis:')
        assert 'INVOCATION_ID=' in lines[lines.index(values[0]) - 1]
        assert [line for line in lines if line.startswith('TimeoutStopSec=')] == [
            'TimeoutStopSec=' + value]
        assert lines.count('ExecStopPost=/bin/bash "@OC_SH@" engine stopped') == 1
        assert not any(line.startswith('RuntimeMaxSec=') for line in lines) if kind == 'oneshot' else (
            not any(line.startswith('TimeoutStartSec=') for line in lines))


def test_no_other_timeout_key_wrapper_or_exittype():
    forbidden = re.compile(
        r'^(TimeoutSec|JobTimeoutSec|JobRunningTimeoutSec|WatchdogSec|ExitType|OnFailure)=|/usr/bin/timeout',
        re.M)
    for name in ('oc-history-capture', 'oc-history-sweep', 'oc-archive-daily'):
        for suffix in ('.service', '.timer'):
            assert forbidden.search((units.HERE / 'systemd' / (name + suffix)).read_text()) is None


def test_systemctl_and_sudo_have_no_subprocess_timeout_and_fail_loudly(tmp_path, monkeypatch):
    seen_kwargs = []

    def ok_run(argv, **kwargs):
        seen_kwargs.append((tuple(argv), dict(kwargs)))
        if argv[0] == 'systemctl':
            return subprocess.CompletedProcess(
                argv,
                0,
                f'Id={units.TIMER}\nLoadState=loaded\nActiveState=active\nUnitFileState=enabled\nNeedDaemonReload=no\n',
                '',
            )
        return subprocess.CompletedProcess(argv, 0, '', '')

    monkeypatch.setattr(units.subprocess, 'run', ok_run)
    assert units.timer_status() == 'enabled'
    units._sudo('systemctl', 'daemon-reload')
    assert len(seen_kwargs) == 2
    assert all('timeout' not in kw for _, kw in seen_kwargs)

    # Non-zero exit from systemctl show raises RuntimeError (never swallows into {})
    monkeypatch.setattr(
        units.subprocess,
        'run',
        lambda argv, **kw: subprocess.CompletedProcess(argv, 1, '', 'Failed to connect to bus'),
    )
    with pytest.raises(RuntimeError, match='Failed to connect to bus'):
        units._unit_states(units.TIMER)
    with pytest.raises(RuntimeError, match='Failed to connect to bus'):
        units.timer_status()

    # OSError from systemctl propagates loudly (never swallowed into {})
    def raise_oserror(argv, **kw):
        raise FileNotFoundError('systemctl not found')

    monkeypatch.setattr(units.subprocess, 'run', raise_oserror)
    with pytest.raises(FileNotFoundError, match='systemctl not found'):
        units._unit_states(units.TIMER)
    with pytest.raises(FileNotFoundError, match='systemctl not found'):
        units._sudo('systemctl', 'daemon-reload')

    # Non-zero exit from sudo raises RuntimeError
    monkeypatch.setattr(
        units.subprocess,
        'run',
        lambda argv, **kw: subprocess.CompletedProcess(argv, 1, '', 'sudo: a password is required'),
    )
    with pytest.raises(RuntimeError, match='password is required'):
        units._sudo('systemctl', 'daemon-reload')

    # Missing unit block in systemctl show raises loudly (never coerced to 'unavailable')
    monkeypatch.setattr(
        units.subprocess,
        'run',
        lambda argv, **kw: subprocess.CompletedProcess(argv, 0, '', ''),
    )
    with pytest.raises(RuntimeError, match=f'systemctl show omitted {units.TIMER}'):
        units.timer_status()

    # Loaded unit with empty UnitFileState raises loudly (never 'unavailable')
    monkeypatch.setattr(
        units.subprocess,
        'run',
        lambda argv, **kw: subprocess.CompletedProcess(
            argv,
            0,
            f'Id={units.TIMER}\nLoadState=loaded\nActiveState=inactive\nUnitFileState=\nNeedDaemonReload=no\n',
            '',
        ),
    )
    with pytest.raises(RuntimeError, match='empty UnitFileState'):
        units.timer_status()


def _write_history_registry(path, *, manager='system', omit=()):
    rows = []
    for service, timer in units.UNIT_PAIRS:
        if timer in omit:
            continue
        rows.append(
            f'[[units]]\nunit = "{service}"\nowner_unit = "unit7"\n'
            f'manager = "{manager}"\nclass = "timer_job"\n'
            f'timer = "{timer}"\nhalt_class = "pause"\n'
        )
    path.write_text('\n'.join(rows), encoding='utf-8')
    return path


def test_x12_registry_derives_user_manager_and_refuses_missing_or_mismatched(tmp_path, monkeypatch):
    fake_home = tmp_path / 'home'
    fake_home.mkdir()
    monkeypatch.setattr(units.Path, 'home', classmethod(lambda cls: fake_home))
    monkeypatch.setattr(units.os, 'geteuid', lambda: 1001)
    monkeypatch.setattr(
        units.pwd,
        'getpwuid',
        lambda uid: SimpleNamespace(pw_name='dev', pw_gid=2222, pw_dir=str(fake_home)),
    )
    monkeypatch.setattr(units.grp, 'getgrgid', lambda gid: SimpleNamespace(gr_name='staff'))

    calls = []

    def fake_run(argv, **kwargs):
        assert 'timeout' not in kwargs
        calls.append(tuple(argv))
        if argv[:3] == ['systemctl', '--user', 'show']:
            out = (
                f'Id={units.TIMER}\nLoadState=loaded\nActiveState=active\n'
                'UnitFileState=enabled\nNeedDaemonReload=no\n'
            )
            return subprocess.CompletedProcess(argv, 0, out, '')
        return subprocess.CompletedProcess(argv, 0, '', '')

    monkeypatch.setattr(units.subprocess, 'run', fake_run)

    # Synthetic user-manager registry installs to ~/.config/systemd/user with zero sudo and uses systemctl --user.
    user_reg = _write_history_registry(tmp_path / 'user.toml', manager='user')
    user_dir = fake_home / '.config' / 'systemd' / 'user'
    user_dir.mkdir(parents=True)
    referent = tmp_path / 'mask-target'
    referent.write_bytes(b'untouched')
    (user_dir / units.TIMER).symlink_to(referent)

    assert units.install_capture_units(registry_path=user_reg) == 0
    assert not (user_dir / units.TIMER).is_symlink()
    assert referent.read_bytes() == b'untouched'
    assert all((user_dir / name).is_file() for name in units.UNITS)
    assert all(cmd[0] != 'sudo' for cmd in calls)
    assert calls == [
        ('systemctl', '--user', 'daemon-reload'),
        *(('systemctl', '--user', 'enable', '--now', timer) for _, timer in units.UNIT_PAIRS),
    ]
    calls.clear()
    assert units.timer_status(registry_path=user_reg) == 'enabled'
    assert calls[0][:3] == ('systemctl', '--user', 'show')

    # Missing timer row refuses fail-closed before any write or systemctl call.
    calls.clear()
    missing_dir = tmp_path / 'missing-out'
    missing_reg = _write_history_registry(tmp_path / 'missing.toml', omit=('oc-census.timer',))
    with pytest.raises(ValueError, match='timer_not_in_registry'):
        units.install_capture_units(unit_dir=missing_dir, registry_path=missing_reg)
    assert not missing_dir.exists() and calls == []

    # Unreadable registry refuses fail-closed before any side effect.
    with pytest.raises(OSError):
        units.install_capture_units(unit_dir=missing_dir, registry_path=tmp_path / 'no-such.toml')
    assert not missing_dir.exists() and calls == []

    # Template manager mismatch (WantedBy=default.target vs system registry) refuses before any write or reload.
    bad_here = tmp_path / 'bad-scripts'
    (bad_here / 'systemd').mkdir(parents=True)
    for name in units.UNITS:
        (bad_here / 'systemd' / name).write_bytes((units.HERE / 'systemd' / name).read_bytes())
    (bad_here / 'systemd' / 'oc-census.timer').write_text(
        '[Unit]\n[Timer]\nOnCalendar=daily\n[Install]\nWantedBy=default.target\n',
        encoding='utf-8',
    )
    sys_reg = _write_history_registry(tmp_path / 'sys.toml', manager='system')
    monkeypatch.setattr(units, 'HERE', bad_here)
    with pytest.raises(ValueError, match='timer_path_manager_mismatch'):
        units.install_capture_units(unit_dir=missing_dir, registry_path=sys_reg)
    assert not missing_dir.exists() and calls == []
