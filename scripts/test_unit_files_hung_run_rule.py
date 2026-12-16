"""Unit 9 9a-1 tests for watched oneshot .service templates, oc-mem-claims.timer, and oc_usage_db TIMERS."""
from __future__ import annotations

from pathlib import Path
import re
import subprocess

import pytest


ROOT = Path(__file__).resolve().parent.parent


SYSTEMD_DIR = ROOT / "scripts/systemd"

WATCHED_ONESHOT_SERVICES = {
    "oc-census.service": 13475,
    "oc-export.service": 21600,
    "oc-vitals.service": 3600,
    "oc-mem-ingest.service": 3600,
    "oc-mem-claims.service": 3600,
    "oc-optimizer.service": 3600,
}

USAGE_DB_TIMERS = {
    "usage-db-sample": 3600,
    "usage-db-build": 3600,
    "usage-db-backup": 3600,
}


def _rendered_all_9a1_services() -> dict[str, tuple[str, int]]:
    import oc_usage_db

    out: dict[str, tuple[str, int]] = {}
    for name, expected in WATCHED_ONESHOT_SERVICES.items():
        out[name] = ((SYSTEMD_DIR / name).read_text(encoding="utf-8"), expected)
    launcher = Path("/var/lib/opencode-companion/bin/oc.sh")
    for unit, expected in USAGE_DB_TIMERS.items():
        svc_text, _ = oc_usage_db.render_timer_units(unit, launcher)
        out[f"{unit}.service"] = (svc_text, expected)
    return out


def test_no_shell_timeout_or_ignored_failure():
    forbidden = (
        "/usr/bin/timeout",
        "ExecStart=-",
        "|| true",
        "RuntimeMaxSec=",
    )
    for name, (text, _expected) in _rendered_all_9a1_services().items():
        for token in forbidden:
            assert token not in text, f"{name} must not contain {token!r}"
        assert not re.search(r"^TimeoutStartSec=0$", text, re.M), f"{name} must not disable TimeoutStartSec"

    census_svc = (SYSTEMD_DIR / "oc-census.service").read_text(encoding="utf-8")
    exec_starts = [line for line in census_svc.splitlines() if line.startswith("ExecStart=")]
    assert exec_starts[0] == 'ExecStart=/bin/bash "@OC_SH@" source prune --apply --json'
    assert exec_starts[1] == 'ExecStart=/bin/bash "@OC_SH@" census'
    assert len(exec_starts) == 3
    assert "step --pack" not in census_svc
    assert "--worktrees" not in census_svc
    assert "--e-worktrees" not in census_svc
    assert "store:host:neon" not in census_svc
    assert 'census --tables || rc=$$?' in exec_starts[2]
    assert 'census --weekly || rc=$$?' in exec_starts[2]
    assert "exit $$rc" in exec_starts[2]

    usage_src = (ROOT / "scripts/oc_usage_db.py").read_text(encoding="utf-8")
    assert "timeout=60" not in usage_src
    assert not re.search(r"^\s*TIMERS\s*=\s*\{", usage_src, re.M)
    assert "[Timer]" not in usage_src
    assert "check_timer_registry_for_enable" in usage_src
    assert "ingest_billing" not in usage_src
    assert "billing-identity" not in usage_src
    assert '"--billing"' not in usage_src

    # Verify static scripts/systemd/usage-db-{sample,build,backup}.{service,timer} templates exist directly on disk.
    for unit, expected_limit in USAGE_DB_TIMERS.items():
        svc_tpl = (SYSTEMD_DIR / f"{unit}.service").read_text(encoding="utf-8")
        tmr_tpl = (SYSTEMD_DIR / f"{unit}.timer").read_text(encoding="utf-8")
        assert f"TimeoutStartSec={expected_limit}" in svc_tpl
        assert f"TimeoutStopSec={expected_limit}" in svc_tpl
        assert "ExecStopPost=/bin/bash @OC_SH@ engine stopped" in svc_tpl
        assert "2026-12-15" in svc_tpl and "[ap:ERSQ0A]" in svc_tpl
        assert "[Timer]" in tmr_tpl and "WantedBy=timers.target" in tmr_tpl


def test_each_watched_unit_has_literal_basis_and_stop_report():
    for name, (text, expected_limit) in _rendered_all_9a1_services().items():
        assert "Type=oneshot" in text, f"{name} must be Type=oneshot"
        start_match = re.search(r"^TimeoutStartSec=(\d+)$", text, re.M)
        stop_match = re.search(r"^TimeoutStopSec=(\d+)$", text, re.M)
        assert start_match is not None, f"{name} missing integer TimeoutStartSec="
        assert stop_match is not None, f"{name} missing integer TimeoutStopSec="
        start_val = int(start_match.group(1))
        stop_val = int(stop_match.group(1))
        assert start_val >= 3600, f"{name} TimeoutStartSec={start_val} < 3600"
        assert start_val == expected_limit, f"{name} expected TimeoutStartSec={expected_limit}, got {start_val}"
        assert stop_val == start_val, f"{name} TimeoutStopSec={stop_val} != TimeoutStartSec={start_val}"

        # Inline measurement date, native systemd basis, and approval attribution.
        assert "2026-12-15" in text, f"{name} missing measurement date"
        assert "[ap:ERSQ0A]" in text, f"{name} missing [ap:ERSQ0A] approval attribution"
        assert "M-6065" in text and "M-6069" in text, f"{name} missing M-6065/M-6069 attribution"
        assert "D-460" in text and "D-481" in text and "D-504" in text, f"{name} missing Desk attribution"
        assert re.search(r"^ExecStopPost=/bin/bash .+ engine stopped$", text, re.M), (
            f"{name} missing ExecStopPost= engine stopped"
        )

    # Verify oc-mem-claims.timer schedule & persistence.
    claims_timer = (SYSTEMD_DIR / "oc-mem-claims.timer").read_text(encoding="utf-8")
    assert "OnCalendar=*-*-* *:30:00 UTC" in claims_timer
    assert "Persistent=true" in claims_timer

    # Verify oc-optimizer.service ExecStart and oc-optimizer.timer 6-hourly cadence + Tolerated line (CQ-4).
    opt_svc = (SYSTEMD_DIR / "oc-optimizer.service").read_text(encoding="utf-8")
    assert 'ExecStart=/bin/bash "@OC_SH@" optimizer once-over' in opt_svc
    assert "optimizer sweep" not in opt_svc
    opt_timer = (SYSTEMD_DIR / "oc-optimizer.timer").read_text(encoding="utf-8")
    assert "OnCalendar=00/6:07:00" in opt_timer
    assert "Persistent=false" in opt_timer
    assert "Tolerated:" in opt_timer and "[ap:HAOAN5]" in opt_timer


def test_every_stop_reporter_is_a_listed_system_unit(tmp_path, monkeypatch):
    import oc_usage_db

    # Static unit templates carry system-unit User=/Group=.
    for name in WATCHED_ONESHOT_SERVICES:
        text = (SYSTEMD_DIR / name).read_text(encoding="utf-8")
        assert "User=@USER@" in text and "Group=@USER@" in text, f"{name} must run as configured system User/Group"

    # oc_usage_db derives manager solely from the ONE unit registry:
    # system -> sudo -n tee / chmod 0644 / rm -f / sudo -n systemctl (never unprivileged write or bare systemctl);
    # user -> direct user unit dir + systemctl --user (zero sudo -n).
    assert oc_usage_db.UNIT_DIR == Path("/etc/systemd/system")
    monkeypatch.setattr(oc_usage_db.os, "geteuid", lambda: 1000)

    sys_dir = tmp_path / "sys-units"
    sys_dir.mkdir()
    calls: list[tuple[list[str], str | None]] = []

    def fake_runner(cmd: list[str], *, input: str | None = None, capture_output: bool = True, text: bool = True):
        assert capture_output is True and text is True
        cmd_list = list(cmd)
        calls.append((cmd_list, input))
        if cmd_list[:3] == ["sudo", "-n", "tee"]:
            target = Path(cmd_list[3])
            assert target.parent == sys_dir
            assert not target.exists(), f"timers() wrote {target} without sudo -n tee"
            assert isinstance(input, str)
            target.write_text(input, encoding="utf-8")
        elif cmd_list[:3] == ["sudo", "-n", "rm"] and cmd_list[3] == "-f":
            target = Path(cmd_list[4])
            assert target.parent == sys_dir
            assert target.exists(), f"timers() unlinked {target} without sudo -n rm -f"
            target.unlink()
        return subprocess.CompletedProcess(cmd_list, 0, "ok\n", "")

    rc = oc_usage_db.timers("install", unit_dir=sys_dir, runner=fake_runner)
    assert rc == 0
    cmds = [cmd for cmd, _ in calls]
    assert all(cmd[:2] == ["sudo", "-n"] for cmd in cmds)
    assert all("--user" not in cmd for cmd in cmds)
    expected_write_cmds: list[list[str]] = []
    for unit in oc_usage_db.USAGE_DB_UNITS:
        for suffix in ("service", "timer"):
            target = str(sys_dir / f"{unit}.{suffix}")
            expected_write_cmds.append(["sudo", "-n", "tee", target])
            expected_write_cmds.append(["sudo", "-n", "chmod", "0644", target])
    mgr_timers = [f"{unit}.timer" for unit in oc_usage_db.USAGE_DB_UNITS]
    assert cmds == [
        *expected_write_cmds,
        ["sudo", "-n", "systemctl", "daemon-reload"],
        ["sudo", "-n", "systemctl", "enable", "--now", *mgr_timers],
        ["sudo", "-n", "systemctl", "list-timers", "--all", *mgr_timers],
    ]
    for unit, expected_limit in USAGE_DB_TIMERS.items():
        svc = (sys_dir / f"{unit}.service").read_text(encoding="utf-8")
        tmr = (sys_dir / f"{unit}.timer").read_text(encoding="utf-8")
        assert "User=daniel347x" in svc and "Group=daniel347x" in svc
        assert "Environment=HOME=/home/daniel347x" in svc
        assert f"TimeoutStartSec={expected_limit}" in svc
        assert f"TimeoutStopSec={expected_limit}" in svc
        assert "engine stopped" in svc
        assert "[Timer]" in tmr and "WantedBy=timers.target" in tmr

    calls.clear()
    rc_status = oc_usage_db.timers("status", unit_dir=sys_dir, runner=fake_runner)
    assert rc_status == 0
    assert [cmd for cmd, _ in calls] == [["sudo", "-n", "systemctl", "list-timers", "--all", *mgr_timers]]

    calls.clear()
    rc_un = oc_usage_db.timers("uninstall", unit_dir=sys_dir, runner=fake_runner)
    assert rc_un == 0
    un_cmds = [cmd for cmd, _ in calls]
    expected_rm_cmds = [
        ["sudo", "-n", "rm", "-f", str(sys_dir / f"{unit}.{suffix}")]
        for unit in oc_usage_db.USAGE_DB_UNITS
        for suffix in ("service", "timer")
    ]
    assert un_cmds == [
        ["sudo", "-n", "systemctl", "disable", "--now", *mgr_timers],
        *expected_rm_cmds,
        ["sudo", "-n", "systemctl", "daemon-reload"],
    ]
    for unit in USAGE_DB_TIMERS:
        assert not (sys_dir / f"{unit}.service").exists()
        assert not (sys_dir / f"{unit}.timer").exists()

    # Non-zero sudo/systemctl return codes fail loudly with exit 1.
    def failing_runner(cmd: list[str], *, input: str | None = None, capture_output: bool = True, text: bool = True):
        return subprocess.CompletedProcess(list(cmd), 1, "", "sudo: a password is required\n")

    assert oc_usage_db.timers("install", unit_dir=sys_dir, runner=failing_runner) == 1
    assert oc_usage_db.timers("uninstall", unit_dir=sys_dir, runner=failing_runner) == 1
    assert oc_usage_db.timers("status", unit_dir=sys_dir, runner=failing_runner) == 1

    # Root (os.geteuid() == 0) is refused loudly on system install and uninstall before any write or command.
    monkeypatch.setattr(oc_usage_db.os, "geteuid", lambda: 0)
    calls.clear()
    with pytest.raises(RuntimeError, match="not as root"):
        oc_usage_db.timers("install", unit_dir=sys_dir, runner=fake_runner)
    with pytest.raises(RuntimeError, match="not as root"):
        oc_usage_db.timers("uninstall", unit_dir=sys_dir, runner=fake_runner)
    assert calls == []
    monkeypatch.setattr(oc_usage_db.os, "geteuid", lambda: 1000)

    # Synthetic user-manager registry drives --user without sudo -n (and writes/removes directly in user_dir).
    user_reg = tmp_path / "usage-user-registry.toml"
    user_reg.write_text(
        "\n".join(
            f'[[units]]\nunit = "{unit}.service"\nowner_unit = "unit9"\n'
            f'manager = "user"\nclass = "timer_job"\ntimer = "{unit}.timer"\n'
            f'halt_class = "{"run" if unit == "usage-db-sample" else "pause"}"\n'
            for unit in USAGE_DB_TIMERS
        ),
        encoding="utf-8",
    )
    user_dir = tmp_path / "user-units"
    calls.clear()
    assert oc_usage_db.timers("install", unit_dir=user_dir, runner=fake_runner, registry_path=user_reg) == 0
    user_cmds = [cmd for cmd, _ in calls]
    assert all(cmd[0] != "sudo" for cmd in user_cmds)
    assert user_cmds == [
        ["systemctl", "--user", "daemon-reload"],
        ["systemctl", "--user", "enable", "--now", *mgr_timers],
        ["systemctl", "--user", "list-timers", "--all", *mgr_timers],
    ]
    for unit in USAGE_DB_TIMERS:
        assert (user_dir / f"{unit}.service").exists()
        assert (user_dir / f"{unit}.timer").exists()

    calls.clear()
    assert oc_usage_db.timers("uninstall", unit_dir=user_dir, runner=fake_runner, registry_path=user_reg) == 0
    assert [cmd for cmd, _ in calls] == [
        ["systemctl", "--user", "disable", "--now", *mgr_timers],
        ["systemctl", "--user", "daemon-reload"],
    ]
    for unit in USAGE_DB_TIMERS:
        assert not (user_dir / f"{unit}.service").exists()
        assert not (user_dir / f"{unit}.timer").exists()

    # Missing timer row in registry refuses fail-closed before any write or systemctl call.
    calls.clear()
    missing_reg = tmp_path / "usage-missing.toml"
    missing_reg.write_text(
        '[[units]]\nunit = "usage-db-sample.service"\nowner_unit = "unit9"\n'
        'manager = "system"\nclass = "timer_job"\ntimer = "usage-db-sample.timer"\nhalt_class = "run"\n',
        encoding="utf-8",
    )
    missing_dir = tmp_path / "should-not-exist"
    with pytest.raises(ValueError, match="timer_not_in_registry"):
        oc_usage_db.timers("install", unit_dir=missing_dir, runner=fake_runner, registry_path=missing_reg)
    assert not missing_dir.exists() and calls == []


def test_oc_optimizer_service_and_timer_hung_run_rule():
    """Unit 9 9a-2: oc-optimizer.service hung-run rule + oc-optimizer.timer 6-hourly cadence (CQ-4)."""
    svc = (SYSTEMD_DIR / "oc-optimizer.service").read_text(encoding="utf-8")
    for token in ("/usr/bin/timeout", "ExecStart=-", "|| true", "RuntimeMaxSec=", "WatchdogSec=", "optimizer sweep"):
        assert token not in svc, f"oc-optimizer.service must not contain {token!r}"
    assert "Type=oneshot" in svc
    assert "User=@USER@" in svc and "Group=@USER@" in svc and "Environment=HOME=@HOME@" in svc
    assert 'ExecStart=/bin/bash "@OC_SH@" optimizer once-over' in svc
    assert 'ExecStopPost=/bin/bash "@OC_SH@" engine stopped' in svc
    assert re.search(r"^TimeoutStartSec=3600$", svc, re.M)
    assert re.search(r"^TimeoutStopSec=3600$", svc, re.M)
    assert "2026-12-15" in svc
    assert "[ap:ERSQ0A]" in svc
    assert "M-6065" in svc and "M-6069" in svc
    assert "D-460" in svc and "D-481" in svc and "D-504" in svc

    tmr = (SYSTEMD_DIR / "oc-optimizer.timer").read_text(encoding="utf-8")
    assert "OnCalendar=00/6:07:00" in tmr
    assert "Persistent=false" in tmr
    assert "Tolerated:" in tmr and "[ap:HAOAN5]" in tmr
    assert "every 30 minutes" not in tmr and "optimizer sweep" not in tmr


def test_oc_phone_links_continuous_service_and_stop_report(tmp_path, monkeypatch):
    """Unit 9 9a-2 C3: oc-phone-links.service continuous_service form, system restart, and tmp_path stop-report proof."""
    import os
    from types import SimpleNamespace

    import oc_export_relocate as relocate
    from engine import identity
    from engine.msg.store import Mail
    from engine.room import Room
    from engine.state.schema import ensure as ensure_state
    from engine.store import Store

    svc = (SYSTEMD_DIR / "oc-phone-links.service").read_text(encoding="utf-8")
    for forbidden in ("WatchdogSec=", "RuntimeMaxSec=", "TimeoutStartSec=", "default.target", "curl", "wget", "http://"):
        assert forbidden not in svc, f"oc-phone-links.service must not contain {forbidden!r}"
    assert "User=@USER@" in svc and "Group=@USER@" in svc and "Environment=HOME=@HOME@" in svc
    assert 'ExecStart=/bin/bash "@REPO@/scripts/source_entry.sh" --python-isolated scripts/phone_links_server.py' in svc
    assert 'ExecStopPost=/bin/bash "@OC_SH@" engine stopped' in svc
    assert "Restart=always" in svc and "RestartSec=5" in svc
    assert "WantedBy=multi-user.target" in svc
    assert "Tolerated:" in svc and "§3.14.8" in svc and "[ap:HAOAN5]" in svc

    # SystemdOps.restart_phone_links restarts via system manager (sudo -n systemctl restart), never --user.
    seen_cmds: list[list[str]] = []

    def fake_run(cmd, **kw):
        assert "timeout" not in kw
        seen_cmds.append(list(cmd))
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    monkeypatch.setattr(relocate.subprocess, "run", fake_run)
    ok, msg = relocate.SystemdOps().restart_phone_links()
    assert ok is True and "restarted oc-phone-links.service" in msg
    assert seen_cmds == [["sudo", "-n", "systemctl", "restart", "oc-phone-links.service"]]

    monkeypatch.setattr(
        relocate.subprocess,
        "run",
        lambda cmd, **kw: SimpleNamespace(returncode=1, stdout="", stderr="unit failed"),
    )
    ok2, msg2 = relocate.SystemdOps().restart_phone_links()
    assert ok2 is False and "unit failed" in msg2

    # Prove act-1 own_failure stop report against the real repo config/field_ownership.toml (job:oc-phone-links + F4).
    cg = tmp_path / "cgroup"
    cg.write_text("0::/system.slice/oc-phone-links.service\n", encoding="utf-8")
    ns = tmp_path / "ns_cgroup"
    os.symlink(identity.INIT_CGROUP_NS, ns)
    monkeypatch.setattr(identity, "DEFAULT_CGROUP_FILE", cg)
    monkeypatch.setattr(identity, "DEFAULT_NS_LINK", ns)
    for var in identity.SESSION_ENV_VARS:
        monkeypatch.delenv(var, raising=False)

    with Store.open(tmp_path / "phone-links-stop.sqlite3", create=True) as st:
        ensure_state(st)
        row, created = Mail(st).send(
            kind="notice",
            to="role:primary",
            key="unit-stopped:oc-phone-links.service:1",
            body="oc-phone-links.service exited non-zero",
            attested_actor=True,
            act="own_failure",
            env={},
        )
        assert created is True and row["sender"] == "job:oc-phone-links"
        msgs = Room.over(st).messages(to="role:primary", state="waiting")["items"]
        assert len(msgs) == 1 and msgs[0]["sender"] == "job:oc-phone-links" and msgs[0]["kind"] == "notice"
