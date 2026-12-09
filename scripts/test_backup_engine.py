"""Real-ext4, real-SQLite & real-Git end-to-end tests for scripts/backup/engine.py (MasterSpec [ap:K22O85])."""
from __future__ import annotations

import json
import os
import sqlite3
import subprocess
import sys
import tarfile
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

SCRIPTS_DIR = Path(__file__).resolve().parent
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

from backup import catalog, decisions, engine, health, vault
from backup.decisions import DecisionRequest
from backup.engine import (
    BackupPorts,
    apply_decisions,
    plan_thinning,
    prune_now,
    run_library,
    run_tier,
    run_verify,
    scan_unaccounted,
)
from backup.health import UnitState, latch_domain_alarms
from backup.vault import EXIT_ALARM, init_vaults, list_snapshots


class _FakeSystemd:
    def unit_states(self, units):
        return {}


class _FixedClock:
    def __init__(self, dt: datetime) -> None:
        self.dt = dt

    def utc_now(self) -> datetime:
        return self.dt

    def local_now(self) -> datetime:
        return self.dt.astimezone()


def _ports(dt: datetime) -> BackupPorts:
    return BackupPorts(_FakeSystemd(), vault.DefaultLibrarySettingsPort(), vault.DefaultSudoReadPort(), _FixedClock(dt))


def _create_sqlite(db_path: Path, rows: list[tuple[int, str]]) -> None:
    db_path.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(str(db_path))
    try:
        con.execute("CREATE TABLE IF NOT EXISTS t (id INTEGER PRIMARY KEY, v TEXT)")
        con.executemany("INSERT OR REPLACE INTO t VALUES (?, ?)", rows)
        con.commit()
    finally:
        con.close()


def _make_engine_fixture(tmp_path: Path, *, with_git: bool = False, with_library: bool = False):
    home = tmp_path / "home"
    local_root = tmp_path / "vault"
    state_dir = tmp_path / "state"
    dec_dir = tmp_path / "decisions"
    lib_root = tmp_path / "library" if with_library else None
    repos_root = tmp_path / "repos"

    (home / ".config" / "opencode").mkdir(parents=True)
    for i in range(12):
        (home / ".config" / "opencode" / f"f{i:02d}.txt").write_text(f"payload-{i}\n" * 10, encoding="utf-8")
    (home / ".claude").mkdir(parents=True)
    (home / ".claude" / "settings.json").write_text('{"ok": true}\n', encoding="utf-8")
    (home / ".claude" / "settings.local.json").write_text('{"local": true}\n', encoding="utf-8")
    (home / ".claude" / "projects").mkdir(parents=True)
    (home / ".claude" / "projects" / "conv.jsonl").write_text('{"msg": 1}\n', encoding="utf-8")
    (home / ".local" / "state" / "opencode-companion" / "claude-headless").mkdir(parents=True)
    (home / ".local" / "state" / "opencode-companion" / "claude-headless" / "run.txt").write_text("run\n", encoding="utf-8")
    (home / ".local" / "state" / "opencode-companion" / "openai-usage-2026-12.jsonl").write_text('{"u": 1}\n', encoding="utf-8")
    _create_sqlite(home / ".local" / "state" / "opencode-companion" / "engine" / "engine.sqlite3", [(1, "eng")])
    _create_sqlite(home / ".local" / "share" / "opencode" / "opencode.db", [(1, "oc")])

    groups: dict[str, dict] = {
        "A": {
            "title": "allowlist A",
            "kind": "tree",
            "criticality": "critical",
            "retention_domain": "ladder",
            "shrink_policy": "strict",
            "sources": [".config/opencode", ".claude/settings*"],
            "required": [".config/opencode", ".claude/settings.json"],
            "exclude": [],
            "tiers": ["15m", "daily"],
        },
        "N": {
            "title": "engine DB",
            "kind": "sqlite",
            "source": ".local/state/opencode-companion/engine/engine.sqlite3",
            "criticality": "critical",
            "retention_domain": "engine",
            "shrink_policy": "strict",
            "folder": "engine",
            "level": 1,
            "required": True,
            "tiers": ["15m", "daily"],
            "library": {"daily": True},
        },
        "B": {
            "title": "OpenCode DB",
            "kind": "sqlite",
            "source": ".local/share/opencode/opencode.db",
            "criticality": "critical",
            "retention_domain": "ladder",
            "shrink_policy": "strict",
            "required": True,
            "tiers": ["15m", "daily"],
        },
        "C": {
            "title": "transcripts + optional gemini",
            "kind": "tree",
            "delta": True,
            "criticality": "critical",
            "retention_domain": "ladder",
            "shrink_policy": "strict",
            "sources": [
                ".claude/projects",
                ".local/state/opencode-companion/claude-headless",
                ".gemini/antigravity-cli/conversations",
            ],
            "required": [".claude/projects", ".local/state/opencode-companion/claude-headless"],
            "exclude": [],
            "tiers": ["15m", "daily"],
        },
        "S": {
            "title": "durable state delta",
            "kind": "tree",
            "delta": True,
            "criticality": "standard",
            "retention_domain": "state",
            "shrink_policy": "floor_only",
            "shrink_floor": {"min_files": 0},
            "folder": "state",
            "sources": [".local/state/opencode-companion/openai-usage-*.jsonl"],
            "required": [],
            "exclude": [],
            "tiers": ["daily"],
        },
    }
    if with_git:
        repo = repos_root / "demo"
        repo.mkdir(parents=True)
        (repo / "README.md").write_text("hello\n", encoding="utf-8")
        subprocess.run(["git", "-C", str(repo), "init", "-q", "-b", "main"], check=True)
        subprocess.run(["git", "-C", str(repo), "config", "user.email", "t@t"], check=True)
        subprocess.run(["git", "-C", str(repo), "config", "user.name", "T"], check=True)
        subprocess.run(["git", "-C", str(repo), "add", "."], check=True)
        subprocess.run(["git", "-C", str(repo), "commit", "-qm", "init"], check=True)
        groups["K"] = {
            "title": "Git repos",
            "kind": "git",
            "criticality": "critical",
            "retention_domain": "git",
            "shrink_policy": "strict",
            "folder": "git",
            "tiers": ["daily"],
            "roots": [str(repos_root)],
            "exclude": [".git"],
            "exclude_worktree_roots": [],
            "second_root": None,
        }

    cfg = {
        "schema_version": 2,
        "user": "tester",
        "home": str(home),
        "local_root": str(local_root),
        "library_root": str(lib_root) if lib_root else None,
        "library_credentials": "none",
        "state_dir": str(state_dir),
        "decisions_dir": str(dec_dir),
        "universal_excludes": ["*.lock", "*.pid", "*.tmp", "*.part"],
        "watched_roots": [".config", ".local/state/opencode-companion", ".claude"],
        "known_unbacked": {".config": ["procps"]},
        "known_ephemeral": {".local/state/opencode-companion": ["backup"], ".claude": ["cache"]},
        "retention_domains": {
            "ladder": {"keep": {"15m": 2, "hourly": 2, "6h": 2, "daily": 2, "weekly": 2, "monthly": 2}, "max_removals_per_run": 4},
            "engine": {"keep": {"15m": 2, "hourly": 2, "daily": 2, "weekly": 2}, "max_removals_per_run": 4},
            "state": {"keep": {"daily": 2, "weekly": 2}, "max_removals_per_run": 4},
            "git": {"keep": {"newest": 1, "daily": 2, "weekly": 2}, "max_removals_per_run": 4},
            "library-daily": {"keep": {"daily": 2, "monthly_firsts": True}, "max_removals_per_run": 4},
            "library-weekly": {"keep": {"weekly": 2}, "max_removals_per_run": 4},
        },
        "ladder": {"15m": 2, "hourly": 2, "6h": 2, "daily": 2, "weekly": 2, "monthly": 2},
        "max_removals_per_run": 4,
        "shrink": {"limit": 0.3, "min_files": 5, "tree_min_bytes": 1024, "db_min_bytes": 1024},
        "stale_minutes": {"15m": 45, "daily": 1560, "library": 1560, "library_weekly": 11520, "verify": 11520},
        "busy_fail_minutes": {"default": 40, "daily": 60, "library": 180, "verify": 90},
        "stage_reserve_bytes": 1024 * 1024,
        "gzip_workers": 2,
        "groups": groups,
    }
    cfg_path = tmp_path / "backup.json"
    cfg_path.write_text(json.dumps(cfg), encoding="utf-8")
    cat = catalog.load_catalog(cfg_path, dec_dir)
    init_vaults(cat, now=datetime(2026, 12, 9, 10, 0, tzinfo=timezone.utc))
    return cat, cfg_path, home, local_root, state_dir, dec_dir


def test_glob_sources_optional_absent_and_incidental_corrupt_sqlite_degrades_and_surfaces(tmp_path):
    cat, _cfg, home, local_root, _state, dec_dir = _make_engine_fixture(tmp_path)
    t0 = datetime(2026, 12, 9, 10, 0, tzinfo=timezone.utc)

    # Run 0: clean daily base -> ok; glob sources packed; absent .gemini/antigravity-cli is optional_absent (NOT red/degraded)!
    code0, e0 = run_tier(cat, "daily", _ports(t0))
    assert code0 == 0 and e0["outcome"] == "ok"
    a_tar = local_root / "snapshots" / e0["snapshots"][0] / "A.tar.gz"
    with tarfile.open(a_tar, "r:gz") as tar:
        names = set(tar.getnames())
    assert ".claude/settings.json" in names and ".claude/settings.local.json" in names
    s_snap = next(s for s in e0["snapshots"] if s.endswith("-state"))
    with tarfile.open(local_root / "snapshots" / s_snap / "S.tar.gz", "r:gz") as tar:
        assert ".local/state/opencode-companion/openai-usage-2026-12.jsonl" in set(tar.getnames())
    h0 = json.loads((local_root / "receipts" / "health.json").read_text(encoding="utf-8"))
    assert h0["state"] == "ok"
    assert any(n["code"] == "optional_absent" for n in h0["notices"])

    # Drop an unrecoverable corrupt incidental SQLite inside Group A:
    bad_db = home / ".config" / "opencode" / "broken.sqlite3"
    bad_db.write_bytes(b"SQLite format 3\x00" + b"\xde\xad" * 2048)

    # Run 1 (15m): degrades cleanly (exit 0!), immediate notice consecutive==1 + Last-Good Pin, NOT in unaccounted yet!
    code1, e1 = run_tier(cat, "15m", _ports(t0 + timedelta(minutes=15)))
    assert code1 == 0 and e1["outcome"] == "degraded"
    h1 = json.loads((local_root / "receipts" / "health.json").read_text(encoding="utf-8"))
    assert h1["state"] == "degraded"
    deg1 = [n for n in h1["notices"] if n["code"] == "incidental_sqlite_unrecoverable"]
    assert len(deg1) == 1 and deg1[0]["consecutive"] == 1 and deg1[0]["pinned_snapshot"] is not None
    assert not any(u["source_kind"] == "degraded_capture" for u in h1["unaccounted"])

    # Run 2 (15m): consecutive==2 -> AUTOMATICALLY surfaced into health.json.unaccounted[] as degraded_capture!
    code2, e2 = run_tier(cat, "15m", _ports(t0 + timedelta(minutes=30)))
    assert code2 == 0 and e2["outcome"] == "degraded"
    h2 = json.loads((local_root / "receipts" / "health.json").read_text(encoding="utf-8"))
    deg2 = [n for n in h2["notices"] if n["code"] == "incidental_sqlite_unrecoverable"]
    assert deg2[0]["consecutive"] == 2
    surfaced = [u for u in h2["unaccounted"] if u["source_kind"] == "degraded_capture"]
    assert len(surfaced) == 1 and surfaced[0]["canonical_path"] == str(bad_db.resolve())

    # Recording an active action="ignore" decision suppresses the non-informational notice,
    # releases Last-Good Pin, omits it from default unaccounted[], and returns state cleanly to "ok" (C1, §5.6 #6)!
    decisions.create_decision(
        DecisionRequest("ignore", [str(bad_db)], "dan", "[ap:TEST]", "known benign corrupt scratch"),
        cat,
        dec_dir,
    )
    code3, _entry3 = run_tier(cat, "15m", _ports(t0 + timedelta(minutes=45)))
    assert code3 == 0
    h3 = json.loads((local_root / "receipts" / "health.json").read_text(encoding="utf-8"))
    assert h3["state"] == "ok", h3
    ign_notices = [n for n in h3["notices"] if n["code"] == "ignored_degraded"]
    assert len(ign_notices) == 1 and ign_notices[0]["pinned_snapshot"] is None
    assert not any(u["canonical_path"] == str(bad_db.resolve()) for u in h3["unaccounted"])


def test_unconditional_per_domain_thinning_and_universal_last_good_pin(tmp_path):
    cat, _cfg, home, local_root, _state, dec_dir = _make_engine_fixture(tmp_path)
    t0 = datetime(2026, 12, 9, 10, 0, tzinfo=timezone.utc)
    # Create 6 snapshots spaced 3h apart so both ladder and engine exceed keep=2.
    for i in range(6):
        code, _ = run_tier(cat, "15m", _ports(t0 + timedelta(hours=i * 3)))
        assert code == 0

    # Latch an alarm ONLY on domain "engine", and create another run -> "ladder" MUST thin unconditionally while "engine" stays paused!
    latch_domain_alarms(
        local_root,
        cat,
        [{"domain": "engine", "group": "N", "kind": "shrink", "detail": "N shrank"}],
        "20261209T2500Z-15m-engine",
        t0 + timedelta(hours=18),
    )
    snaps_before = list_snapshots(local_root)
    # Manually inject 2 extra old snapshots in both domains to make thinning observable.
    for extra_t, suffix in (
        ("20261208T0100Z-15m", None),
        ("20261208T0200Z-15m", None),
        ("20261208T0100Z-15m-engine", "engine"),
        ("20261208T0200Z-15m-engine", "engine"),
    ):
        d = local_root / "snapshots" / extra_t
        d.mkdir()
        (d / "receipt.json").write_text(
            json.dumps({"groups": {"N" if suffix else "A": {"status": "ok"}}, "depends_on": []}),
            encoding="utf-8",
        )

    plan = plan_thinning(
        list_snapshots(local_root),
        cat,
        latched_domains={"engine"},
        pinned_snapshots={"20261208T0100Z-15m": ["A:incidental_sqlite_unrecoverable"]},
    )
    remove_names = {r["name"] for r in plan["remove"]}
    # Engine domain paused -> neither engine snapshot removed.
    assert "20261208T0100Z-15m-engine" not in remove_names
    assert "20261208T0200Z-15m-engine" not in remove_names
    # Ladder domain NOT paused -> unpinned 0200Z removed, while pinned 0100Z protected by Last-Good Pin!
    assert "20261208T0200Z-15m" in remove_names
    assert "20261208T0100Z-15m" not in remove_names
    assert any("last-good pin" in why for why in plan["keep"]["20261208T0100Z-15m"])


def test_catalog_fingerprint_baseline_reset_and_shrink_credit_prevents_false_alarm(tmp_path):
    cat, _cfg, home, local_root, _state, dec_dir = _make_engine_fixture(tmp_path)
    t0 = datetime(2026, 12, 9, 10, 0, tzinfo=timezone.utc)

    # Simulate a v1 snapshot (no catalog_fingerprint) with 500 files -> v2 run with 14 files gets one-shot baseline_reset, ZERO alarm!
    v1_dir = local_root / "snapshots" / "20261209T0945Z-15m"
    v1_dir.mkdir()
    (v1_dir / "receipt.json").write_text(
        json.dumps(
            {
                "version": 1,
                "snapshot": "20261209T0945Z-15m",
                "tier": "15m",
                "started_at": "2026-12-09T09:45:00Z",
                "finished_at": "2026-12-09T09:45:10Z",
                "groups": {"A": {"status": "ok", "measure": {"files": 500, "bytes": 50_000_000}}},
            }
        ),
        encoding="utf-8",
    )
    code0, e0 = run_tier(cat, "15m", _ports(t0))
    assert code0 == 0 and e0["alarms"] == []
    assert any(n["code"] == "baseline_reset" and n["group"] == "A" for n in e0["notices"])

    # Now create a removable subfolder inside Group A with 10 files (so removing it shrinks Group A > 40%!).
    removable = home / ".config" / "opencode" / "old-sub"
    removable.mkdir()
    for i in range(10):
        (removable / f"r{i}.txt").write_text("shrink-me\n" * 50, encoding="utf-8")
    assert run_tier(cat, "15m", _ports(t0 + timedelta(minutes=15)))[0] == 0

    # Approve and execute delete via decide + apply_decisions -> shrink credit recorded -> next run has ZERO alarm!
    dec = decisions.create_decision(
        DecisionRequest("delete", [str(removable)], "dan", "[ap:3JKKW6]", "approved shrink"), cat, dec_dir
    )
    receipts = apply_decisions(cat, decision_id=dec.decision_id, decisions_dir=dec_dir)
    assert len(receipts) == 1 and receipts[0].targets[0].post_state == "deleted"

    code_after, e_after = run_tier(cat, "15m", _ports(t0 + timedelta(minutes=30)))
    assert code_after == 0, e_after
    assert e_after["alarms"] == []

    # Contrast: UNAPPROVED removal of >50% of Group A files MUST latch a scoped ladder alarm (exit 3)!
    for i in range(9):
        (home / ".config" / "opencode" / f"f{i:02d}.txt").unlink()
    code_alarm, e_alarm = run_tier(cat, "15m", _ports(t0 + timedelta(minutes=45)))
    assert code_alarm == EXIT_ALARM
    assert any(a["domain"] == "ladder" and a["group"] == "A" for a in e_alarm["alarms"])


def test_scan_unaccounted_persistence_active_holder_and_verify_delete_receipts(tmp_path):
    cat, _cfg, home, local_root, state_dir, dec_dir = _make_engine_fixture(tmp_path, with_git=True, with_library=True)
    t0 = datetime(2026, 12, 9, 10, 0, tzinfo=timezone.utc)

    # 1. Idle unrecognized dir under ~/.config surfaces immediately on run #1.
    idle_dir = home / ".config" / "rogue-idle"
    idle_dir.mkdir()
    (idle_dir / "x.dat").write_text("abc", encoding="utf-8")

    # 2. Active unrecognized dir (held open by a child process) suppressed on run #1, surfaced on run #2 via unaccounted-seen.json!
    active_dir = home / ".config" / "rogue-active"
    active_dir.mkdir()
    held_file = active_dir / "open.dat"
    held_file.write_text("open", encoding="utf-8")
    holder = subprocess.Popen(
        [sys.executable, "-c", f"import time; f=open({str(held_file)!r}, 'rb'); time.sleep(30)"],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    try:
        # Give child a moment to open the fd.
        import time
        for _ in range(30):
            if decisions.check_live_holders(str(active_dir)).active_in_use:
                break
            time.sleep(0.05)
        assert decisions.check_live_holders(str(active_dir)).active_in_use is True

        seen_file = state_dir / "unaccounted-seen.json"
        u1 = scan_unaccounted(cat, dec_dir, seen_path=seen_file, now=t0)
        paths1 = {u["canonical_path"] for u in u1}
        assert str(idle_dir.resolve()) in paths1
        assert str(active_dir.resolve()) not in paths1  # suppressed on run #1 while active!
        assert seen_file.is_file()

        u2 = scan_unaccounted(cat, dec_dir, seen_path=seen_file, now=t0 + timedelta(minutes=15))
        paths2 = {u["canonical_path"] for u in u2}
        assert str(active_dir.resolve()) in paths2  # surfaced on run #2!
    finally:
        holder.terminate()
        holder.wait(timeout=5)

    # 3. Full daily run + Library (with Group N!) + approved delete + run_verify (including delete receipts!).
    assert run_tier(cat, "daily", _ports(t0))[0] == 0
    lib_code, lib_entry = run_library(cat, _ports(t0 + timedelta(minutes=5)), weekly=True)
    assert lib_code == 0, lib_entry
    assert lib_entry["outcome"] == "ok"

    dec = decisions.create_decision(
        DecisionRequest("delete", [str(idle_dir)], "manager", "[ap:TEST]", "clean idle rogue"), cat, dec_dir
    )
    apply_decisions(cat, decision_id=dec.decision_id, decisions_dir=dec_dir)

    vcode, ventry = run_verify(cat, _ports(t0 + timedelta(minutes=10)))
    assert vcode == 0 and ventry["outcome"] == "ok", ventry
    assert ventry["checks"]["delete_receipts"]["status"] == "ok"
    assert ventry["checks"]["delete_receipts"]["receipts"] == 1
    assert ventry["checks"]["N"]["quick_check"] == "ok"
    assert ventry["checks"]["K"]["fsck"] == "ok"
    assert ventry["checks"]["Library daily N"]["quick_check"] == "ok"

    # Negative fault: if a delete receipt claims a still-existing original inode was deleted, run_verify MUST FAIL!
    fake_target = home / ".config" / "still-here"
    fake_target.write_text("still alive", encoding="utf-8")
    w = decisions.capture_witness(str(fake_target))
    bad_receipt = {
        "schema_version": 1,
        "receipt_id": "dr-20261209T101200Z-deadbeef",
        "decision_id": "bd-20261209T101100Z-deadbeef",
        "decision_sha256": "0" * 64,
        "authorized_by": {"role": "dan", "actor": "Dan", "authority_ref": "[ap:TEST]", "session": None},
        "executor": "backup.vault",
        "started_at": "2026-12-09T10:12:00Z",
        "finished_at": "2026-12-09T10:12:01Z",
        "targets": [
            {
                "canonical_path": str(fake_target),
                "witness": w.to_dict(),
                "removed_files": 1,
                "removed_dirs": 0,
                "removed_bytes": 11,
                "post_state": "deleted",
                "count_source": "exact_walk",
                "error": None,
                "shrink_credit_ids": [],
            }
        ],
    }
    (local_root / "receipts" / "deletes" / "dr-20261209T101200Z-deadbeef.json").write_text(
        json.dumps(bad_receipt), encoding="utf-8"
    )
    vcode_bad, ventry_bad = run_verify(cat, _ports(t0 + timedelta(minutes=15)))
    assert vcode_bad == 1
    assert ventry_bad["checks"]["delete_receipts"]["status"] == "failed"
