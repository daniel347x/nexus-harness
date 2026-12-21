"""Acceptance tests for seat_roles.py registries and ForkReports (T3-P3a / WO-6 & WO-21 part 2)."""
from __future__ import annotations

import importlib
from pathlib import Path
import subprocess
import sys

import pytest

from engine.store import Store

REPO = Path(__file__).resolve().parent.parent
SCRIPTS = REPO / "scripts"
T0 = 1_750_000_000.0

CC_MGR = "cc-00000000-0000-4000-8000-000000000100"
CC_FORK_1 = "cc-00000000-0000-4000-8000-000000000101"
CC_FORK_2 = "cc-00000000-0000-4000-8000-000000000102"


# ---------------------------------------------------------------------------
# 1. seat_roles.py pure stdlib + TOML registries + fail-closed corruption checks
# ---------------------------------------------------------------------------

def test_at_t3_06_seat_roles_bare_python3_I_stdlib_and_api():
    assert (REPO / "config" / "seat_roles.toml").is_file()
    assert (REPO / "config" / "launch_modes.toml").is_file()
    assert not (REPO / "config" / "seat_roles.json").exists(), "N6: zero JSON twin for seat_roles.toml"
    assert not (REPO / "config" / "launch_modes.json").exists(), "N6: zero JSON twin for launch_modes.toml"

    # Bare python3 -I import check: zero engine.* imports, pure stdlib tomllib
    proc = subprocess.run(
        [
            sys.executable, "-I", "-c",
            f"import sys; sys.path.insert(0, {str(SCRIPTS)!r}); "
            "import seat_roles; "
            "assert seat_roles.SEAT_ROLES == ('worker', 'helper', 'base', 'desk-run', 'desk-explain', 'desk-grill', 'relay-leg', 'relay-auditor', 'manager_fork', 'catch-up'); "
            "assert seat_roles.LAUNCH_ROLES == ('conductor', 'worker', 'helper', 'base', 'desk-run', 'desk-explain', 'desk-grill', 'relay-leg', 'relay-auditor', 'catch-up'); "
            "assert not any(m == 'engine' or m.startswith('engine.') for m in sys.modules); "
            "assert seat_roles.default_fork_doorbell() == 'auto'; "
            "assert set(seat_roles.fork_doorbells()) == {'auto', 'launch', 'program'}; "
            "assert seat_roles.fork_receipt_tag('quick_fork') == 'prog-fork-result'; "
            "assert seat_roles.fork_receipt_tag('forklift') == 'prog-forklift'",
        ],
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert proc.returncode == 0, f"Bare python3 -I seat_roles check failed: {proc.stderr}"

    seat_roles = importlib.import_module("seat_roles")
    assert seat_roles.all_seat_roles() == ("manager", "manager_sub", "conductor", "worker", "helper", "base", "standing", "desk-run", "desk-explain", "desk-grill", "relay-leg", "relay-auditor", "manager_fork", "catch-up")
    assert seat_roles.concurrency_capped_roles() == ("worker", "helper", "base", "desk-run", "desk-explain", "desk-grill", "relay-leg", "relay-auditor", "manager_fork", "catch-up")
    assert seat_roles.launchable_roles() == ("conductor", "worker", "helper", "base", "desk-run", "desk-explain", "desk-grill", "relay-leg", "relay-auditor", "catch-up")
    assert "manager_fork" not in seat_roles.launchable_roles()
    assert "fork_exclusions" not in seat_roles.load_seat_roles()
    assert not hasattr(seat_roles, "excluded_from_cap_fork_sources")
    assert set(seat_roles.launch_modes()) == {"quick", "conductor", "dispatch", "fork", "forklift", "base", "standing"}
    assert set(seat_roles.fork_kinds()) == {"quick_fork", "forklift"}
    assert set(seat_roles.route_kinds()) == {"steered", "waiting", "ask_dan", "launched", "boom", "done"}
    assert set(seat_roles.program_dispositions()) == {"engaged", "resumed", "created", "declined", "none"}
    assert seat_roles.normalize_launch_modes(None) == ("quick",)
    assert seat_roles.normalize_launch_modes(["quick", "conductor"]) == ("quick", "conductor")


def test_at_t3_06_seat_roles_corrupt_toml_and_subset_violations_fail_closed(tmp_path):
    seat_roles = importlib.import_module("seat_roles")

    bad_toml = tmp_path / "bad_roles.toml"
    bad_toml.write_text("schema_version = [unclosed", encoding="utf-8")
    with pytest.raises(seat_roles.InvalidSeatRolesConfig):
        seat_roles.concurrency_capped_roles(path=bad_toml)

    bad_version = tmp_path / "wrong_ver.toml"
    bad_version.write_text(
        'schema_version = 99\n[roles]\nall = ["worker"]\nlaunchable_by_script = ["worker"]\n'
        'concurrency_capped = ["worker"]\nmanager_only = []\n',
        encoding="utf-8",
    )
    with pytest.raises(seat_roles.InvalidSeatRolesConfig):
        seat_roles.concurrency_capped_roles(path=bad_version)

    # Manager-only roles remain forbidden in the capped cohort even though they are known.
    bad_subset = tmp_path / "bad_subset.toml"
    bad_subset.write_text(
        'schema_version = 1\n[roles]\nall = ["manager", "worker"]\n'
        'launchable_by_script = ["worker"]\nconcurrency_capped = ["manager"]\nmanager_only = ["manager"]\n',
        encoding="utf-8",
    )
    with pytest.raises(seat_roles.InvalidSeatRolesConfig, match="concurrency_capped overlap"):
        seat_roles.concurrency_capped_roles(path=bad_subset)

    bad_modes = tmp_path / "bad_modes.toml"
    bad_modes.write_text("schema_version = 2\n[modes]\nvalues = ['quick']\n", encoding="utf-8")
    with pytest.raises(seat_roles.InvalidLaunchModesConfig):
        seat_roles.launch_modes(path=bad_modes)


def test_capped_fork_role_need_not_be_script_launchable_and_unknown_tables_are_inert(tmp_path):
    seat_roles = importlib.import_module("seat_roles")
    config = tmp_path / "fork_roles.toml"
    config.write_text(
        'schema_version = 1\n[roles]\nall = ["worker", "manager_fork"]\n'
        'launchable_by_script = ["worker"]\nconcurrency_capped = ["manager_fork"]\nmanager_only = []\n'
        '[fork_exclusions]\nexcluded_from_cap_fork_sources = ["retired_unknown_role"]\n',
        encoding="utf-8",
    )
    assert seat_roles.concurrency_capped_roles(path=config) == ("manager_fork",)
    config.write_text(config.read_text().replace('concurrency_capped = ["manager_fork"]', 'concurrency_capped = ["unknown"]'))
    with pytest.raises(seat_roles.InvalidSeatRolesConfig, match="not a subset"):
        seat_roles.concurrency_capped_roles(path=config)


# ---------------------------------------------------------------------------
# 2. ForkReports atomic CAS writer, H19 validation, deterministic renderer
# ---------------------------------------------------------------------------

def test_at_t3_06_fork_reports_record_cas_validation_and_renderer():
    forks = importlib.import_module("engine.seats.forks")
    assert forks.SCHEMA_NAME == "seats.forks"

    store = Store.memory()
    fr = forks.ForkReports(store)

    rec = fr.record(
        CC_FORK_1,
        manager_session_num=397,
        manager_session_sub="a",
        manager_session_id=CC_MGR,
        fork_kind="forklift",
        route_kind="launched",
        route_summary="Launched quick program",
        ring_mode="at_end",
        ring_reason="Quick program runs short",
        receipt_ap="[ap:RCPT01]",
        human_page_ap="[ap:HUMN01]",
        programs=[
            {"program_ap": "[ap:PRG001]", "disposition": "created", "note": "Started quick program"},
            {"program_ap": None, "disposition": "none", "note": "No other programs touched"},
        ],
        reported_at=T0,
    )
    assert rec["fork_session"] == CC_FORK_1
    assert rec["version"] == 1
    assert rec["ring_mode"] == "at_end"
    assert rec["route_kind"] == "launched"

    # Verify rows committed in seats_fork_reports + seats_fork_programs
    rows = store.read("SELECT fork_session, manager_session_num, manager_session_sub, ring_mode, version FROM seats_fork_reports")
    assert len(rows) == 1 and tuple(rows[0]) == (CC_FORK_1, 397, "a", "at_end", 1)
    progs = store.read("SELECT seq, program_ap, disposition FROM seats_fork_programs WHERE fork_session=? ORDER BY seq", (CC_FORK_1,))
    assert [tuple(r) for r in progs] == [(1, "[ap:PRG001]", "created"), (2, None, "none")]

    # CAS version conflict rejected
    conflict_cls = getattr(forks, "SeatsConflict", Exception)
    with pytest.raises(conflict_cls):
        fr.record(
            CC_FORK_1,
            manager_session_num=397,
            manager_session_sub="a",
            manager_session_id=CC_MGR,
            fork_kind="forklift",
            route_kind="done",
            reported_at=T0 + 10,
            expected_version=99,
        )

    # Correct expected_version advances version cleanly
    rec2 = fr.record(
        CC_FORK_1,
        manager_session_num=397,
        manager_session_sub="a",
        manager_session_id=CC_MGR,
        fork_kind="forklift",
        route_kind="done",
        ring_mode="now",
        receipt_ap="[ap:RCPT01]",
        human_page_ap="[ap:HUMN01]",
        programs=[{"program_ap": "[ap:PRG001]", "disposition": "engaged", "note": "Updated"}],
        reported_at=T0 + 20,
        expected_version=1,
    )
    assert rec2["version"] == 2

    # H19 / enum validation rejects bad session ID, bad AP-ID, bad route_kind, bad ring_mode
    with pytest.raises(Exception):
        fr.record("not-a-valid-sid", manager_session_num=1, manager_session_id=CC_MGR,
                  fork_kind="quick_fork", route_kind="done", reported_at=T0)
    with pytest.raises(Exception):
        fr.record(CC_FORK_2, manager_session_num=1, manager_session_id=CC_MGR,
                  fork_kind="quick_fork", route_kind="done", receipt_ap="bad-ap", reported_at=T0)
    with pytest.raises(Exception):
        fr.record(CC_FORK_2, manager_session_num=1, manager_session_id=CC_MGR,
                  fork_kind="quick_fork", route_kind="bogus_route", reported_at=T0)

    # Deterministic one-way Markdown renderer preserves ROUTE:, Programs:, For the human ->, RING:
    md1 = forks.render_report_markdown(rec)
    md2 = forks.render_report_markdown(rec)
    assert md1 == md2
    assert "ROUTE:" in md1
    assert "Programs:" in md1
    assert "[ap:PRG001]" in md1
    assert "For the human → [ap:HUMN01]" in md1
    assert "RING:" in md1
