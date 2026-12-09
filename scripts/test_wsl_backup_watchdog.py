"""The Windows watchdog against real receipts fixtures: receipts/health.json is the ONE truth, judged live.

Every test runs the real `scripts/windows/wsl_backup_watchdog.ps1` in Windows PowerShell (`-Run -DryRun`) against a
throwaway fixture root on a Windows-visible folder: nothing is installed, no task is registered and no notification is
shown. The fixtures use real JSON written by this test only; no live E:\\WSL-Backup receipt is read.
"""
from __future__ import annotations

import datetime
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile

import pytest


SCRIPT = Path(__file__).resolve().parent / "windows" / "wsl_backup_watchdog.ps1"

pytestmark = pytest.mark.skipif(not shutil.which("powershell.exe"), reason="Windows PowerShell is required")


def iso(minutes_ago: float) -> str:
    at = datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(minutes=minutes_ago)
    return at.isoformat(timespec="seconds").replace("+00:00", "Z")


def tier(last_good_at: str, outcome: str = "ok", in_progress=None) -> dict:
    return {"last_good_at": last_good_at, "last_outcome": outcome, "age_minutes": 0.5,
            "stale": False, "in_progress": in_progress}


def tiers(**overrides) -> dict:
    value = {"15m": tier(iso(1)), "1h": tier(iso(5)), "6h": tier(iso(60)),
             "daily": tier(iso(300)), "library": tier(iso(300)), "verify": tier(iso(2000))}
    value.update(overrides)
    return value


def health(**overrides) -> dict:
    value = {"schema_version": 2, "state": "ok", "published_at": iso(1), "problems": [],
             "notices": [], "unaccounted": [], "unaccounted_count": 0, "tiers": tiers()}
    value.update(overrides)
    return value


@pytest.fixture
def root():
    base = Path("/mnt/c/tmp")
    if not base.is_dir():
        pytest.skip("/mnt/c/tmp is not a Windows-visible folder on this host")
    folder = Path(tempfile.mkdtemp(prefix="oc-watchdog-", dir=base))
    (folder / "receipts").mkdir()
    (folder / ".oc-backup-root.json").write_text("{}")
    yield folder
    shutil.rmtree(folder, ignore_errors=True)


def running_distro() -> str | None:
    done = subprocess.run(["wsl.exe", "--list", "--running", "--quiet"],
                          capture_output=True, text=True, timeout=60)
    names = [line.replace("\x00", "").strip() for line in done.stdout.splitlines()]
    names = [name for name in names if name]
    return names[0] if names else None


def windows(path: Path) -> str:
    return subprocess.check_output(["wslpath", "-w", str(path)], text=True).strip()


def check(root: Path) -> str:
    distro = running_distro()
    if not distro:
        pytest.skip("no running WSL distribution to name")
    done = subprocess.run(
        ["powershell.exe", "-NoLogo", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass",
         "-File", windows(SCRIPT), "-Run", "-DryRun", "-Root", windows(root), "-Distro", distro],
        capture_output=True, text=True, timeout=180, encoding="utf-8", errors="replace")
    assert done.returncode == 0, done.stdout + done.stderr
    return done.stdout.strip()


def write(root: Path, name: str, value) -> None:
    (root / "receipts" / name).write_text(json.dumps(value))


def test_a_stale_15m_tier_alerts_beside_a_fresh_hourly_copy_and_a_fresh_last_success(root):
    # The 15m tier's stored age and stale flag are stale snapshots; only the live age from last_good_at counts, and a
    # fresh 1h copy or a fresh legacy last-success.json must never hide a dead 15-minute snapshot.
    write(root, "health.json", health(tiers=tiers(**{"15m": tier(iso(90), "failed")})))
    write(root, "last-success.json", {"finished_at": iso(2)})
    output = check(root)
    assert output.startswith("PROBLEM:"), output
    assert "15-minute snapshot is" in output and "minutes old" in output


def test_degraded_notices_and_unaccounted_stay_quiet(root):
    write(root, "health.json", health(state="degraded",
                                      notices=[{"code": "degraded_capture", "group": "A", "path": "/home/x/f"}],
                                      unaccounted=[{"path": "/home/x/stray"}], unaccounted_count=1))
    assert check(root) == "ok"


def test_a_red_verdict_reports_its_problems(root):
    write(root, "health.json", health(state="red", problems=["B: the usage database copy failed"]))
    output = check(root)
    assert output.startswith("PROBLEM:") and "B: the usage database copy failed" in output


def test_a_red_verdict_without_problems_still_alerts(root):
    write(root, "health.json", health(state="red", problems=[]))
    output = check(root)
    assert output.startswith("PROBLEM:") and "state red" in output


def test_missing_health_json_alerts(root):
    output = check(root)
    assert output.startswith("PROBLEM:") and "health.json" in output and "never published" in output


def test_corrupt_health_json_alerts(root):
    (root / "receipts" / "health.json").write_text("{not json")
    output = check(root)
    assert output.startswith("PROBLEM:") and "unreadable" in output


@pytest.mark.parametrize("body", ["null", "[]"])
def test_health_json_holding_no_health_object_alerts(root, body):
    (root / "receipts" / "health.json").write_text(body)
    assert check(root).startswith("PROBLEM:")


def test_structural_incompleteness_alerts(root):
    broken = health()
    del broken["published_at"]
    write(root, "health.json", broken)
    assert "no readable published_at" in check(root)

    broken = health()
    broken["tiers"].pop("15m")
    write(root, "health.json", broken)
    assert "no readable tiers.15m.last_good_at" in check(root)


def test_health_published_over_sixty_minutes_ago_alerts(root):
    write(root, "health.json", health(published_at=iso(90)))
    output = check(root)
    assert output.startswith("PROBLEM:") and "health was published" in output and "(limit 60 minutes)" in output


@pytest.mark.parametrize("held", [45, 59])
def test_an_active_long_run_inside_its_limit_explains_published_and_15m_staleness(root, held):
    write(root, "health.json", health(published_at=iso(90), tiers=tiers(**{"15m": tier(iso(120))})))
    write(root, "current-run.json", {"state": "running", "tier": "daily", "started_at": iso(held)})
    assert check(root) == "ok"


def test_an_active_run_past_its_limit_is_an_overdue_problem(root):
    write(root, "health.json", health(published_at=iso(90), tiers=tiers(**{"15m": tier(iso(120))})))
    write(root, "current-run.json", {"state": "running", "tier": "daily", "started_at": iso(90)})
    output = check(root)
    assert "a daily run has been running for" in output and "(limit 60 minutes)" in output


def test_a_15m_current_run_never_explains_15m_staleness(root):
    # A 15m run is not in the long-run limits table at all, so it can never be the reason a dead 15m tier is quiet.
    write(root, "health.json", health(tiers=tiers(**{"15m": tier(iso(90))})))
    write(root, "current-run.json", {"state": "running", "tier": "15m", "started_at": iso(60)})
    output = check(root)
    assert "15-minute snapshot is" in output
