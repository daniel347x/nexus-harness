"""Memory units use fake systemd; nexus-data writes use temporary Git repositories."""
from argparse import Namespace
from pathlib import Path
import stat
import subprocess
from types import SimpleNamespace

import pytest

from memory import units


@pytest.fixture
def systemd(tmp_path, monkeypatch):
    box = SimpleNamespace(calls=[], loaded=False, enabled=False, active=False, needs_reload=False, rejected=False)
    monkeypatch.setattr(units, "UNIT_DIR", tmp_path)
    monkeypatch.setattr(units.pwd, "getpwuid",
                        lambda uid: SimpleNamespace(pw_name="dev", pw_gid=2222, pw_dir="/home/with space%"))
    monkeypatch.setattr(units.grp, "getgrgid", lambda gid: SimpleNamespace(gr_name={2222: "staff"}[gid]))
    run_real = subprocess.run

    def run(argv, *, capture_output, text, timeout):
        box.calls.append(tuple(argv))
        stdout = ""
        if argv[:2] == ["sudo", "-n"]:
            if box.rejected:
                return subprocess.CompletedProcess(argv, 1, "", "test sudo refusal")
            if argv[2] == "install":
                assert argv[3:6] == ["-T", "-m", "0644"]
                assert Path(argv[-1]).parent == tmp_path and Path(argv[-1]).name in units.UNITS
                return run_real(argv[2:], capture_output=True, text=True, timeout=5)
            if argv[2:] == ["systemctl", "daemon-reload"]:
                box.loaded, box.needs_reload = True, False
            elif argv[2:5] in (["systemctl", "enable", "--now"], ["systemctl", "disable", "--now"]):
                assert tuple(argv[5:]) == units.TIMERS
                box.enabled = box.active = argv[3] == "enable"
            else:
                pytest.fail(f"unexpected sudo command: {argv}")
        elif argv[:2] == ["systemctl", "show"]:
            assert tuple(argv[3:]) == units.UNITS

            def row(name):
                exists = box.loaded and (tmp_path / name).exists()
                load = "loaded" if exists else "not-found"
                active = "active" if exists and name in units.TIMERS and box.active else "inactive"
                unit_file = ("enabled" if box.enabled else "disabled") if name in units.TIMERS else "static"
                return (f"Id={name}\nLoadState={load}\nActiveState={active}\n"
                        f'UnitFileState={unit_file if exists else ""}\n'
                        f'NeedDaemonReload={"yes" if box.needs_reload else "no"}\n')

            stdout = "\n".join(row(name) for name in argv[3:])
        else:
            pytest.fail(f"unexpected command: {argv}")
        return subprocess.CompletedProcess(argv, 0, stdout, "")

    monkeypatch.setattr(units.subprocess, "run", run)
    return box


def test_render_units_quotes_the_account_and_checkout(systemd, tmp_path, monkeypatch):
    scripts = tmp_path / 'checkout with space%$"'
    (scripts / "systemd").mkdir(parents=True)
    for name in units.UNITS:
        (scripts / "systemd" / name).write_bytes((units.HERE / "systemd" / name).read_bytes())
    monkeypatch.setattr(units, "HERE", scripts)
    rendered = units._render_units()
    for name in (units.UNITS[0], units.UNITS[2]):
        assert 'User=dev\nGroup=staff\nEnvironment="HOME=/home/with space%%"\n' in rendered[name]
        assert 'checkout with space%%$$\\"/oc.sh"' in rendered[name]
        assert "@" not in rendered[name]
    assert ' mem ingest\nTimeoutStartSec=840\n' in rendered[units.UNITS[0]]
    assert ' mem claims run --no-wait\nTimeoutStartSec=600\n' in rendered[units.UNITS[2]]
    assert "OnCalendar=*:13/15\nPersistent=true\nAccuracySec=15s\n" in rendered[units.TIMERS[0]]
    assert "OnCalendar=*-*-* 12:30:00 UTC\nPersistent=true\nAccuracySec=15s\n" in rendered[units.TIMERS[1]]


def test_dry_run_prints_every_rendered_unit_without_sudo(systemd, tmp_path, capsys):
    assert units.install(Namespace(dry_run=True), {}) == 0
    out = capsys.readouterr().out
    assert out.count("would install") == 4
    for name, text in units._render_units().items():
        assert f"=== {name} ===\n{text}" in out
    assert not list(tmp_path.iterdir()) and not systemd.calls


def test_install_changes_only_different_files_reloads_and_never_enables(systemd, tmp_path, capsys):
    assert units.install(Namespace(), {}) == 0
    installs = [cmd for cmd in systemd.calls if cmd[:3] == ("sudo", "-n", "install")]
    assert [cmd[-1] for cmd in installs] == [str(tmp_path / name) for name in units.UNITS]
    assert all(cmd[3:6] == ("-T", "-m", "0644") for cmd in installs)
    assert all(stat.S_IMODE((tmp_path / name).stat().st_mode) == 0o644 for name in units.UNITS)
    assert systemd.calls[-1] == ("sudo", "-n", "systemctl", "daemon-reload")
    assert not any("enable" in cmd for cmd in systemd.calls)
    systemd.calls.clear()
    (tmp_path / units.TIMERS[1]).write_text("old timer")
    units.install(Namespace(), {})
    assert [cmd[-1] for cmd in systemd.calls if cmd[2] == "install"] == [str(tmp_path / units.TIMERS[1])]
    systemd.calls.clear()
    units.install(Namespace(), {})
    assert systemd.calls == [("sudo", "-n", "systemctl", "daemon-reload")]
    systemd.calls.clear()
    units.install(Namespace(dry_run=True), {})
    assert capsys.readouterr().out.count("unchanged " + str(tmp_path)) == 4
    assert not systemd.calls


def test_install_replaces_a_mask_not_its_referent(systemd, tmp_path):
    referent = tmp_path / "stand-in-for-dev-null"
    referent.write_bytes(b"not a unit")
    path = tmp_path / units.TIMERS[0]
    path.symlink_to(referent)
    units.install(Namespace(), {})
    assert not path.is_symlink()
    assert referent.read_bytes() == b"not a unit"


def test_on_and_off_switch_both_timers_without_installing(systemd):
    assert units.on(Namespace(), {}) == 0
    assert units.off(Namespace(), {}) == 0
    assert systemd.calls == [
        ("sudo", "-n", "systemctl", "enable", "--now", *units.TIMERS),
        ("sudo", "-n", "systemctl", "disable", "--now", *units.TIMERS),
    ]
    systemd.calls.clear()
    units.on(Namespace(dry_run=True), {})
    units.off(Namespace(dry_run=True), {})
    assert not systemd.calls


def test_status_accepts_a1_minimal_namespace_and_reports_real_states(systemd, tmp_path, capsys):
    args = Namespace(store=object(), json=True, status=True)
    data = units.status(args, {})
    assert set(data) == {"units"} and set(data["units"]) == set(units.UNITS)
    assert all(not row["installed"] and not row["matches"] for row in data["units"].values())
    assert capsys.readouterr().out == ""
    units.install(Namespace(), {})
    units.on(Namespace(), {})
    systemd.needs_reload = True
    (tmp_path / units.TIMERS[1]).write_text("different")
    rows = units.status(args, {})["units"]
    assert rows[units.TIMERS[0]] == {
        "installed": True, "enabled": "enabled", "active": "active", "load_state": "loaded",
        "need_daemon_reload": "yes", "matches": True,
    }
    assert rows[units.UNITS[0]]["enabled"] == "static"
    assert not rows[units.TIMERS[1]]["matches"]
    assert units.status(Namespace(), {}) == 0
    assert "enabled enabled · active active" in capsys.readouterr().out


def test_status_keeps_unavailable_systemd_distinct(systemd, monkeypatch):
    def unavailable(*args, **kwargs):
        raise FileNotFoundError("systemctl")

    monkeypatch.setattr(units.subprocess, "run", unavailable)
    rows = units.status(Namespace(json=True), {})["units"]
    assert all(row["active"] == "unavailable" and row["enabled"] == "unavailable" for row in rows.values())


def test_sudo_failure_does_not_enable_timers(systemd):
    systemd.rejected = True
    with pytest.raises(RuntimeError, match="test sudo refusal"):
        units.install(Namespace(), {})
    assert len(systemd.calls) == 1
