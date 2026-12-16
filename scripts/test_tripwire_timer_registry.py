"""Unit 8 O9 / X-12 tests for the ONE declared Engine Room timer registry (config/field_ownership.toml).

Implements all 7 locked test IDs from 15-s15-FFE6L8.md:332-333 plus synthetic enable-time
registry gate proofs:
  - Immediate O9 proofs (synthetic tmp_path registries):
      * test_tripwire_reads_registry_no_runtime_scan_or_default_timers
      * test_pause_timers_records_not_found_by_name_never_inactive
      * test_enable_time_gate_refuses_missing_or_mismatched_manager_and_admits_declared
  - Faithful repo-wide X-12 completeness tests (honest named expected-reds until C0 and
    timer-owning units populate all 29 C7 [[units]] rows, align run-class rows, and move
    installers onto registry-driven enable/manager reads; NEVER skipped or xfailed):
      * test_every_systemd_timer_template_declared_with_valid_class
      * test_no_private_installer_timer_list_or_unregistered_timer_writer
      * test_bidirectional_no_stale_retired_or_renamed_timer_row
      * test_verified_deleters_usage_db_build_oc_vitals_oc_wfsize_are_pause
      * test_installers_read_manager_solely_from_registry_row
"""
from __future__ import annotations

import ast
import os
from pathlib import Path
import pwd
import re
import subprocess
import sys
from typing import Any

import pytest

SCRIPTS_DIR = Path(__file__).resolve().parent
REPO_ROOT = SCRIPTS_DIR.parent
SYSTEMD_DIR = SCRIPTS_DIR / "systemd"
REGISTRY_PATH = REPO_ROOT / "config" / "field_ownership.toml"

if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import oc_tripwire as tw  # noqa: E402

_CURRENT_USER = pwd.getpwuid(os.getuid()).pw_name
_RETIRED_TIMERS = frozenset({
    "oc-desk-sweep.timer",
    "oc-engine.timer",
    "oc-engine-check.timer",
    "oc-strands.timer",
    "oc-marks.timer",
})
_PRIVATE_TIMER_DICT_RE = re.compile(r"^\s*TIMERS\s*=\s*\{", re.MULTILINE)
_ENABLE_TOKEN_RE = re.compile(r"""['"]enable['"]""")
_REGISTRY_GATE_SYMBOLS = ("check_timer_registry_for_enable", "load_unit_registry")


def _make_cfg(tmp_path: Path, registry_path: Path | None = None) -> tw.Config:
    data: dict[str, Any] = {
        "mode": "halt",
        "user": _CURRENT_USER,
        "repo": str(REPO_ROOT),
        "state_dir": str(tmp_path / "state"),
        "folders": [],
        "claude_socket": str(tmp_path / "absent-host.sock"),
        "opencode_service_json": str(tmp_path / "absent-opencode.json"),
    }
    if registry_path is not None:
        data["registry_path"] = str(registry_path)
    cfg_path = tmp_path / "sentinels.toml"
    cfg_path.write_text('mode = "halt"\n', encoding="utf-8")
    return tw.Config(str(cfg_path), data)


def _write_synthetic_registry(tmp_path: Path, body: str) -> Path:
    path = tmp_path / "field_ownership.toml"
    path.write_text(body, encoding="utf-8")
    return path


def _iter_production_scripts() -> list[Path]:
    out: list[Path] = []
    for path in sorted(SCRIPTS_DIR.rglob("*.py")):
        rel_parts = path.relative_to(SCRIPTS_DIR).parts
        if any(p.startswith((".", "__pycache__", ".venv")) for p in rel_parts):
            continue
        name = path.name
        if name.startswith("test_") or name in ("conftest.py", "oc_tripwire.py", "oc_tripwire_drill.py"):
            continue
        out.append(path)
    return out


def _is_timer_installer_script(src: str) -> bool:
    if _PRIVATE_TIMER_DICT_RE.search(src):
        return True
    if "[Timer]" in src and ".timer" in src:
        return True
    if ".timer" in src and _ENABLE_TOKEN_RE.search(src):
        return True
    return False


# ------------------------------------------------------------------------------ immediate O9 X-12 proofs


def test_tripwire_reads_registry_no_runtime_scan_or_default_timers(tmp_path: Path) -> None:
    """pause_timers reads ONLY the ONE declared unit registry; zero DEFAULT_TIMERS, MAIL_UNITS, or list-unit-files."""
    assert not hasattr(tw, "DEFAULT_TIMERS")
    assert not hasattr(tw, "MAIL_UNITS")

    src = (SCRIPTS_DIR / "oc_tripwire.py").read_text(encoding="utf-8")
    tree = ast.parse(src)
    assert not any(
        isinstance(node, ast.Constant) and isinstance(node.value, str) and "list-unit-files" in node.value
        for node in ast.walk(tree)
    )
    assert "DEFAULT_TIMERS" not in src
    assert "MAIL_UNITS" not in src

    reg = _write_synthetic_registry(
        tmp_path,
        '[[units]]\n'
        'unit = "oc-archive-daily.service"\n'
        'owner_unit = "unit7"\n'
        'manager = "system"\n'
        'class = "timer_job"\n'
        'timer = "oc-archive-daily.timer"\n'
        'halt_class = "pause"\n\n'
        '[[units]]\n'
        'unit = "oc-user-cleaner.service"\n'
        'owner_unit = "unit9"\n'
        'manager = "user"\n'
        'class = "timer_job"\n'
        'timer = "oc-user-cleaner.timer"\n'
        'halt_class = "pause"\n\n'
        '[[units]]\n'
        'unit = "oc-infra-watch.service"\n'
        'owner_unit = "unit4"\n'
        'manager = "system"\n'
        'class = "timer_job"\n'
        'timer = "oc-infra-watch.timer"\n'
        'halt_class = "run"\n',
    )
    cfg = _make_cfg(tmp_path, registry_path=reg)

    states = {
        ("system", "oc-archive-daily.timer"): ("loaded", "active"),
        ("system", "oc-archive-daily.service"): ("loaded", "active"),
        ("user", "oc-user-cleaner.timer"): ("loaded", "active"),
        ("user", "oc-user-cleaner.service"): ("loaded", "inactive"),
    }
    calls: list[tuple[str, tuple[str, ...]]] = []

    def _fake_systemctl(_cfg: tw.Config, scope: str, *args: str) -> subprocess.CompletedProcess:
        calls.append((scope, args))
        assert "list-unit-files" not in args
        if args[:3] == ("show", "-p", "LoadState,ActiveState"):
            load_st, act_st = states[(scope, args[-1])]
            return subprocess.CompletedProcess(list(args), 0, f"{load_st}\n{act_st}\n", "")
        if args[:1] == ("list-units",):
            stdout = (
                "oc-pass-42-1.service loaded active running ordinary\n"
                "oc-pass-recovery-43-1.service loaded active running recovery\n"
            )
            return subprocess.CompletedProcess(list(args), 0, stdout, "")
        return subprocess.CompletedProcess(list(args), 0, "", "")

    res = tw.pause_timers(cfg, registry_path=reg, run_systemctl=_fake_systemctl)
    assert res["status"] == "done"
    assert [(r["manager"], r["unit"]) for r in res["stopped"]] == [
        ("system", "oc-archive-daily.timer"),
        ("user", "oc-user-cleaner.timer"),
    ]
    assert [(r["manager"], r["unit"]) for r in res["frozen"]] == [
        ("system", "oc-archive-daily.service"),
    ]
    assert [r["unit"] for r in res["pass_units_frozen"]] == ["oc-pass-42-1.service"]
    # run-class unit never queried or touched by pause_timers; oc-pass-recovery-* never frozen.
    assert not any("oc-infra-watch" in a[-1] or "oc-pass-recovery" in a[-1] for _, a in calls)

    # Unreadable / empty / invalid registry fails closed (never silently skips).
    bad_reg = _write_synthetic_registry(tmp_path, 'units = []\n')
    with pytest.raises(ValueError, match="non-empty"):
        tw.load_unit_registry(bad_reg)
    bad_res = tw.pause_timers(cfg, registry_path=bad_reg, run_systemctl=_fake_systemctl)
    assert bad_res["status"] == "not known" and "registry_unreadable" in bad_res["reason"]


def test_pause_timers_records_not_found_by_name_never_inactive(tmp_path: Path) -> None:
    """pause_timers queries LoadState+ActiveState and records LoadState=not-found by name, never coercing to inactive."""
    reg = _write_synthetic_registry(
        tmp_path,
        '[[units]]\n'
        'unit = "oc-present.service"\n'
        'owner_unit = "unit8"\n'
        'manager = "system"\n'
        'class = "timer_job"\n'
        'timer = "oc-present.timer"\n'
        'halt_class = "pause"\n\n'
        '[[units]]\n'
        'unit = "oc-missing.service"\n'
        'owner_unit = "unit8"\n'
        'manager = "user"\n'
        'class = "timer_job"\n'
        'timer = "oc-missing.timer"\n'
        'halt_class = "pause"\n\n'
        '[[units]]\n'
        'unit = "oc-broken.service"\n'
        'owner_unit = "unit8"\n'
        'manager = "system"\n'
        'class = "timer_job"\n'
        'timer = "oc-broken.timer"\n'
        'halt_class = "pause"\n',
    )
    cfg = _make_cfg(tmp_path, registry_path=reg)
    stop_calls: list[tuple[str, str]] = []

    def _fake_systemctl(_cfg: tw.Config, scope: str, *args: str) -> subprocess.CompletedProcess:
        if args[:3] == ("show", "-p", "LoadState,ActiveState"):
            u = args[-1]
            if u == "oc-present.timer":
                return subprocess.CompletedProcess(list(args), 0, "loaded\nactive\n", "")
            if u == "oc-present.service":
                return subprocess.CompletedProcess(list(args), 0, "loaded\ninactive\n", "")
            if u in ("oc-missing.timer", "oc-missing.service"):
                return subprocess.CompletedProcess(list(args), 0, "not-found\ninactive\n", "")
            if u == "oc-broken.timer":
                return subprocess.CompletedProcess(list(args), 1, "", "bus unreachable")
            return subprocess.CompletedProcess(list(args), 0, "loaded\ninactive\n", "")
        if args[:1] == ("list-units",):
            return subprocess.CompletedProcess(list(args), 0, "", "")
        if args[:1] == ("stop",):
            stop_calls.append((scope, args[-1]))
            return subprocess.CompletedProcess(list(args), 0, "", "")
        return subprocess.CompletedProcess(list(args), 0, "", "")

    res = tw.pause_timers(cfg, registry_path=reg, run_systemctl=_fake_systemctl)
    assert res["unit_states"]["user:oc-missing.timer"]["status"] == "not-found"
    assert res["unit_states"]["user:oc-missing.service"]["status"] == "not-found"
    assert {"unit": "oc-missing.timer", "manager": "user", "load_state": "not-found"} in res["not_found"]
    assert {"unit": "oc-missing.service", "manager": "user", "load_state": "not-found"} in res["not_found"]
    assert res["unit_states"]["system:oc-broken.timer"]["status"] == "not known"
    assert res["status"] == "not known"
    assert stop_calls == [("system", "oc-present.timer")]


def test_enable_time_gate_refuses_missing_or_mismatched_manager_and_admits_declared(tmp_path: Path) -> None:
    """check_timer_registry_for_enable admits declared timers with matching manager and refuses absent/mismatched ones."""
    reg = _write_synthetic_registry(
        tmp_path,
        '[[units]]\n'
        'unit = "oc-sample.service"\n'
        'owner_unit = "unit8"\n'
        'manager = "system"\n'
        'class = "timer_job"\n'
        'timer = "oc-sample.timer"\n'
        'halt_class = "pause"\n',
    )

    good_sys_dir = tmp_path / "systemd" / "system"
    good_sys_dir.mkdir(parents=True)
    good_timer = good_sys_dir / "oc-sample.timer"
    good_timer.write_text("[Unit]\n[Timer]\nOnBootSec=1m\n[Install]\nWantedBy=timers.target\n", encoding="utf-8")

    # Admitted: declared timer, matching explicit manager and matching path.
    row = tw.check_timer_registry_for_enable(
        "oc-sample.timer",
        manager="system",
        timer_path=good_timer,
        registry_path=reg,
    )
    assert row["timer"] == "oc-sample.timer" and row["manager"] == "system" and row["halt_class"] == "pause"

    # Refused: undeclared timer.
    with pytest.raises(ValueError, match="timer_not_in_registry"):
        tw.check_timer_registry_for_enable("oc-undeclared.timer", manager="system", registry_path=reg)

    # Refused: explicit manager mismatch.
    with pytest.raises(ValueError, match="manager_mismatch"):
        tw.check_timer_registry_for_enable("oc-sample.timer", manager="user", registry_path=reg)

    # Refused: timer_path under systemd/user/ disagrees with registry manager=system.
    bad_user_dir = tmp_path / "systemd" / "user"
    bad_user_dir.mkdir(parents=True)
    bad_path_timer = bad_user_dir / "oc-sample.timer"
    bad_path_timer.write_text("[Timer]\nOnBootSec=1m\n", encoding="utf-8")
    with pytest.raises(ValueError, match="timer_path_manager_mismatch"):
        tw.check_timer_registry_for_enable("oc-sample.timer", timer_path=bad_path_timer, registry_path=reg)

    # Refused: timer_path header `# manager: user` disagrees with registry manager=system.
    bad_hdr_timer = tmp_path / "hdr.timer"
    bad_hdr_timer.write_text("# manager: user\n[Timer]\nOnBootSec=1m\n", encoding="utf-8")
    with pytest.raises(ValueError, match="timer_path_manager_mismatch"):
        tw.check_timer_registry_for_enable("oc-sample.timer", timer_path=bad_hdr_timer, registry_path=reg)

    # Refused: timer_path WantedBy=default.target implies user manager.
    bad_wb_timer = tmp_path / "wb.timer"
    bad_wb_timer.write_text("[Install]\nWantedBy=default.target\n", encoding="utf-8")
    with pytest.raises(ValueError, match="timer_path_manager_mismatch"):
        tw.check_timer_registry_for_enable("oc-sample.timer", timer_path=bad_wb_timer, registry_path=reg)

    # Refused: invalid timer unit name or invalid manager.
    with pytest.raises(ValueError, match="invalid_timer_unit"):
        tw.check_timer_registry_for_enable("oc-sample.service", registry_path=reg)
    with pytest.raises(ValueError, match="invalid_manager"):
        tw.check_timer_registry_for_enable("oc-sample.timer", manager="global", registry_path=reg)


# ------------------------------------------------------------------------------ faithful repo-wide completeness tests (X-12)


def test_every_systemd_timer_template_declared_with_valid_class() -> None:
    """Every scripts/systemd/*.timer template must be declared in config/field_ownership.toml [[units]] with valid manager & halt_class."""
    rows = tw.load_unit_registry(REGISTRY_PATH)
    by_timer = {r["timer"]: r for r in rows if r.get("timer")}
    templates = sorted(p.name for p in SYSTEMD_DIR.glob("*.timer"))
    assert templates, f"no *.timer templates found in {SYSTEMD_DIR}"

    missing = [t for t in templates if t not in by_timer]
    bad = [
        (t, by_timer[t]["manager"], by_timer[t]["halt_class"])
        for t in templates
        if t in by_timer
        and (by_timer[t]["manager"] not in tw.VALID_MANAGERS or by_timer[t]["halt_class"] not in tw.VALID_HALT_CLASSES)
    ]
    assert not missing and not bad, (
        f"X-12 completeness gap in {REGISTRY_PATH}: "
        f"missing [[units]] timer rows={missing}; invalid rows={bad}"
    )


def test_no_private_installer_timer_list_or_unregistered_timer_writer() -> None:
    """No production script may keep a private TIMERS dict or write/enable .timer units without the X-12 registry gate."""
    offenders: list[str] = []
    for path in _iter_production_scripts():
        src = path.read_text(encoding="utf-8")
        rel = str(path.relative_to(REPO_ROOT))
        if _PRIVATE_TIMER_DICT_RE.search(src):
            offenders.append(f"{rel}: private TIMERS dict")
        if "[Timer]" in src and ".timer" in src and not any(sym in src for sym in _REGISTRY_GATE_SYMBOLS):
            offenders.append(f"{rel}: inline [Timer] writer without X-12 registry read")
        elif ".timer" in src and _ENABLE_TOKEN_RE.search(src) and not any(sym in src for sym in _REGISTRY_GATE_SYMBOLS):
            offenders.append(f"{rel}: enables .timer without X-12 enable-time gate")
    assert not offenders, "Private timer lists or unregistered timer writers/enablers found:\n- " + "\n- ".join(offenders)


def test_bidirectional_no_stale_retired_or_renamed_timer_row() -> None:
    """Exact 1-to-1 equality between config/field_ownership.toml timer rows and scripts/systemd/*.timer templates; zero retired timers."""
    rows = tw.load_unit_registry(REGISTRY_PATH)
    registry_timers = {r["timer"] for r in rows if r.get("timer")}
    template_timers = {p.name for p in SYSTEMD_DIR.glob("*.timer")}

    retired_in_reg = sorted(t for t in registry_timers if t in _RETIRED_TIMERS or t.startswith("oc-mail-"))
    retired_in_tpl = sorted(t for t in template_timers if t in _RETIRED_TIMERS or t.startswith("oc-mail-"))
    assert not retired_in_reg and not retired_in_tpl, (
        f"Retired timers still present: registry={retired_in_reg}, templates={retired_in_tpl}"
    )

    only_in_registry = sorted(registry_timers - template_timers)
    only_in_templates = sorted(template_timers - registry_timers)
    assert not only_in_registry and not only_in_templates, (
        f"Registry/template mismatch: only_in_registry={only_in_registry}; only_in_templates={only_in_templates}"
    )


def test_verified_deleters_usage_db_build_oc_vitals_oc_wfsize_are_pause() -> None:
    """Body-verified deleters (usage-db-build, oc-vitals, oc-wfsize, oc-archive-daily) are pause; verified observers are run."""
    rows = tw.load_unit_registry(REGISTRY_PATH)
    by_timer = {r["timer"]: r for r in rows if r.get("timer")}

    expected_pause = (
        "usage-db-build.timer",
        "oc-vitals.timer",
        "oc-wfsize.timer",
        "oc-archive-daily.timer",
    )
    expected_run = (
        "usage-db-sample.timer",
        "oc-upgrade-watch.timer",
        "oc-infra-watch.timer",
    )
    mismatches: list[str] = []
    for timer in expected_pause:
        row = by_timer.get(timer)
        if row is None or row.get("halt_class") != "pause":
            mismatches.append(f"{timer}: expected halt_class='pause', got {row.get('halt_class') if row else 'MISSING'!r}")
    for timer in expected_run:
        row = by_timer.get(timer)
        if row is None or row.get("halt_class") != "run":
            mismatches.append(f"{timer}: expected halt_class='run', got {row.get('halt_class') if row else 'MISSING'!r}")
    assert not mismatches, "Verified halt_class mismatches in config/field_ownership.toml:\n- " + "\n- ".join(mismatches)


def test_installers_read_manager_solely_from_registry_row() -> None:
    """Every timer installer reads manager ('system'|'user') solely from the ONE unit registry row (single statement of manager)."""
    offenders: list[str] = []
    for path in _iter_production_scripts():
        src = path.read_text(encoding="utf-8")
        if not _is_timer_installer_script(src):
            continue
        rel = str(path.relative_to(REPO_ROOT))
        if not any(sym in src for sym in _REGISTRY_GATE_SYMBOLS):
            offenders.append(f"{rel}: does not read manager from ONE unit registry")
    assert not offenders, (
        "Timer installers hardcoding systemd manager instead of reading the ONE unit registry row:\n- "
        + "\n- ".join(offenders)
    )
