"""Cross-installer X-12 unit-registry closure tests for all 6 J2 installers and usage-db static templates."""
from __future__ import annotations

from pathlib import Path
import re
import sys

import pytest

SCRIPTS_DIR = Path(__file__).resolve().parent
REPO_ROOT = SCRIPTS_DIR.parent
SYSTEMD_DIR = SCRIPTS_DIR / "systemd"
REGISTRY_PATH = REPO_ROOT / "config" / "field_ownership.toml"

if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import oc_tripwire as tw  # noqa: E402
import oc_usage_db  # noqa: E402
import test_tripwire_timer_registry as o9  # noqa: E402

J2_INSTALLER_FILES = (
    "scripts/history_capture_units.py",
    "scripts/memory/units.py",
    "scripts/oc_export.py",
    "scripts/oc_usage_db.py",
    "scripts/oc_optimizer.py",
    "scripts/oc_vitals.py",
)

J2_TIMERS = (
    "oc-history-capture.timer",
    "oc-history-sweep.timer",
    "oc-archive-daily.timer",
    "oc-census.timer",
    "oc-mem-ingest.timer",
    "oc-mem-claims.timer",
    "oc-export.timer",
    "usage-db-sample.timer",
    "usage-db-build.timer",
    "usage-db-backup.timer",
    "oc-optimizer.timer",
    "oc-vitals.timer",
)


def test_all_six_j2_installers_clear_o9_registry_gate_and_have_no_private_timer_dicts() -> None:
    """Every J2 installer delegates to check_timer_registry_for_enable with zero private TIMERS dict or inline [Timer]."""
    for rel in J2_INSTALLER_FILES:
        src = (REPO_ROOT / rel).read_text(encoding="utf-8")
        assert not re.search(r"^\s*TIMERS\s*=\s*\{", src, re.M), f"{rel} still defines private TIMERS dict"
        assert "[Timer]" not in src, f"{rel} still builds inline [Timer] text"
        assert "record_kind" not in src, f"{rel} must not contain record_kind"
        assert "check_timer_registry_for_enable" in src, f"{rel} missing X-12 enable-time gate"
        assert o9._is_timer_installer_script(src) or rel == "scripts/oc_usage_db.py"

    # Confirm oc_wfsize.py has no timer installer (C7 installs its static template directly).
    wfsize_src = (REPO_ROOT / "scripts/oc_wfsize.py").read_text(encoding="utf-8")
    assert not o9._is_timer_installer_script(wfsize_src)
    assert (SYSTEMD_DIR / "oc-wfsize.service").is_file()
    assert (SYSTEMD_DIR / "oc-wfsize.timer").is_file()


def test_all_twelve_j2_timers_exist_as_static_templates_and_pass_x12_gate() -> None:
    """Every J2 timer has a matching static .service/.timer pair and passes check_timer_registry_for_enable."""
    for timer_unit in J2_TIMERS:
        service_unit = timer_unit.removesuffix(".timer") + ".service"
        timer_path = SYSTEMD_DIR / timer_unit
        service_path = SYSTEMD_DIR / service_unit
        assert timer_path.is_file(), f"missing static template {timer_path}"
        assert service_path.is_file(), f"missing static template {service_path}"
        row = tw.check_timer_registry_for_enable(
            timer_unit,
            timer_path=timer_path,
            registry_path=REGISTRY_PATH,
        )
        assert row["timer"] == timer_unit
        assert row["unit"] == service_unit
        assert row["manager"] == "system"
        expected_halt = "run" if timer_unit == "usage-db-sample.timer" else "pause"
        assert row["halt_class"] == expected_halt


def test_usage_db_static_templates_preserve_schedules_deadlines_and_stop_hook() -> None:
    """usage-db-{sample,build,backup} render strictly from scripts/systemd/ static templates and reject unknown units."""
    expected_schedules = {
        "usage-db-sample": ("OnBootSec=3min", "OnUnitActiveSec=5min", "AccuracySec=30s"),
        "usage-db-build": ("OnBootSec=5min", "OnUnitActiveSec=15min", "AccuracySec=1min"),
        "usage-db-backup": ("OnCalendar=*-*-* 04:30:00", "Persistent=true", "AccuracySec=5min"),
    }
    expected_commands = {
        "usage-db-sample": "usage_db sample",
        "usage-db-build": "usage_db build --since 2h",
        "usage-db-backup": "usage_db backup",
    }
    assert oc_usage_db.USAGE_DB_UNITS == ("usage-db-sample", "usage-db-build", "usage-db-backup")
    assert not hasattr(oc_usage_db, "TIMERS")

    for unit, schedule_lines in expected_schedules.items():
        svc, tmr = oc_usage_db.render_timer_units(unit, "/opt/oc.sh", user="alice", home="/home/alice")
        assert "Type=oneshot" in svc
        assert "User=alice" in svc and "Group=alice" in svc and "Environment=HOME=/home/alice" in svc
        assert f"ExecStart=/bin/bash /opt/oc.sh {expected_commands[unit]}" in svc
        assert "ExecStopPost=/bin/bash /opt/oc.sh engine stopped" in svc
        assert "TimeoutStartSec=3600\nTimeoutStopSec=3600\n" in svc
        assert "2026-12-15" in svc and "[ap:ERSQ0A]" in svc
        assert "M-6065/M-6069" in svc and "D-460/D-481/D-504" in svc
        for line in schedule_lines:
            assert line in tmr
        assert "WantedBy=timers.target" in tmr

    with pytest.raises(KeyError):
        oc_usage_db.render_timer_units("usage-db-unknown", "/opt/oc.sh")
