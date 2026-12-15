"""Unit 9 9a-1 tests for watched oneshot .service templates, oc-mem-claims.timer, and oc_usage_db TIMERS."""
from __future__ import annotations

import importlib.util
from pathlib import Path
import re
import subprocess
import sys
import types

import pytest


ROOT = Path(__file__).resolve().parent.parent


def _load_oc_usage_db():
    """Import oc_usage_db, isolating only pre-existing 9d sibling breaks (engine.meta / HOST_DB) on base 51fe65433."""
    try:
        import oc_usage_db as mod
        return mod
    except ImportError as exc:
        if "engine.meta" not in str(exc) and "HOST_DB" not in str(exc):
            raise
    stubs: dict[str, types.ModuleType] = {}
    for mod_name, attrs in (
        ("usage_db_sources", ("OC_DB", "HOST_DB", "TAP", "NOT_PERSISTED", "open_source", "classify_sessions",
                              "ingest_opencode", "ingest_tap", "retire_tap_files", "retire_legacy_tap")),
        ("usage_db_neon", ("ingest_neon",)),
        ("usage_db_report", ("make_rates", "make_report", "make_speed_report", "render", "render_rates", "render_speed")),
    ):
        stub = types.ModuleType(mod_name)
        for attr in attrs:
            setattr(stub, attr, None)
        stubs[mod_name] = stub
    saved = {k: sys.modules.get(k) for k in stubs}
    try:
        sys.modules.update(stubs)
        spec = importlib.util.spec_from_file_location("oc_usage_db_9a1_under_test", ROOT / "scripts/oc_usage_db.py")
        assert spec is not None and spec.loader is not None
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return module
    finally:
        for k, prev in saved.items():
            if prev is None:
                sys.modules.pop(k, None)
            else:
                sys.modules[k] = prev


oc_usage_db = _load_oc_usage_db()
SYSTEMD_DIR = ROOT / "scripts/systemd"

WATCHED_ONESHOT_SERVICES = {
    "oc-census.service": 13475,
    "oc-export.service": 21600,
    "oc-vitals.service": 3600,
    "oc-mem-ingest.service": 3600,
    "oc-mem-claims.service": 3600,
}

USAGE_DB_TIMERS = {
    "usage-db-sample": 3600,
    "usage-db-build": 3600,
    "usage-db-backup": 3600,
}


def _rendered_all_9a1_services() -> dict[str, tuple[str, int]]:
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
    assert "--user" not in usage_src
    assert "ingest_billing" not in usage_src
    assert "billing-identity" not in usage_src
    assert '"--billing"' not in usage_src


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


def test_every_stop_reporter_is_a_listed_system_unit(tmp_path):
    # Static unit templates carry system-unit User=/Group=.
    for name in WATCHED_ONESHOT_SERVICES:
        text = (SYSTEMD_DIR / name).read_text(encoding="utf-8")
        assert "User=@USER@" in text and "Group=@USER@" in text, f"{name} must run as configured system User/Group"

    # oc_usage_db targets /etc/systemd/system with User=daniel347x and system systemctl (no --user).
    assert oc_usage_db.UNIT_DIR == Path("/etc/systemd/system")
    calls: list[tuple[str, ...]] = []

    def fake_runner(*cmd: str):
        calls.append(cmd)
        return subprocess.CompletedProcess(["systemctl", *cmd], 0, "ok\n", "")

    rc = oc_usage_db.timers("install", unit_dir=tmp_path, runner=fake_runner)
    assert rc == 0
    assert calls[0] == ("daemon-reload",)
    assert calls[1][0] == "enable" and "--now" in calls[1]
    for unit, expected_limit in USAGE_DB_TIMERS.items():
        svc = (tmp_path / f"{unit}.service").read_text(encoding="utf-8")
        tmr = (tmp_path / f"{unit}.timer").read_text(encoding="utf-8")
        assert "User=daniel347x" in svc and "Group=daniel347x" in svc
        assert "Environment=HOME=/home/daniel347x" in svc
        assert f"TimeoutStartSec={expected_limit}" in svc
        assert f"TimeoutStopSec={expected_limit}" in svc
        assert "engine stopped" in svc
        assert "[Timer]" in tmr and "WantedBy=timers.target" in tmr

    rc_un = oc_usage_db.timers("uninstall", unit_dir=tmp_path, runner=fake_runner)
    assert rc_un == 0
    for unit in USAGE_DB_TIMERS:
        assert not (tmp_path / f"{unit}.service").exists()
        assert not (tmp_path / f"{unit}.timer").exists()
