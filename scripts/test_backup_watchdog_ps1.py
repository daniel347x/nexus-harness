"""Offline static & structural tests for scripts/windows/wsl_backup_watchdog.ps1, the six wsl-backup-* systemd units,
and their config/field_ownership.toml rows (U8-P9 / U8-P14 / F-7 [ap:53D8V2] / Dan [ap:ERSQ0A]).

Runs purely offline in Python without invoking powershell.exe or modifying host systemd / Task Scheduler state.
"""
from __future__ import annotations

import re
import tomllib
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
WATCHDOG_PS1 = REPO_ROOT / "scripts" / "windows" / "wsl_backup_watchdog.ps1"
SYSTEMD_DIR = REPO_ROOT / "scripts" / "systemd"
OWNERSHIP_TOML = REPO_ROOT / "config" / "field_ownership.toml"

EXPECTED_BACKUP_UNITS: dict[str, int] = {
    "wsl-backup-15m": 3600,
    "wsl-backup-1h": 3600,
    "wsl-backup-6h": 5400,
    "wsl-backup-daily": 3600,
    "wsl-backup-library": 10800,
    "wsl-backup-weekly": 7200,
}


def _watchdog_text() -> str:
    return WATCHDOG_PS1.read_text(encoding="utf-8")


def test_alarms_wsl_down_red_and_failed_unit():
    """U8-P9: watchdog inspects .oc-backup-root.json, health.json state=='red', wsl.exe --list --running (capturing errors as 'not known'), and all 6 wsl-backup-*.service systemd Result/ActiveState/ExecMainExitTimestamp."""
    text = _watchdog_text()
    assert ".oc-backup-root.json" in text
    assert "health.json" in text
    assert "$health.state -eq 'red'" in text
    assert "'--list', '--running', '--quiet'" in text
    assert "status not known" in text
    assert "is not running" in text
    for unit_base in EXPECTED_BACKUP_UNITS:
        assert f"'{unit_base}.service'" in text
    assert "'systemctl', 'show'" in text
    assert "'-p', 'Result'" in text
    assert "'-p', 'ActiveState'" in text
    assert "'-p', 'ExecMainExitTimestamp'" in text
    assert "$resVal -eq '' -or $resVal -eq 'unknown'" in text
    assert "$resVal -ne 'success'" in text
    # Errors in notification or watchdog-last.json write are logged and exit non-zero (never swallowed).
    assert "Write-WatchdogLog" in text
    assert "if ($runtimeError) { exit 1 }" in text


def test_no_wall_clock_staleness():
    """U8-P9: zero wall-clock staleness comparisons, zero StaleMinutes, zero current-run.json, zero empty catch blocks."""
    text = _watchdog_text()
    for forbidden in (
        "TotalMinutes",
        "TotalSeconds",
        "TotalHours",
        "StaleMinutes",
        "Convert-Utc",
        "current-run.json",
        "busy_fail_minutes",
        "stale_minutes",
        "in_progress",
        "2>$null",
    ):
        assert forbidden not in text, f"forbidden token {forbidden!r} found in wsl_backup_watchdog.ps1"
    # Zero empty catch blocks (`catch { }`, `catch {}`, `catch{\n}`).
    assert re.search(r"catch\s*\{\s*\}", text) is None, "empty catch block found in wsl_backup_watchdog.ps1"


def test_toast_on_passed_due_ring_no_clock():
    """U8-P9 / N-10: watchdog reads oc.sh backup status --json's due section and toasts passed rings with display-only last_good_at and recorded-facts wording."""
    text = _watchdog_text()
    assert "'backup', 'status', '--json'" in text
    assert "PSObject.Properties['due']" in text
    assert "$stateVal -eq 'passed'" in text
    assert "passed_at" in text
    assert "Get-LastGoodDisplay" in text
    ring_msg = "no renewal of the $key backup deadline recorded since $t0; it fell due at $dueAt (last_good_at: $lastGood)"
    assert ring_msg in text
    # Passed-ring wording never claims no backup exists, and the script never compares last_good_at against UtcNow.
    assert "no backup" not in ring_msg.lower()
    assert "no good backup" not in ring_msg.lower()
    assert "UtcNow -" not in text


def test_task_registered_with_its_hour_and_basis():
    """F-7 [ap:53D8V2]: -Install registers -ExecutionTimeLimit (New-TimeSpan -Seconds 3600) beside its Dan-approved basis comment citing [ap:53D8V2] and disabled Operational log."""
    text = _watchdog_text()
    assert "-ExecutionTimeLimit (New-TimeSpan -Seconds 3600)" in text
    assert "-ExecutionTimeLimit (New-TimeSpan -Minutes 5)" not in text
    assert "-MultipleInstances IgnoreNew" in text
    assert "-RepetitionInterval (New-TimeSpan -Hours 1)" in text
    # Basis comment immediately precedes $settings registration and cites [ap:53D8V2] + disabled Operational log.
    m = re.search(
        r"(?P<comment>(?:^[ \t]*#[^\n]*\n)+)[ \t]*\$settings\s*=\s*New-ScheduledTaskSettingsSet[^\n]*`\n[^\n]*-ExecutionTimeLimit\s*\(New-TimeSpan\s*-Seconds\s*3600\)",
        text,
        re.MULTILINE,
    )
    assert m is not None, "missing basis comment directly above -ExecutionTimeLimit (New-TimeSpan -Seconds 3600)"
    basis = m.group("comment")
    assert "[ap:53D8V2]" in basis
    assert "Operational log" in basis and "disabled" in basis
    # Description contains zero stale / 45-minute wording.
    desc_idx = text.index("-Description")
    desc_block = text[desc_idx : text.index("| Out-Null", desc_idx)]
    assert "45 minutes" not in desc_block
    assert "stale" not in desc_block.lower()


def test_six_backup_units_carry_u8_p14_literals_basis_and_stop_hook():
    """U8-P14 + X-12 + I-13: all 6 wsl-backup-*.service templates carry exact TimeoutStartSec/TimeoutStopSec literals >= 3600, 2026-12-14 [ap:ERSQ0A] basis, ExecStopPost stop hook, zero tripwire coupling, unchanged timers, and matching config/field_ownership.toml rows."""
    toml_data = tomllib.loads(OWNERSHIP_TOML.read_text(encoding="utf-8"))
    actors_by_unit = {row["unit"]: row for row in toml_data["non_session_actors"]}
    units_by_name = {row["unit"]: row for row in toml_data["units"]}

    for base, expected_sec in EXPECTED_BACKUP_UNITS.items():
        svc_name = f"{base}.service"
        tmr_name = f"{base}.timer"
        svc_text = (SYSTEMD_DIR / svc_name).read_text(encoding="utf-8")
        tmr_text = (SYSTEMD_DIR / tmr_name).read_text(encoding="utf-8")

        assert "Type=oneshot" in svc_text
        assert 'ExecStopPost=/bin/bash "@OC_SH@" engine stopped' in svc_text
        assert f"TimeoutStartSec={expected_sec}" in svc_text
        assert f"TimeoutStopSec={expected_sec}" in svc_text
        assert expected_sec >= 3600

        # Basis comment directly above TimeoutStartSec= citing 2026-12-14 and Dan [ap:ERSQ0A].
        m = re.search(rf"(?P<basis>#[^\n]*)\nTimeoutStartSec={expected_sec}\nTimeoutStopSec={expected_sec}\n", svc_text)
        assert m is not None, f"{svc_name}: missing basis comment directly above TimeoutStartSec/TimeoutStopSec"
        basis = m.group("basis")
        assert "2026-12-14" in basis and "[ap:ERSQ0A]" in basis

        # Zero forbidden directives in service or timer.
        for forbidden in ("ExecStartPre", "halt.lock", "PYTHONPATH", "infinity"):
            assert forbidden not in svc_text, f"{svc_name}: forbidden {forbidden}"
            assert forbidden not in tmr_text, f"{tmr_name}: forbidden {forbidden}"
        assert "[Timer]" in tmr_text and "OnCalendar=" in tmr_text

        # Matching C0 hand-off rows in config/field_ownership.toml.
        assert svc_name in actors_by_unit, f"{svc_name} missing from [[non_session_actors]]"
        actor = actors_by_unit[svc_name]
        assert actor["id"] == f"job:{base}"
        assert actor["kind"] == "job"
        assert actor["acts"] == ["own_failure", "notice", "backup_deadline"]

        assert svc_name in units_by_name, f"{svc_name} missing from [[units]]"
        urow = units_by_name[svc_name]
        assert urow["owner_unit"] == "unit8"
        assert urow["manager"] == "system"
        assert urow["class"] == "timer_job"
        assert urow["timer"] == tmr_name
        assert urow["halt_class"] == "pause"


def test_watchdog_due_toast_consumes_health_iso_renewed_at_and_due_at():
    """WO-18: health._read_due_rings emits renewed_at/due_at matching wsl_backup_watchdog.ps1's field priority so overdue toasts never emit 'since not recorded' or raw 'at:<epoch>'."""
    import sys
    from datetime import datetime, timezone

    scripts_dir = str(REPO_ROOT / "scripts")
    if scripts_dir not in sys.path:
        sys.path.insert(0, scripts_dir)
    from backup import health

    text = _watchdog_text()
    # Verify watchdog checks renewed_at first for $t0 and due_at first for $dueAt, and handles library-weekly-* / verify.last_ok.
    assert "@('renewed_at', 'since', 'sent_at')" in text
    assert "@('due_at', 'wake')" in text
    assert "library-weekly-" in text
    assert "last_ok" in text

    t0 = datetime(2026, 12, 15, 10, 0, 0, tzinfo=timezone.utc).timestamp()
    due_epoch = t0 + 2700
    passed_epoch = t0 + 2760

    class _FakeRoom:
        def backup_deadline(self, key: str) -> dict:
            return {
                "ok": True,
                "data": {
                    "key": key,
                    "n": 3,
                    "message_id": 77,
                    "message": {
                        "state": "passed",
                        "created_at": t0,
                        "wake": f"at:{due_epoch}",
                        "passed_at": passed_epoch,
                        "sender": "job:wsl-backup-15m",
                        "body": "no renewal of the 15m backup deadline recorded since 2026-12-15T10:00:00Z",
                    },
                },
            }

    class _MinCat:
        backup_due_s = {"15m": 2700}

    problems: list[str] = []
    due_out = health._read_due_rings(_MinCat(), problems, room=_FakeRoom())  # type: ignore[arg-type]
    ring = due_out["15m"]
    assert ring["renewed_at"] == "2026-12-15T10:00:00Z"
    assert ring["due_at"] == "2026-12-15T10:45:00Z"
    assert ring["passed_at"] == "2026-12-15T10:46:00Z"

    # Simulate wsl_backup_watchdog.ps1's exact candidate resolution over the emitted JSON ring.
    t0_val = next((str(ring[c]) for c in ("renewed_at", "since", "sent_at") if ring.get(c)), "not recorded")
    due_val = next((str(ring[c]) for c in ("due_at", "wake") if ring.get(c)), "not recorded")
    toast = f"no renewal of the 15m backup deadline recorded since {t0_val}; it fell due at {due_val} (last_good_at: 2026-12-15T10:00:00Z)"
    assert toast == (
        "no renewal of the 15m backup deadline recorded since 2026-12-15T10:00:00Z; "
        "it fell due at 2026-12-15T10:45:00Z (last_good_at: 2026-12-15T10:00:00Z)"
    )
    assert "since not recorded" not in toast
    assert f"at:{due_epoch}" not in toast
    assert "fell due at at:" not in toast
