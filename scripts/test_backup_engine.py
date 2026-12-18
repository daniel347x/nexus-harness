"""Real-ext4, real-SQLite & real-Git end-to-end tests for scripts/backup/engine.py (MasterSpec [ap:K22O85])."""
from __future__ import annotations

import ast
import contextlib
import dataclasses
import hashlib
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import tarfile
import threading
import time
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
from backup.vault import EXIT_ALARM, SnapshotError, init_vaults, list_snapshots, restore_side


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


def _ports(dt: datetime, *, due_ring_port=None) -> BackupPorts:
    return BackupPorts(
        _FakeSystemd(),
        vault.DefaultLibrarySettingsPort(),
        vault.DefaultSudoReadPort(),
        _FixedClock(dt),
        due_ring_port=(due_ring_port if due_ring_port is not None else (lambda *a, **kw: [])),
    )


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
            "ladder": {"keep": {"max_copies": 1000, "15m": 2, "hourly": 2, "6h": 2, "daily": 2, "weekly": 2, "monthly": 2}, "max_removals_per_run": 4},
            "engine": {"keep": {"max_copies": 1000, "15m": 2, "hourly": 2, "daily": 2, "weekly": 2}, "max_removals_per_run": 4},
            "state": {"keep": {"max_copies": 1000, "daily": 2, "weekly": 2}, "max_removals_per_run": 4},
            "git": {"keep": {"max_copies": 1000, "newest": 1, "daily": 2, "weekly": 2}, "max_removals_per_run": 4},
            "library-daily": {"keep": {"daily": 2, "monthly": 0, "max_copies": 5}, "max_removals_per_run": 4},
            "library-weekly": {"keep": {"weekly": 2, "max_copies": 5}, "max_removals_per_run": 4},
        },
        "ladder": {"15m": 2, "hourly": 2, "6h": 2, "daily": 2, "weekly": 2, "monthly": 2},
        "max_removals_per_run": 4,
        "shrink": {"limit": 0.3, "min_files": 5, "tree_min_bytes": 1024, "db_min_bytes": 1024},
        "backup_due_s": {
            "15m": 2700,
            "1h": 9000,
            "6h": 25200,
            "daily": 93600,
            "library-daily": 93600,
            "library-weekly-transcripts": 691200,
            "verify": 691200,
        },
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


@pytest.mark.parametrize("weekly,monthly", [(8, 12), (0, 12), (8, 0), (0, 0)])
def test_shared_ladder_zero_long_tiers_disable_only_the_named_tier(tmp_path, weekly, monthly):
    cat, _cfg, _home, _local_root, _state, _dec_dir = _make_engine_fixture(tmp_path)
    rules = {"max_copies": 1000, "15m": 8, "hourly": 12, "6h": 8, "daily": 14, "weekly": weekly, "monthly": monthly}
    cat = dataclasses.replace(cat, retention_domains={
        **cat.retention_domains,
        "ladder": catalog.RetentionDomain("ladder", rules, 4),
    })
    start = datetime(2026, 9, 1, 10, 15, tzinfo=timezone.utc)
    snaps = [{
        "name": (start + timedelta(days=i)).strftime("%Y%m%dT%H%MZ-daily"),
        "at": start + timedelta(days=i),
        "tier": "daily",
        "label": None,
        "receipt": {"groups": {"A": {"status": "ok"}}, "depends_on": []},
    } for i in range(100)]

    plan = plan_thinning(snaps, cat, tz=timezone.utc)
    reasons = [why for whys in plan["keep"].values() for why in whys]
    assert any(why.startswith("weekly:") for why in reasons) == bool(weekly)
    assert any(why.startswith("monthly:") for why in reasons) == bool(monthly)
    assert all(s["name"] in plan["keep"] for s in snaps[-14:])
    assert len(plan["remove"]) == 4
    if not weekly and not monthly:
        assert set(plan["keep"]) == {s["name"] for s in snaps[-14:]}
        assert len(plan["deferred"]) == 82


def test_prune_daily_only_ladder_preserves_newest_pins_and_delta_bases(tmp_path):
    cat, _cfg, _home, local_root, _state, _dec_dir = _make_engine_fixture(tmp_path)
    rules = {"max_copies": 1000, "15m": 8, "hourly": 12, "6h": 8, "daily": 14, "weekly": 0, "monthly": 0}
    cat = dataclasses.replace(cat, retention_domains={
        **cat.retention_domains,
        "ladder": catalog.RetentionDomain("ladder", rules, 4),
    })
    start = datetime(2026, 11, 1, 10, 15, tzinfo=timezone.utc)
    names = []
    for i in range(21):
        name = (start + timedelta(days=i)).strftime("%Y%m%dT%H%MZ-daily")
        names.append(name)
        folder = local_root / "snapshots" / name
        folder.mkdir()
        (folder / "A.tar.gz").write_bytes(b"stored copy")
        (folder / "receipt.json").write_text(json.dumps({
            "groups": {"A": {"status": "ok"}},
            "depends_on": [names[1]] if i == 20 else [],
        }))
    (local_root / "receipts" / "health.json").write_text(json.dumps({
        "notices": [{"code": "parse_check_fallback", "group": "A", "pinned_snapshot": names[0]}],
    }))
    ports = _ports(start + timedelta(days=21))
    code, preview = prune_now(cat, ports)
    assert code == 0
    assert [s["name"] for s in list_snapshots(local_root)] == names
    assert set(preview["keep"]) == {names[0], names[1], *names[-14:]}
    assert [r["name"] for r in preview["remove"]] == names[2:6]
    assert preview["deferred"] == [names[6]]

    code, applied = prune_now(cat, ports, apply=True)
    assert code == 0
    assert applied["problems"] == []
    assert applied["removed"] == names[2:6]
    remaining = {s["name"] for s in list_snapshots(local_root)}
    assert remaining == set(names) - set(applied["removed"])
    assert (local_root / "snapshots" / names[-1] / "A.tar.gz").read_bytes() == b"stored copy"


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


def test_census_catalog_scan_leaves_only_extra_engine_file_visible(tmp_path):
    """Scan a private copy of the real catalog without opening either engine file."""
    raw = json.loads((SCRIPTS_DIR.parent / "config" / "backup.json").read_text(encoding="utf-8"))
    home = tmp_path / "home"
    raw.update(
        home=str(home),
        local_root=str(tmp_path / "vault"),
        library_root=str(tmp_path / "library"),
        state_dir=str(tmp_path / "state"),
        decisions_dir=str(tmp_path / "decisions"),
    )
    raw["library_repository"]["source"] = str(tmp_path / "nexus-data")
    for group in ("G", "H"):
        raw["groups"][group]["root"] = str(tmp_path / "workflowy")
    raw["groups"]["K"]["roots"] = [str(tmp_path / "repos")]
    cfg_path = tmp_path / "backup.json"
    cfg_path.write_text(json.dumps(raw), encoding="utf-8")
    cat = catalog.load_catalog(cfg_path, raw["decisions_dir"])

    (home / ".config/lazygit").mkdir(parents=True)
    (home / ".config/lazygit/config.yml").write_text("gui: {}\n", encoding="utf-8")
    (home / ".config/zed").mkdir()
    state = home / ".local/state/opencode-companion"
    (state / "antigravity-known-good").mkdir(parents=True)
    (state / "antigravity-known-good/saved-binary").write_bytes(b"known-good bytes")
    (state / "pane.registration.json").write_text("{}", encoding="utf-8")
    (state / "engine").mkdir()
    real_engine = state / "engine/engine.sqlite3"
    real_engine.write_bytes(b"private fixture, never opened as SQLite")
    extra_engine = state / "engine.sqlite3"
    extra_engine.write_bytes(b"")
    before = {path: (path.stat(), path.read_bytes()) for path in (real_engine, extra_engine)}

    rows = scan_unaccounted(cat, prev_seen={}, persist_seen=False)
    assert [row["canonical_path"] for row in rows] == [str(extra_engine)]
    assert rows[0]["source_kind"] == "watched_root_unaccounted"
    assert rows[0]["entry_type"] == "file"
    assert rows[0]["size_bytes"] == 0
    assert rows[0]["pending_decision_id"] is None
    assert not cat.state_dir.exists()
    for path, (stat, content) in before.items():
        after = path.stat()
        assert (after.st_dev, after.st_ino, after.st_size, after.st_mtime_ns, after.st_ctime_ns) == (
            stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns
        )
        assert path.read_bytes() == content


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


# ---------------------------------------------------------------- W1: 6h real lock wait ([ap:QUGRSG])


def test_six_hour_tier_uses_blocking_kernel_flock_and_waits_out_overlap(tmp_path, monkeypatch):
    """WO-4: 6h uses blocking kernel flock (wait=True, zero sleep polling) and succeeds once an overlapping holder releases."""
    cat, _cfg, _home, _local, _state, _dec = _make_engine_fixture(tmp_path)
    cat = dataclasses.replace(
        cat,
        groups={**cat.groups, "A": dataclasses.replace(cat.groups["A"], tiers=("15m", "daily", "6h"))},
    )
    t0 = datetime(2026, 12, 9, 10, 0, tzinfo=timezone.utc)
    waits: list[tuple[str, bool]] = []
    real_run_lock = vault.run_lock

    @contextlib.contextmanager
    def spy_lock(cat_, wait, tier):
        waits.append((tier, bool(wait)))
        with real_run_lock(cat_, wait, tier) as lock:
            yield lock

    monkeypatch.setattr(engine, "run_lock", spy_lock)

    held = threading.Event()
    release = threading.Event()

    def holder() -> None:
        with real_run_lock(cat, False, "15m"):
            held.set()
            release.wait(10)

    thread = threading.Thread(target=holder, daemon=True)
    thread.start()
    assert held.wait(10)
    threading.Timer(0.2, release.set).start()
    code, entry = run_tier(cat, "6h", _ports(t0))
    release.set()  # in case the run finished before the timer fired
    thread.join(10)

    assert code == 0, entry
    assert waits == [("6h", True)]
    assert entry["outcome"] in ("ok", "degraded"), entry
    assert entry["outcome"] != "skipped"
    assert "-6h" in entry["snapshot"]


# ---------------------------------------------------------------- W2 / U8-P9: Library catch-up lock ordering (no current-run.json)


def test_library_catch_up_releases_tier_lock_and_runs_as_library(tmp_path, monkeypatch):
    """W2 + U8-P9: 1h --library-catch-up releases its tier lock before building under run.lock tier=library, writing zero current-run.json."""
    cat, _cfg, _home, local_root, state_dir, _dec = _make_engine_fixture(tmp_path, with_library=True)
    cat = dataclasses.replace(
        cat,
        groups={**cat.groups, "A": dataclasses.replace(cat.groups["A"], tiers=("15m", "daily", "1h"))},
    )
    t0 = datetime(2026, 12, 9, 12, 0, tzinfo=timezone.utc)  # 07:00 local: past 05:15, outside SyncBack's 08:45-09:15 window
    assert engine.library_due(cat, t0) is True

    acquisitions: list[tuple[str, bool]] = []
    locked_seen: dict[str, dict] = {}
    real_run_lock = vault.run_lock

    @contextlib.contextmanager
    def spy_lock(cat_, wait, tier):
        acquisitions.append((tier, bool(wait)))
        with real_run_lock(cat_, wait, tier) as lock:
            yield lock

    def fake_library_locked(cat_, root_, started_, entry_, weekly_, dry_run_, ports_, *, writer_unit="job:wsl-backup-library"):
        locked_seen["lock"] = json.loads((state_dir / "run.lock").read_text(encoding="utf-8"))
        locked_seen["writer_unit"] = writer_unit
        entry_.update(outcome="ok", finished_at=engine.iso(ports_.clock.utc_now()))
        return 0, entry_

    monkeypatch.setattr(engine, "run_lock", spy_lock)
    monkeypatch.setattr(engine, "_library_locked", fake_library_locked)

    code, entry = run_tier(cat, "1h", _ports(t0), library="catch-up")
    assert code == 0, entry

    # (a) run.lock's holder names the Library build, and writer_unit preserves the calling 1h unit.
    assert locked_seen["lock"]["tier"] == "library"
    assert locked_seen["lock"]["pid"] == os.getpid()
    assert locked_seen["writer_unit"] == "job:wsl-backup-1h"
    # (b) No current-run.json side file is ever written.
    assert not (local_root / "receipts" / "current-run.json").exists()
    # (c) The 1h blocking lock was released before Library catch-up took non-blocking flock.
    assert acquisitions == [("1h", True), ("library", False)]
    assert entry["library"]["outcome"] == "ok"


def test_library_catch_up_fast_path_when_not_due_writes_nothing(tmp_path, monkeypatch):
    """W2 + U8-P9: catch_up=True with library_due False takes no run.lock and writes no receipt."""
    cat, _cfg, _home, local_root, _state, _dec = _make_engine_fixture(tmp_path, with_library=True)
    t0 = datetime(2026, 12, 9, 12, 0, tzinfo=timezone.utc)
    receipts = local_root / "receipts"
    receipts.mkdir(parents=True, exist_ok=True)

    calls: list[str] = []

    @contextlib.contextmanager
    def spy_lock(cat_, wait_seconds, tier):
        calls.append(tier)
        yield {"busy": False}

    monkeypatch.setattr(engine, "run_lock", spy_lock)
    monkeypatch.setattr(engine, "library_due", lambda cat_, now: False)

    assert run_library(cat, _ports(t0), catch_up=True) == (0, None)
    assert calls == []
    assert not (receipts / "current-run.json").exists()
    assert not (receipts / "library-last-run.json").exists()


def test_library_catch_up_clean_skip_when_library_already_holds_lock(tmp_path, monkeypatch):
    """W2 + U8-P9: catch-up waits 0 s and clean-skips (exit 0) when run.lock is already held."""
    cat, _cfg, _home, local_root, _state, _dec = _make_engine_fixture(tmp_path, with_library=True)
    t0 = datetime(2026, 12, 9, 12, 0, tzinfo=timezone.utc)
    assert engine.library_due(cat, t0) is True
    receipts = local_root / "receipts"
    receipts.mkdir(parents=True, exist_ok=True)
    built: list[str] = []

    def fake_library_locked(*_args, **_kwargs):
        built.append("called")
        return 0, {}

    calls: list[tuple[str, bool]] = []

    @contextlib.contextmanager
    def busy_lock(cat_, wait, tier):
        calls.append((tier, bool(wait)))
        yield {"busy": True, "holder": {"pid": 4242, "tier": "library", "started_at": engine.iso(t0)}}

    monkeypatch.setattr(engine, "run_lock", busy_lock)
    monkeypatch.setattr(engine, "_library_locked", fake_library_locked)

    code, entry = run_library(cat, _ports(t0), catch_up=True)
    assert (code, entry["outcome"], entry["expected"]) == (0, "skipped", True)
    assert calls == [("library", False)]
    assert built == []
    assert not (receipts / "current-run.json").exists()


def test_run_tier_always_library_delegates_only_after_tier_lock_released(tmp_path, monkeypatch):
    """W2 + U8-P9: library="always" delegates to run_library after the tier's lock is released, writing no current-run.json."""
    cat, _cfg, _home, local_root, _state, _dec = _make_engine_fixture(tmp_path)
    t0 = datetime(2026, 12, 9, 10, 0, tzinfo=timezone.utc)
    seen: dict[str, object] = {}

    def fake_run_library(cat_, ports_, *, weekly=None, dry_run=False, catch_up=False, writer_unit=None):
        with vault.run_lock(cat_, False, "probe") as probe:
            seen["tier_lock_free"] = not probe["busy"]
        seen["catch_up"] = catch_up
        seen["writer_unit"] = writer_unit
        return 0, {"set": "probe-library", "outcome": "ok"}

    monkeypatch.setattr(engine, "run_library", fake_run_library)
    code, entry = run_tier(cat, "15m", _ports(t0), library="always")
    assert code == 0, entry
    assert seen["tier_lock_free"] is True
    assert seen["catch_up"] is False
    assert seen["writer_unit"] == "job:wsl-backup-15m"
    assert not (local_root / "receipts" / "current-run.json").exists()
    assert entry["library"] == {"set": "probe-library", "outcome": "ok", "reason": None, "error": None}


# ---------------------------------------------------------------- Unit 8 O7: clock-free _busy_skip, library_due, AST no-suppress/no-sqlite_master, X-12 gate


def test_busy_skip_records_holder_never_failed_by_age(tmp_path):
    """U8-P9: _busy_skip always records outcome=skipped, expected=True, exit 0 regardless of holder age."""
    cat, _cfg, _home, local_root, _state, _dec = _make_engine_fixture(tmp_path)
    t_old = datetime(2026, 12, 8, 10, 0, tzinfo=timezone.utc)
    t_now = t_old + timedelta(hours=24)  # 24h old holder — never turned into 'failed' by age!
    holder = {"pid": 9876, "tier": "15m", "started_at": engine.iso(t_old)}
    entry = {"snapshot": "20261209T1000Z-15m", "tier": "15m", "started_at": engine.iso(t_now)}
    code, out = engine._busy_skip(cat, {"busy": True, "holder": holder}, entry, local_root, "probe 15m", t_now)
    assert code == 0
    assert out["outcome"] == "skipped"
    assert out["expected"] is True
    assert out["error"] is None
    assert out["holder"] == holder
    assert "pid 9876" in out["reason"] and "15m" in out["reason"]
    assert not (local_root / "receipts" / "current-run.json").exists()


def test_library_due_syncback_predicate_and_calendar_date(tmp_path):
    """U8-P9: library_due uses explicit SyncBack predicate, local calendar date, and raises on corrupt library-last-run.json."""
    cat, _cfg, _home, local_root, _state, _dec = _make_engine_fixture(tmp_path, with_library=True)
    local_tz = datetime.now().astimezone().tzinfo
    assert local_tz is not None

    # Before 05:15 local -> not due.
    assert engine.library_due(cat, datetime(2026, 12, 9, 5, 14, tzinfo=local_tz)) is False
    # Inside SyncBack window (08:45-09:15 local) -> not due (explicit SyncBackWindowError predicate).
    assert engine.library_due(cat, datetime(2026, 12, 9, 8, 50, tzinfo=local_tz)) is False
    # Outside SyncBack window, after 05:15 -> due.
    t_ok = datetime(2026, 12, 9, 9, 20, tzinfo=local_tz)
    assert engine.library_due(cat, t_ok) is True

    # Missing library root marker -> False and recorded in named problems list.
    bad_cat = dataclasses.replace(cat, library_root=tmp_path / "uninitialized-lib")
    probs: list[str] = []
    assert engine.library_due(bad_cat, t_ok, problems=probs) is False
    assert len(probs) == 1 and "library_due:" in probs[0]

    # Failed run on YESTERDAY's local calendar date -> still due today!
    last_path = local_root / "receipts" / "library-last-run.json"
    last_path.parent.mkdir(parents=True, exist_ok=True)
    yesterday_failed = datetime(2026, 12, 8, 23, 55, tzinfo=local_tz).astimezone(timezone.utc)
    last_path.write_text(json.dumps({"outcome": "failed", "started_at": engine.iso(yesterday_failed)}), encoding="utf-8")
    assert engine.library_due(cat, t_ok) is True

    # Failed run on TODAY's local calendar date -> not due today!
    today_failed = datetime(2026, 12, 9, 5, 35, tzinfo=local_tz).astimezone(timezone.utc)
    last_path.write_text(json.dumps({"outcome": "failed", "started_at": engine.iso(today_failed)}), encoding="utf-8")
    assert engine.library_due(cat, t_ok) is False

    # Corrupt library-last-run.json MUST raise loudly (never swallowed to {}).
    last_path.write_text("{corrupt json", encoding="utf-8")
    with pytest.raises(ValueError):
        engine.library_due(cat, t_ok)


def test_no_suppress_and_no_sqlite_master_in_catalog_and_engine(tmp_path):
    """U8-P9: zero contextlib.suppress and zero sqlite_master in catalog.py / engine.py; _probable_owner is 'unknown'; PRAGMA table_list scans rowid and WITHOUT ROWID tables."""
    for rel in ("backup/catalog.py", "backup/engine.py"):
        src_path = SCRIPTS_DIR / rel
        text = src_path.read_text(encoding="utf-8")
        assert "sqlite_master" not in text, f"forbidden sqlite_master in {rel}"
        tree = ast.parse(text, filename=str(src_path))
        for node in ast.walk(tree):
            if isinstance(node, ast.Attribute) and node.attr == "suppress":
                raise AssertionError(f"forbidden .suppress in {rel}:{node.lineno}")
            if isinstance(node, ast.Name) and node.id == "suppress":
                raise AssertionError(f"forbidden suppress in {rel}:{node.lineno}")

    assert engine._probable_owner("google-chrome-for-testing") == "unknown"
    assert engine._probable_owner("anything") == "unknown"

    # Prove sqlite_secret_counts works cleanly via PRAGMA table_list on both rowid and WITHOUT ROWID tables.
    db_path = tmp_path / "scan.sqlite3"
    con = sqlite3.connect(str(db_path))
    try:
        con.execute("CREATE TABLE normal_t (id INTEGER PRIMARY KEY, body TEXT)")
        con.execute("INSERT INTO normal_t VALUES (1, 'contains_secret_token_abcdef123456')")
        con.execute("CREATE TABLE kv_t (k TEXT PRIMARY KEY, v TEXT) WITHOUT ROWID")
        con.execute("INSERT INTO kv_t VALUES ('k1', 'contains_secret_token_abcdef123456')")
        con.commit()
    finally:
        con.close()
    counts = engine.sqlite_secret_counts(db_path, [(b"secret_token_abcdef123456", "tok")], workers=1)
    assert counts["normal_t"] == {"tok": 1}
    assert counts["kv_t"] == {"tok": 1}


def test_install_or_show_units_enforces_x12_registry_gate_and_no_history_coupling(tmp_path, monkeypatch):
    """X-12 + U8-P9: install_or_show_units derives manager, unit_dir, sudo, and systemctl flags solely from [[units]]."""
    src_text = (SCRIPTS_DIR / "backup" / "engine.py").read_text(encoding="utf-8")
    assert "history_capture_units" not in src_text

    # Real config/field_ownership.toml admits all 6 discovered wsl-backup-*.timer units.
    all_units, timers = engine.discover_units()
    assert len(timers) == 6
    matched = engine._verify_timers_in_unit_registry(timers)
    assert set(matched) == set(timers)
    assert all(row["manager"] == "system" and row["halt_class"] == "pause" for row in matched.values())

    sudo_calls: list[tuple[str, ...]] = []
    sub_calls: list[tuple[str, ...]] = []

    def fake_sudo(*cmd, input_text=None):
        sudo_calls.append(cmd)
        if cmd[0] == "tee":
            Path(cmd[1]).write_text(input_text or "", encoding="utf-8")
        return ""

    def fake_run(argv, **kwargs):
        assert "timeout" not in kwargs
        sub_calls.append(tuple(argv))
        return engine.subprocess.CompletedProcess(argv, 0, "ok\n", "")

    monkeypatch.setattr(engine, "_sudo_cmd", fake_sudo)
    monkeypatch.setattr(engine.subprocess, "run", fake_run)

    # Missing timer row refuses loudly before any sudo/install write or systemctl call.
    bad_reg = tmp_path / "missing-unit.toml"
    bad_reg.write_text(
        '[[units]]\nunit = "wsl-backup-15m.service"\nowner_unit = "unit8"\nmanager = "system"\nclass = "timer_job"\ntimer = "wsl-backup-15m.timer"\nhalt_class = "pause"\n',
        encoding="utf-8",
    )
    with pytest.raises(engine.GuardError, match="absent"):
        engine.install_or_show_units({"user": "tester", "home": str(tmp_path)}, install=True, ownership_config=bad_reg)
    assert sudo_calls == [] and sub_calls == []

    # Real manager="system" registry uses sudo -n + system systemctl (zero --user).
    sys_dir = tmp_path / "sys-units"
    sys_dir.mkdir()
    assert engine.install_or_show_units(
        {"user": "tester", "home": str(tmp_path)},
        install=True,
        unit_dir=sys_dir,
    ) == 0
    assert all((sys_dir / u).is_file() for u in all_units)
    assert ("systemctl", "daemon-reload") in sudo_calls
    assert ("systemctl", "enable", "--now", *timers) in sudo_calls
    assert ("systemctl", "list-timers", "--all", *timers) in sub_calls
    assert all("--user" not in cmd for cmd in sudo_calls + sub_calls)

    # Synthetic manager="user" registry installs to ~/.config/systemd/user with zero sudo and uses systemctl --user.
    fake_home = tmp_path / "fake-home"
    fake_home.mkdir()
    monkeypatch.setattr(engine.Path, "home", classmethod(lambda cls: fake_home))
    user_reg = tmp_path / "user-mgr.toml"
    user_reg.write_text(
        "\n".join(
            f'[[units]]\nunit = "{t.removesuffix(".timer")}.service"\nowner_unit = "unit8"\n'
            f'manager = "user"\nclass = "timer_job"\ntimer = "{t}"\nhalt_class = "pause"\n'
            for t in timers
        ),
        encoding="utf-8",
    )
    sudo_calls.clear()
    sub_calls.clear()
    assert engine.install_or_show_units(
        {"user": "tester", "home": str(fake_home)},
        install=True,
        ownership_config=user_reg,
    ) == 0
    user_dir = fake_home / ".config" / "systemd" / "user"
    assert all((user_dir / u).is_file() for u in all_units)
    assert sudo_calls == []
    assert ("systemctl", "--user", "daemon-reload") in sub_calls
    assert ("systemctl", "--user", "enable", "--now", *timers) in sub_calls
    assert ("systemctl", "--user", "list-timers", "--all", *timers) in sub_calls
    assert ("systemctl", "--user", "show", "wsl-backup-15m.service", "-p", "Result", "-p", "ExecMainStatus", "-p", "ExecMainExitTimestamp") in sub_calls

    # Mixed registry (wsl-backup-15m.timer user, others system) follows each timer's declared manager.
    mixed_reg = tmp_path / "mixed-mgr.toml"
    mixed_reg.write_text(
        "\n".join(
            f'[[units]]\nunit = "{t.removesuffix(".timer")}.service"\nowner_unit = "unit8"\n'
            f'manager = "{"user" if t == "wsl-backup-15m.timer" else "system"}"\n'
            f'class = "timer_job"\ntimer = "{t}"\nhalt_class = "pause"\n'
            for t in timers
        ),
        encoding="utf-8",
    )
    mixed_dir = tmp_path / "mixed-units"
    mixed_dir.mkdir()
    sudo_calls.clear()
    sub_calls.clear()
    assert engine.install_or_show_units(
        {"user": "tester", "home": str(fake_home)},
        install=True,
        unit_dir=mixed_dir,
        ownership_config=mixed_reg,
    ) == 0
    other_timers = tuple(t for t in timers if t != "wsl-backup-15m.timer")
    assert all("wsl-backup-15m" not in " ".join(c) for c in sudo_calls)
    assert ("systemctl", "enable", "--now", *other_timers) in sudo_calls
    assert ("systemctl", "--user", "enable", "--now", "wsl-backup-15m.timer") in sub_calls
    assert (mixed_dir / "wsl-backup-15m.timer").is_file()

    # Target timer_path under systemd/user/ disagrees with manager="system" and refuses before reload/enable.
    bad_dir = tmp_path / "systemd" / "user"
    bad_dir.mkdir(parents=True)
    sudo_calls.clear()
    sub_calls.clear()
    with pytest.raises(engine.GuardError, match="timer_path_manager_mismatch"):
        engine.install_or_show_units(
            {"user": "tester", "home": str(fake_home)},
            install=True,
            unit_dir=bad_dir,
        )
    assert not any(cmd[0] == "systemctl" for cmd in sudo_calls)
    assert sub_calls == []


# ---------------------------------------------------------------- WO1: missing_required is never a good copy ([ap:T5RPDX])

def _health_doc(local_root: Path) -> dict:
    return json.loads((local_root / "receipts" / "health.json").read_text(encoding="utf-8"))


def test_critical_tree_missing_required_is_failed_alarmed_partial_and_never_a_good_copy(tmp_path):
    """WO1 #1/#3/#5: a critical tree with a missing required source is non-clean, alarmed, still partially packed."""
    cat, _cfg, home, local_root, _state, dec_dir = _make_engine_fixture(tmp_path)
    t0 = datetime(2026, 12, 9, 10, 0, tzinfo=timezone.utc)
    sd = _FakeSystemd()

    code0, e0 = run_tier(cat, "15m", _ports(t0))
    assert code0 == 0 and e0["outcome"] == "ok"
    clean = e0["snapshots"][0]

    (home / ".claude" / "settings.json").unlink()
    code1, e1 = run_tier(cat, "15m", _ports(t0 + timedelta(minutes=15)))
    assert code1 == EXIT_ALARM, e1
    assert e1["outcome"] == "alarm"
    assert any(a["kind"] == "missing_required" and a["group"] == "A" and a["domain"] == "ladder" for a in e1["alarms"])
    alarmed = e1["snapshots"][0]

    receipt = json.loads((local_root / "snapshots" / alarmed / "receipt.json").read_text(encoding="utf-8"))
    a = receipt["groups"]["A"]
    assert a["status"] == "failed"  # never a clean/good copy, matching the missing-source SQLite behaviour
    assert a["missing_required"] == [".claude/settings.json"]
    assert a["error"] == "missing required source(s): .claude/settings.json"

    # The partial, alarmed snapshot is still published with everything readable...
    with tarfile.open(local_root / "snapshots" / alarmed / "A.tar.gz", "r:gz") as tar:
        names = set(tar.getnames())
    assert ".config/opencode/f00.txt" in names and ".claude/settings.local.json" in names
    # ...and the sibling Assets of the units captured normally.
    assert receipt["groups"]["B"]["status"] == "ok" and receipt["groups"]["B"]["packed"]
    engine_receipt = json.loads(
        (local_root / "snapshots" / f"{alarmed}-engine" / "receipt.json").read_text(encoding="utf-8")
    )
    assert engine_receipt["groups"]["N"]["status"] == "ok" and engine_receipt["groups"]["N"]["packed"]

    # Health: the incomplete group never becomes a group good copy or a tier's last-good.
    h = _health_doc(local_root)
    assert h["tiers"]["15m"]["last_good_snapshot"] != alarmed  # never refreshed from the incomplete capture
    assert h["groups"]["A"]["snapshot"] == clean
    assert "ladder" in health.load_alarms(local_root, cat)

    # Acknowledging the alarm cannot promote the incomplete snapshot.
    health.ack_alarms(cat, local_root, systemd_port=sd, now=t0 + timedelta(minutes=16))
    verdict = health.evaluate_health(cat, local_root, sd, t0 + timedelta(minutes=17), decisions_dir=dec_dir)
    assert verdict.tiers["15m"]["last_good_snapshot"] != alarmed
    assert verdict.groups["A"]["snapshot"] == clean

    # Restore and Library refuse it and use the earlier clean packed copy.
    with pytest.raises(SnapshotError, match="no good copy"):
        restore_side(cat, "A", alarmed, tmp_path / "side-incomplete")
    restored = restore_side(cat, "A", clean, tmp_path / "side-clean")
    assert restored["files"] > 0
    assert engine._library_sources(list_snapshots(local_root))["A"][0]["name"] == clean

    # Verification: naming it explicitly reports the missing-required failure, never a green checksum pass.
    vcode_bad, vbad = run_verify(cat, _ports(t0 + timedelta(minutes=20)), snapshot=alarmed)
    assert vcode_bad == 1, vbad
    assert vbad["checks"]["A"]["status"] == "failed"
    assert "not a clean copy" in vbad["checks"]["A"]["error"]
    # A whole-vault verify selects the earlier clean copy and stays green.
    vcode_ok, vok = run_verify(cat, _ports(t0 + timedelta(minutes=25)))
    assert vcode_ok == 0, vok
    assert vok["checks"]["A"]["status"] == "ok" and vok["checks"]["A"]["snapshot"] == clean


def test_later_clean_capture_advances_last_good_while_unrelated_domain_thins(tmp_path):
    """WO1 #4/#7: a later clean capture advances last-good; the alarm stays scoped to its own domain."""
    cat, _cfg, home, local_root, _state, dec_dir = _make_engine_fixture(tmp_path)
    t0 = datetime(2026, 12, 9, 10, 0, tzinfo=timezone.utc)
    sd = _FakeSystemd()
    for i in (0, 1, 2):
        assert run_tier(cat, "15m", _ports(t0 + timedelta(minutes=15 * i)))[0] == 0

    (home / ".claude" / "settings.json").unlink()
    code, e = run_tier(cat, "15m", _ports(t0 + timedelta(minutes=45)))
    assert code == EXIT_ALARM
    assert e["thinning"]["paused_domains"] == ["ladder"]  # only the alarmed domain is paused
    removed_engine = [n for n in e["thinning"]["removed"] if n.endswith("-engine")]
    assert removed_engine  # the sibling engine domain keeps thinning normally
    assert len(removed_engine) == len(e["thinning"]["removed"])  # no ladder snapshot destroyed

    (home / ".claude" / "settings.json").write_text('{"ok": true}\n', encoding="utf-8")
    code2, e2 = run_tier(cat, "15m", _ports(t0 + timedelta(minutes=60)))
    assert code2 == 0, e2
    assert e2["outcome"] == "ok" and e2["alarms"] == []
    newest = e2["snapshots"][0]
    verdict = health.evaluate_health(cat, local_root, sd, t0 + timedelta(minutes=61), decisions_dir=dec_dir)
    assert verdict.tiers["15m"]["last_good_snapshot"] in (newest, f"{newest}-engine")
    assert verdict.groups["A"]["snapshot"] == newest
    health.ack_alarms(cat, local_root, systemd_port=sd, now=t0 + timedelta(minutes=62))
    assert health.load_alarms(local_root, cat) == {}


def test_legacy_ok_receipt_with_missing_required_is_never_selected_anywhere(tmp_path):
    """WO1 #2/#6: an already-written `status: ok` + `missing_required` receipt is refused, even after ack."""
    cat, _cfg, home, local_root, _state, dec_dir = _make_engine_fixture(tmp_path, with_library=True)
    t0 = datetime(2026, 12, 9, 10, 0, tzinfo=timezone.utc)
    sd = _FakeSystemd()
    code0, e0 = run_tier(cat, "15m", _ports(t0))
    assert code0 == 0
    clean = e0["snapshots"][0]
    clean_engine = f"{clean}-engine"
    clean_path = local_root / "snapshots" / clean
    clean_receipt = json.loads((clean_path / "receipt.json").read_text(encoding="utf-8"))
    clean_a = clean_receipt["groups"]["A"]

    # A later snapshot with the contradictory legacy shape: status "ok" but a missing required source.
    legacy = "20261209T1030Z-15m"
    legacy_path = local_root / "snapshots" / legacy
    legacy_path.mkdir()
    shutil.copy2(clean_path / "A.tar.gz", legacy_path / "A.tar.gz")
    legacy_a = dict(clean_a, status="ok", missing_required=[".claude/settings.json"])
    legacy_a.pop("error", None)
    (legacy_path / "receipt.json").write_text(
        json.dumps(
            {
                "tool": "oc-backup",
                "version": 2,
                "snapshot": legacy,
                "tier": "15m",
                "started_at": "2026-12-09T10:30:00Z",
                "finished_at": "2026-12-09T10:30:20Z",
                "groups": {"A": legacy_a},
            }
        ),
        encoding="utf-8",
    )

    # An own-folder (engine) legacy receipt with the same contradictory shape.
    legacy_engine = "20261209T1030Z-15m-engine"
    legacy_engine_path = local_root / "snapshots" / legacy_engine
    legacy_engine_path.mkdir()
    shutil.copy2(local_root / "snapshots" / clean_engine / "N.sqlite3.gz", legacy_engine_path / "N.sqlite3.gz")
    clean_n = json.loads((local_root / "snapshots" / clean_engine / "receipt.json").read_text(encoding="utf-8"))["groups"]["N"]
    (legacy_engine_path / "receipt.json").write_text(
        json.dumps(
            {
                "tool": "oc-backup",
                "version": 2,
                "snapshot": legacy_engine,
                "tier": "15m",
                "started_at": "2026-12-09T10:30:00Z",
                "finished_at": "2026-12-09T10:30:20Z",
                "groups": {"N": dict(clean_n, status="ok", missing_required=[".local/share/opencode/opencode.db"])},
            }
        ),
        encoding="utf-8",
    )

    # Restore: the legacy receipt is refused as a good copy; the earlier clean copy restores.
    with pytest.raises(SnapshotError, match="no good copy"):
        restore_side(cat, "A", legacy, tmp_path / "side-legacy")
    assert restore_side(cat, "A", clean, tmp_path / "side-clean")["files"] > 0
    with pytest.raises(SnapshotError, match="no good copy"):
        restore_side(cat, "N", legacy_engine, tmp_path / "side-legacy-n")
    assert restore_side(cat, "N", clean_engine, tmp_path / "side-clean-n")["quick_check"] == "ok"

    # Library sources and unchanged reuse.
    assert engine._library_sources(list_snapshots(local_root))["A"][0]["name"] == clean
    asset_a = cat.groups["A"]
    witness = engine.tree_witness(cat, asset_a)
    assert engine._unchanged_copy(
        cat, asset_a, {"groups": {"A": dict(legacy_a, held_in=clean)}}, local_root / "snapshots"
    ) is None
    unchanged = engine._unchanged_copy(
        cat,
        asset_a,
        {"groups": {"A": {"status": "ok", "held_in": clean, "witness": witness}}},
        local_root / "snapshots",
    )
    assert unchanged is not None and unchanged["status"] == "ok" and unchanged["mode"] == "unchanged"

    # Verification plan: the newest clean copy for an ordinary verify, an explicit failure when named.
    snaps = list_snapshots(local_root)
    picks, absent = engine._verify_plan_local(cat, snaps, None)
    assert absent == []
    assert {g for g, _s, _r, why in picks if g == "A"} == {"A"}
    assert [s["name"] for g, s, _r, _why in picks if g == "A"] == [clean]
    named, _absent = engine._verify_plan_local(cat, snaps, legacy)
    why_a = [why for g, _s, _r, why in named if g == "A"][0]
    assert why_a and "not a clean copy" in why_a

    # Health + retention floors, before and AFTER an alarm acknowledgement.
    verdict = health.evaluate_health(cat, local_root, sd, t0 + timedelta(minutes=45), decisions_dir=dec_dir)
    assert verdict.tiers["15m"]["last_good_snapshot"] != legacy
    assert verdict.groups["A"]["snapshot"] == clean
    assert verdict.groups["N"]["snapshot"] == clean_engine
    latch_domain_alarms(
        local_root,
        cat,
        [{"domain": "ladder", "group": "A", "kind": "missing_required", "source": ".claude/settings.json"}],
        legacy,
        t0 + timedelta(minutes=31),
    )
    health.ack_alarms(cat, local_root, systemd_port=sd, now=t0 + timedelta(minutes=32))
    after_ack = health.evaluate_health(cat, local_root, sd, t0 + timedelta(minutes=46), decisions_dir=dec_dir)
    assert after_ack.tiers["15m"]["last_good_snapshot"] != legacy
    assert after_ack.groups["A"]["snapshot"] == clean

    plan = plan_thinning(list_snapshots(local_root), cat)
    assert clean in plan["normal_keep"]
    assert clean_engine in plan["keep"]
    assert not any("newest" in why or "floor" in why for why in plan["keep"].get(legacy_engine, []))
    assert legacy_engine in {r["name"] for r in plan["remove"]}

    # The Library keeps building from the earlier clean copies and never from the legacy receipts.
    lib_code, lib_entry = run_library(cat, _ports(t0 + timedelta(minutes=40)), weekly=True)
    assert lib_code == 0, lib_entry
    assert lib_entry["outcome"] == "ok"
    daily_items = next(items for items in lib_entry["items"].values() if "A" in items)
    assert daily_items["A"]["from"] == clean
    assert daily_items["N"]["from"] == clean_engine


def test_missing_sqlite_source_stays_failed_and_recovery_stays_gated(tmp_path):
    """WO1 #5: a missing SQLite source remains status failed; restore/health never call it good."""
    cat, _cfg, home, local_root, _state, _dec = _make_engine_fixture(tmp_path)
    t0 = datetime(2026, 12, 9, 10, 0, tzinfo=timezone.utc)
    (home / ".local" / "state" / "opencode-companion" / "engine" / "engine.sqlite3").unlink()

    code, entry = run_tier(cat, "15m", _ports(t0))
    assert code == EXIT_ALARM, entry
    snap = next(s for s in entry["snapshots"] if s.endswith("-engine"))
    receipt = json.loads((local_root / "snapshots" / snap / "receipt.json").read_text(encoding="utf-8"))
    n = receipt["groups"]["N"]
    assert n["status"] == "failed"
    assert n["missing_required"] == [".local/state/opencode-companion/engine/engine.sqlite3"]
    assert "is missing" in n["error"]
    assert "engine" in health.load_alarms(local_root, cat)  # the scoped alarm still names its own domain
    with pytest.raises(SnapshotError, match="no good copy"):
        restore_side(cat, "N", snap, tmp_path / "side-n")


# ---------------------------------------------------------------- [ap:3JZWO0] #2: sidecar-free measure + one-shot baseline reset

def _seed_conversation_dbs(home: Path, count: int = 8) -> Path:
    conv = home / ".config" / "opencode" / "conv"
    conv.mkdir(parents=True)
    for i in range(count):
        _create_sqlite(conv / f"c{i}.db", [(1, f"v{i}")])
        (conv / f"c{i}.db-wal").write_bytes(b"w" * 4096)
        (conv / f"c{i}.db-shm").write_bytes(b"s" * 32768)
    return conv


def test_tree_measure_by_source_excludes_sqlite_sidecars(tmp_path):
    """A tree source counts its .db files and never the -wal/-shm sidecars dropped from the pack."""
    cat, _cfg, home, local_root, _state, _dec = _make_engine_fixture(tmp_path)
    t0 = datetime(2026, 12, 9, 10, 0, tzinfo=timezone.utc)
    _seed_conversation_dbs(home, 8)

    code, entry = run_tier(cat, "15m", _ports(t0))
    assert code == 0, entry
    snap = entry["snapshots"][0]
    receipt = json.loads((local_root / "snapshots" / snap / "receipt.json").read_text(encoding="utf-8"))
    measured = receipt["groups"]["A"]["measure_by_source"]
    # 12 f00..f11 payload files + 8 real .db files; the 16 sidecars are not counted.
    expected_files = 12 + 8
    expected_bytes = sum(p.stat().st_size for p in (home / ".config" / "opencode").glob("f*.txt")) + sum(
        (home / ".config" / "opencode" / "conv" / f"c{i}.db").stat().st_size for i in range(8)
    )
    assert measured[".config/opencode"]["files"] == expected_files
    assert measured[".config/opencode"]["bytes"] == expected_bytes
    with tarfile.open(local_root / "snapshots" / snap / "A.tar.gz", "r:gz") as tar:
        packed = set(tar.getnames())
    assert not any(name.endswith(("-wal", "-shm")) for name in packed)


def test_sidecar_loss_never_alarms_but_real_db_loss_still_does(tmp_path):
    """Deleting every -wal/-shm between runs is silent; deleting real .db files still trips the ladder alarm."""
    cat, _cfg, home, local_root, _state, _dec = _make_engine_fixture(tmp_path)
    t0 = datetime(2026, 12, 9, 10, 0, tzinfo=timezone.utc)
    conv = _seed_conversation_dbs(home, 8)
    assert run_tier(cat, "15m", _ports(t0))[0] == 0

    for path in [*conv.glob("*.db-wal"), *conv.glob("*.db-shm")]:
        path.unlink()
    code_sidecars, entry_sidecars = run_tier(cat, "15m", _ports(t0 + timedelta(minutes=15)))
    assert code_sidecars == 0, entry_sidecars
    assert entry_sidecars["alarms"] == []

    for i in range(8):
        (conv / f"c{i}.db").unlink()
    code_dbs, entry_dbs = run_tier(cat, "15m", _ports(t0 + timedelta(minutes=30)))
    assert code_dbs == EXIT_ALARM, entry_dbs
    assert any(a["domain"] == "ladder" and a.get("source") == ".config/opencode" for a in entry_dbs["alarms"])


def test_fingerprint_change_from_pre_fix_sidecar_baseline_emits_one_baseline_reset(tmp_path):
    """A pre-fix receipt (old fingerprint, sidecar-inflated measure_by_source) gets ONE reset, ZERO alarms."""
    cat, _cfg, home, local_root, _state, _dec = _make_engine_fixture(tmp_path)
    t0 = datetime(2026, 12, 9, 10, 0, tzinfo=timezone.utc)
    _seed_conversation_dbs(home, 8)
    asset = cat.groups["A"]
    legacy_fp = hashlib.sha256(
        json.dumps(
            {
                "kind": asset.kind,
                "root": str(asset.resolved_root),
                "sources": sorted(asset.effective_sources),
                "exclude": sorted(asset.effective_excludes),
                "required": sorted(asset.required),
                "delta": bool(asset.delta),
            },
            sort_keys=True,
            separators=(",", ":"),
        ).encode("utf-8")
    ).hexdigest()
    assert legacy_fp != catalog.catalog_fingerprint(asset)  # the measure-rule bump really changes the digest

    pre_fix = local_root / "snapshots" / "20261209T0945Z-15m"
    pre_fix.mkdir()
    (pre_fix / "receipt.json").write_text(
        json.dumps(
            {
                "tool": "oc-backup",
                "version": 2,
                "snapshot": "20261209T0945Z-15m",
                "tier": "15m",
                "started_at": "2026-12-09T09:45:00Z",
                "finished_at": "2026-12-09T09:45:20Z",
                "groups": {
                    "A": {
                        "status": "ok",
                        "catalog_fingerprint": legacy_fp,
                        "measure": {"files": 20, "bytes": 600_000},
                        "measure_by_source": {".config/opencode": {"files": 1466, "bytes": 900_000_000}},
                    }
                },
            }
        ),
        encoding="utf-8",
    )

    code0, e0 = run_tier(cat, "15m", _ports(t0))
    assert code0 == 0, e0
    assert e0["alarms"] == []
    resets = [n for n in e0["notices"] if n["code"] == "baseline_reset" and n["group"] == "A"]
    assert len(resets) == 1

    code1, e1 = run_tier(cat, "15m", _ports(t0 + timedelta(minutes=15)))
    assert code1 == 0, e1
    assert e1["alarms"] == []
    assert [n for n in e1["notices"] if n["code"] == "baseline_reset" and n["group"] == "A"] == []


# ---------------------------------------------------------------- WO1: end-to-end multi-pass shrink-credit exactness

def _bulk_stubborn_tree(home: Path) -> tuple[Path, Path]:
    """A 20-file Group A subfolder plus one real-EACCES child, so Pass 1 removes siblings and leaves progress."""
    bulk = home / ".config" / "opencode" / "bulk"
    (bulk / "locked").mkdir(parents=True)
    for i in range(20):
        (bulk / f"f{i:02d}.dat").write_bytes(b"d" * 1000)
    (bulk / "locked" / "stuck.dat").write_text("stuck-bytes", encoding="utf-8")
    os.chmod(bulk / "locked", 0o555)
    return bulk, bulk / "locked"


def _open_permissions(path: Path) -> None:
    try:
        os.chmod(path, 0o755)
    except FileNotFoundError:
        pass


def _assert_clean_run(code: int, entry: dict, label: str) -> None:
    assert code == 0, (label, entry)
    assert entry["outcome"] == "ok", (label, entry)
    assert entry["alarms"] == [], (label, entry["alarms"])


def _hw_for(dec_dir: Path, decision_id: str, canonical: str) -> dict:
    data = json.loads((dec_dir / "shrink-credits.json").read_text(encoding="utf-8"))
    return data["high_water"][decisions._hw_key(decision_id, canonical, "A", ".config/opencode")]


def test_partial_pass_credit_with_intervening_backup_totals_witness_once(tmp_path):
    """Pass 1 partial -> real backup -> resume Pass 2 -> real backup: total credit = witness exactly once, zero alarms."""
    cat, _cfg, home, _local, _state, dec_dir = _make_engine_fixture(tmp_path)
    t0 = datetime(2026, 12, 9, 10, 0, tzinfo=timezone.utc)
    bulk, locked = _bulk_stubborn_tree(home)
    try:
        # The bulk tree is in the baseline measure, so only the credit can keep the later shrink alarm silent.
        _assert_clean_run(*run_tier(cat, "15m", _ports(t0)), "baseline")
        dec = decisions.create_decision(
            DecisionRequest("delete", [str(bulk)], "dan", "[ap:3JKKW6]", "bulk stale folder"), cat, dec_dir
        )
        canonical = dec.targets[0].canonical_path
        witness = dec.targets[0].witness
        assert witness is not None and witness.file_count == 21

        r1 = vault.execute_approved_delete(dec, cat, dec_dir)
        assert r1.targets[0].post_state == "error"
        assert (r1.targets[0].removed_files, r1.targets[0].removed_bytes) == (20, 20_000)

        # Backup BETWEEN Pass 1 and Pass 2 credits exactly the measured progress, not a false zero, no alarm.
        _assert_clean_run(*run_tier(cat, "15m", _ports(t0 + timedelta(minutes=15))), "between-passes")
        mid = _hw_for(dec_dir, dec.decision_id, canonical)
        assert (mid["cumulative_credited_files"], mid["cumulative_credited_bytes"]) == (20, 20_000)

        _open_permissions(locked)
        r2 = vault.execute_approved_delete(dec, cat, dec_dir)
        assert r2.targets[0].post_state == "deleted"
        assert (r2.targets[0].removed_files, r2.targets[0].removed_bytes) == (21, witness.size_bytes)

        # The next backup credits ONLY the 1-file remainder; the total equals the witness exactly once.
        _assert_clean_run(*run_tier(cat, "15m", _ports(t0 + timedelta(minutes=30))), "after-resume")
        final = _hw_for(dec_dir, dec.decision_id, canonical)
        assert (final["cumulative_credited_files"], final["cumulative_credited_bytes"]) == (
            witness.file_count,
            witness.size_bytes,
        )
        leftover = decisions.consume_shrink_credits("A", "1970-01-01T00:00:00Z", "probe", dec_dir, cat=cat)
        assert (leftover.removed_files, leftover.removed_bytes) == (0, 0)
    finally:
        _open_permissions(locked)


def test_partial_pass_credit_with_no_intervening_backup_still_totals_witness_once(tmp_path):
    """Pass 1 partial + Pass 2 resume recorded before any backup: preview and commit of both rows total the witness once."""
    cat, _cfg, home, _local, _state, dec_dir = _make_engine_fixture(tmp_path)
    t0 = datetime(2026, 12, 9, 10, 0, tzinfo=timezone.utc)
    bulk, locked = _bulk_stubborn_tree(home)
    try:
        _assert_clean_run(*run_tier(cat, "15m", _ports(t0)), "baseline")
        dec = decisions.create_decision(
            DecisionRequest("delete", [str(bulk)], "manager", "[ap:TEST]", "bulk stale folder"), cat, dec_dir
        )
        canonical = dec.targets[0].canonical_path
        witness = dec.targets[0].witness
        assert witness is not None

        assert vault.execute_approved_delete(dec, cat, dec_dir).targets[0].post_state == "error"
        _open_permissions(locked)
        r2 = vault.execute_approved_delete(dec, cat, dec_dir)
        assert r2.targets[0].post_state == "deleted"

        # Both passes' credits are unapplied when the first backup runs (shrink_alarms preview then commit).
        _assert_clean_run(*run_tier(cat, "15m", _ports(t0 + timedelta(minutes=15))), "first-after-resume")
        final = _hw_for(dec_dir, dec.decision_id, canonical)
        assert (final["cumulative_credited_files"], final["cumulative_credited_bytes"]) == (
            witness.file_count,
            witness.size_bytes,
        )
        _assert_clean_run(*run_tier(cat, "15m", _ports(t0 + timedelta(minutes=30))), "second-after-resume")
        assert decisions.consume_shrink_credits(
            "A", "1970-01-01T00:00:00Z", "probe", dec_dir, cat=cat
        ).removed_files == 0
    finally:
        _open_permissions(locked)


# ---------------------------------------------------------------- WO-5: no empty symlink fabrication or silent dir-hint swallows


def test_walk_tree_and_git_overlay_never_fabricate_empty_symlink_on_readlink_error(tmp_path, monkeypatch):
    """WO-5: os.readlink PermissionError records unreadable in walk_tree and raises in git overlay; never emits link == ''."""
    home = tmp_path / "home"
    tree_dir = home / ".config" / "opencode"
    tree_dir.mkdir(parents=True)
    good_link = tree_dir / "good-link"
    bad_link = tree_dir / "bad-link"
    gone_link = tree_dir / "gone-link"
    top_bad_link = home / ".config" / "top-bad-link"
    os.symlink("real-target", good_link)
    os.symlink("secret-target", bad_link)
    os.symlink("vanishing-target", gone_link)
    os.symlink("top-secret-target", top_bad_link)

    real_readlink = os.readlink

    def fake_readlink(p, *args, **kwargs):
        ps = str(p)
        if ps.endswith("bad-link"):
            raise PermissionError(13, "Permission denied", ps)
        if ps.endswith("gone-link"):
            raise FileNotFoundError(2, "No such file", ps)
        return real_readlink(p, *args, **kwargs)

    monkeypatch.setattr(os, "readlink", fake_readlink)

    listing = engine.walk_tree(home, (".config/opencode", ".config/top-bad-link"), ())
    assert [m["rel"] for m in listing["links"]] == [".config/opencode/good-link"]
    assert all(m["link"] != "" for m in listing["links"])
    unreadable_map = dict(listing["unreadable"])
    assert ".config/opencode/bad-link" in unreadable_map
    assert "PermissionError" in unreadable_map[".config/opencode/bad-link"]
    assert ".config/top-bad-link" in unreadable_map
    assert ".config/opencode/gone-link" not in unreadable_map

    # Direct _link_member propagates OSError instead of fabricating "".
    with pytest.raises(PermissionError):
        engine._link_member(".config/opencode/bad-link", bad_link, os.lstat(bad_link))

    # Git overlay capture raises SnapshotError on unreadable symlink instead of packing link == "".
    repo = tmp_path / "repo"
    repo.mkdir()
    subprocess.run(["git", "init", "-q"], cwd=str(repo), check=True)
    subprocess.run(["git", "config", "user.email", "t@example.com"], cwd=str(repo), check=True)
    subprocess.run(["git", "config", "user.name", "T"], cwd=str(repo), check=True)
    (repo / "base.txt").write_text("ok\n", encoding="utf-8")
    subprocess.run(["git", "add", "base.txt"], cwd=str(repo), check=True)
    subprocess.run(["git", "commit", "-q", "-m", "init"], cwd=str(repo), check=True)
    os.symlink("git-target", repo / "bad-link")

    cat, *_ = _make_engine_fixture(tmp_path / "git-fixture")
    ws = tmp_path / "ws"
    shutil.copytree(repo / ".git", ws / "git")
    with pytest.raises(vault.SnapshotError, match="cannot read symlink target"):
        engine._git_worktree_changes(cat, {}, repo, repo, ".", ws, [repo], [], {}, 0)


def test_inspect_dir_hints_discloses_unreadable_subdirs_and_witness_errors(tmp_path, monkeypatch):
    """WO-5: _inspect_dir_hints and scan_unaccounted disclose non-FileNotFoundError OSError/GuardError explicitly."""
    cat, _cfg, home, _local, _state, dec_dir = _make_engine_fixture(tmp_path)
    mystery = home / ".config" / "mystery-dir"
    good_sub = mystery / "good-sub"
    bad_sub = mystery / "locked-sub"
    witness_bad = mystery / "witness-bad"
    good_sub.mkdir(parents=True)
    bad_sub.mkdir(parents=True)
    witness_bad.mkdir(parents=True)
    (good_sub / "ok.txt").write_text("hi", encoding="utf-8")
    (bad_sub / "db.sqlite-journal").write_text("j", encoding="utf-8")

    real_scandir = os.scandir
    real_capture_witness = engine.capture_witness
    real_check_live_holders = engine.check_live_holders
    mystery_witness = real_capture_witness(str(mystery))
    mystery_holders = real_check_live_holders(str(mystery))

    def fake_scandir(path):
        if Path(path) == bad_sub:
            raise PermissionError(13, "Permission denied", str(path))
        return real_scandir(path)

    def fake_capture_witness(path):
        if Path(path) == mystery:
            return mystery_witness
        if Path(path) == witness_bad:
            raise decisions.GuardError("witness unreadable for test")
        return real_capture_witness(path)

    def fake_check_live_holders(path):
        if Path(path) == mystery:
            return mystery_holders
        return real_check_live_holders(path)

    monkeypatch.setattr(os, "scandir", fake_scandir)
    monkeypatch.setattr(engine, "capture_witness", fake_capture_witness)
    monkeypatch.setattr(engine, "check_live_holders", fake_check_live_holders)

    dir_count, _journals, sample_children, unreadable_errors = engine._inspect_dir_hints(str(mystery))
    assert dir_count >= 1
    assert any("locked-sub" in e and "not known" in e and "PermissionError" in e for e in unreadable_errors)
    assert any("witness-bad" in e and "not known" in e and "GuardError" in e for e in unreadable_errors)
    bad_child = next(c for c in sample_children if c["name"] == "witness-bad")
    assert bad_child["entry_type"] == "not known"
    assert "GuardError" in bad_child["error"]

    # Through scan_unaccounted, unreadable_errors are surfaced explicitly on the unaccounted entry hints.
    rows = scan_unaccounted(cat, dec_dir, prev_seen={}, persist_seen=False)
    mystery_row = next(r for r in rows if r["canonical_path"] == str(mystery))
    assert mystery_row["hints"]["unreadable_errors"] == unreadable_errors
    rendered = health.render_unaccounted(rows)
    assert "unreadable:" in rendered
    assert "locked-sub" in rendered


# ---------------------------------------------------------------- Backup alarm lifecycle & active Git preservation ([ap:F7GXN8] rev 2)


def _load_backup_status_for_engine():
    pane_dir = str(SCRIPTS_DIR.parent / "transcription-pane")
    if pane_dir not in sys.path:
        sys.path.insert(0, pane_dir)
    import backup_status

    return backup_status


def _make_git_k_fixture(tmp_path: Path, *, repo_names: tuple[str, ...] = ("repo_a",)):
    home = tmp_path / "home"
    local_root = tmp_path / "vault"
    state_dir = tmp_path / "state"
    dec_dir = tmp_path / "decisions"
    repos_root = tmp_path / "repos"
    (home / ".config" / "opencode").mkdir(parents=True)
    (home / ".config" / "opencode" / "cfg.json").write_text('{"ok": true}\n', encoding="utf-8")

    created_repos: dict[str, Path] = {}
    for rname in repo_names:
        repo = repos_root / rname
        repo.mkdir(parents=True)
        (repo / "README.md").write_text(f"hello-{rname}\n", encoding="utf-8")
        subprocess.run(["git", "-C", str(repo), "init", "-q", "-b", "main"], check=True)
        subprocess.run(["git", "-C", str(repo), "config", "user.email", "t@t"], check=True)
        subprocess.run(["git", "-C", str(repo), "config", "user.name", "T"], check=True)
        subprocess.run(["git", "-C", str(repo), "add", "."], check=True)
        subprocess.run(["git", "-C", str(repo), "commit", "-qm", "init"], check=True)
        created_repos[rname] = repo

    cfg = {
        "schema_version": 2,
        "user": "tester",
        "home": str(home),
        "local_root": str(local_root),
        "library_root": None,
        "state_dir": str(state_dir),
        "decisions_dir": str(dec_dir),
        "universal_excludes": ["*.lock", "*.pid", "*.tmp", "*.part"],
        "watched_roots": [".config"],
        "known_unbacked": {},
        "known_ephemeral": {},
        "retention_domains": {
            "ladder": {"keep": {"max_copies": 1000, "15m": 2, "hourly": 2, "6h": 2, "daily": 2, "weekly": 0, "monthly": 0}, "max_removals_per_run": 4},
            "git": {"keep": {"max_copies": 1000, "newest": 1, "daily": 1, "weekly": 0}, "max_removals_per_run": 4},
            "library-daily": {"keep": {"daily": 3, "max_copies": 5}, "max_removals_per_run": 4},
            "library-weekly": {"keep": {"weekly": 2, "max_copies": 5}, "max_removals_per_run": 4},
            "library-repository": {"keep": {"newest": 3, "max_copies": 5}, "max_removals_per_run": 4},
        },
        "ladder": {"15m": 2, "hourly": 2, "6h": 2, "daily": 2, "weekly": 0, "monthly": 0},
        "max_removals_per_run": 4,
        "shrink": {"limit": 0.3, "min_files": 5, "tree_min_bytes": 1024, "db_min_bytes": 1024},
        "backup_due_s": {"15m": 2700, "daily": 93600, "verify": 691200},
        "stage_reserve_bytes": 1024 * 1024,
        "gzip_workers": 2,
        "groups": {
            "A": {
                "title": "allowlist A",
                "kind": "tree",
                "criticality": "critical",
                "retention_domain": "ladder",
                "shrink_policy": "strict",
                "sources": [".config/opencode"],
                "required": [".config/opencode"],
                "exclude": [],
                "tiers": ["15m", "daily"],
            },
            "K": {
                "title": "local Git stores",
                "kind": "git",
                "criticality": "critical",
                "retention_domain": "git",
                "shrink_policy": "strict",
                "folder": "git",
                "tiers": ["daily"],
                "retention": {"newest": 1, "daily": 1, "weekly": 0},
                "roots": [str(repos_root)],
                "exclude": [".git"],
                "exclude_worktree_roots": [],
                "second_root": None,
            },
        },
    }
    cfg_path = tmp_path / "backup.json"
    cfg_path.write_text(json.dumps(cfg), encoding="utf-8")
    cat = catalog.load_catalog(cfg_path, dec_dir)
    assert cat.groups["K"].kind == "git"
    assert cat.groups["K"].required == ()
    init_vaults(cat, now=datetime(2026, 12, 10, 5, 0, tzinfo=timezone.utc))
    return cat, cfg_path, cfg, home, local_root, repos_root, created_repos, dec_dir


def test_run_tier_reconciles_retired_v_resumes_thinning_drops_notice_and_preserves_restore(tmp_path):
    """[ap:F7GXN8] Cause 2b (new behavior): locked run_tier reconciles V alarm, resumes ladder thinning, drops notice/pin/$HOME scan, and keeps old V restorable."""
    cat, cfg_path, home, local_root, _state, dec_dir = _make_engine_fixture(tmp_path)
    cfg = json.loads(cfg_path.read_text(encoding="utf-8"))
    v_rel = ".local/state/opencode-companion/manager-v2/v2.sqlite3"
    v_db = home / v_rel
    _create_sqlite(v_db, [(1, "keep-me")])
    cfg["retention_domains"]["ladder"]["keep"]["15m"] = 4
    cfg["ladder"]["15m"] = 4
    cfg["groups"]["V"] = {
        "title": "Manager App v2 DB",
        "kind": "sqlite",
        "source": v_rel,
        "criticality": "standard",
        "retention_domain": "ladder",
        "shrink_policy": "strict",
        "required": True,
        "tiers": ["15m", "daily"],
    }
    cfg_path.write_text(json.dumps(cfg), encoding="utf-8")
    cat_active = catalog.load_catalog(cfg_path, dec_dir)

    t0 = datetime(2026, 12, 17, 10, 0, tzinfo=timezone.utc)
    ladder_snaps: list[str] = []
    for i in range(4):
        rc, ent = run_tier(cat_active, "15m", _ports(t0 + timedelta(minutes=15 * i)))
        assert rc == 0, ent
        ladder_snaps.append(next(s for s in ent["snapshots"] if not s.endswith("-engine")))

    # ladder_snaps[0] is the C delta base & first-of-hour/day bucket; ladder_snaps[1] is the excess 15m snap.
    excess_snap = ladder_snaps[1]
    newest_clean_v = ladder_snaps[-1]

    # Retire V (tiers=[], required=False), drop live v2.sqlite3, and lower ladder 15m keep to 2 so excess_snap is removable.
    v_db.unlink()
    cfg["retention_domains"]["ladder"]["keep"]["15m"] = 2
    cfg["ladder"]["15m"] = 2
    cfg["groups"]["V"]["tiers"] = []
    cfg["groups"]["V"]["required"] = False
    cfg_path.write_text(json.dumps(cfg), encoding="utf-8")
    cat_retired = catalog.load_catalog(cfg_path, dec_dir)

    raw_alarm = {
        "domain": "ladder",
        "group": "V",
        "raised_at": "2026-12-17T15:46:19Z",
        "snapshot": "20261217T1545Z-15m",
        "kind": "missing_required",
        "detail": f"required source {v_rel} is missing",
        "files_before": None,
        "files_after": None,
        "bytes_before": None,
        "bytes_after": None,
        "credits_applied": [],
    }
    (local_root / "receipts" / "alarms.json").write_text(
        json.dumps({"schema": "backup-alarms/2", "schema_version": 2, "domains": {"ladder": raw_alarm}}),
        encoding="utf-8",
    )
    v_notice = health.ItemNotice(
        code="degraded_capture",
        group="V",
        path=str(home),
        detail="missing source",
        first_seen="2026-12-17T13:38:35Z",
        consecutive=5,
        pinned_snapshot=excess_snap,
    ).to_dict()
    h_path = local_root / "receipts" / "health.json"
    h_doc = json.loads(h_path.read_text(encoding="utf-8"))
    h_doc["notices"] = [v_notice]
    h_path.write_text(json.dumps(h_doc), encoding="utf-8")

    # Direct read-only consumers: scan_unaccounted skips retired V notice; prune_now(--dry-run) unpauses ladder and drops V pin.
    ua_direct = scan_unaccounted(cat_retired, dec_dir, degraded_items=[v_notice], persist_seen=False)
    assert not any(u["source_kind"] == "degraded_capture" and u["canonical_path"] == str(home) for u in ua_direct)
    _prc, dry_plan = prune_now(cat_retired, _ports(t0 + timedelta(hours=2)), apply=False)
    assert "ladder" not in dry_plan["paused_domains"]
    assert excess_snap in {r["name"] for r in dry_plan["remove"]}

    # Locked run_tier reconciles & archives V alarm, thins excess_snap, drops V notice/unaccounted, publishes ok health.json.
    rc2, ent2 = run_tier(cat_retired, "15m", _ports(t0 + timedelta(hours=2)))
    assert rc2 == 0, ent2
    assert ent2["outcome"] == "ok"
    sup_files = list((local_root / "receipts").glob("alarm-*-ladder-superseded*.json"))
    assert len(sup_files) == 1
    sup_data = json.loads(sup_files[0].read_text(encoding="utf-8"))
    assert sup_data["domain"] == "ladder" and sup_data["alarm"] == raw_alarm and sup_data["reason"]
    persisted_alarms = json.loads((local_root / "receipts" / "alarms.json").read_text(encoding="utf-8"))
    assert persisted_alarms["domains"] == {}
    assert "ladder" not in ent2["thinning"]["paused_domains"]
    assert excess_snap in ent2["thinning"]["removed"]
    h_after = json.loads(h_path.read_text(encoding="utf-8"))
    assert h_after["state"] == "ok"
    assert not any(n.get("group") == "V" for n in h_after["notices"])
    assert not any(u.get("source_kind") == "degraded_capture" and u.get("canonical_path") == str(home) for u in h_after["unaccounted"])

    # Old clean V snapshot remains restorable via vault.restore_group.
    restored = vault.restore_group(cat_retired, "V", newest_clean_v, tmp_path / "restore-v")
    assert restored["quick_check"] == "ok"
    con = sqlite3.connect(restored["path"])
    try:
        assert con.execute("SELECT id, v FROM t").fetchall() == [(1, "keep-me")]
    finally:
        con.close()


def test_retired_git_group_k_supersedes_alarm_and_preserves_restore(tmp_path):
    """[ap:F7GXN8] Cause 2c / 5c (new behavior): retired Git K (tiers=[]) supersedes its missing_required alarm and keeps old K snapshot restorable."""
    cat, cfg_path, cfg, _home, local_root, _repos_root, repos, dec_dir = _make_git_k_fixture(tmp_path, repo_names=("repo_a",))
    t0 = datetime(2026, 12, 10, 5, 15, tzinfo=timezone.utc)
    rc0, e0 = run_tier(cat, "daily", _ports(t0))
    assert rc0 == 0, e0
    clean_k_snap = next(s for s in e0["snapshots"] if s.endswith("-git"))

    shutil.rmtree(repos["repo_a"])
    rc1, e1 = run_tier(cat, "daily", _ports(t0 + timedelta(days=1)))
    assert rc1 == EXIT_ALARM, e1
    stored = json.loads((local_root / "receipts" / "alarms.json").read_text(encoding="utf-8"))
    assert stored["domains"]["git"]["group"] == "K"
    assert stored["domains"]["git"]["kind"] == "missing_required"
    assert health._alarm_superseded_by_catalog(stored["domains"]["git"], cat) is None
    assert "git" in health.reconcile_alarms(local_root, cat, t0 + timedelta(days=1, minutes=1))
    assert not list((local_root / "receipts").glob("alarm-*-git-superseded*.json"))

    # Retire K via empty tiers and reload through real catalog.load_catalog.
    cfg["groups"]["K"]["tiers"] = []
    cfg_path.write_text(json.dumps(cfg), encoding="utf-8")
    cat_retired = catalog.load_catalog(cfg_path, dec_dir)
    assert cat_retired.groups["K"].kind == "git" and cat_retired.groups["K"].tiers == ()

    assert health.load_alarms(local_root, cat_retired) == {}
    assert stored["domains"]["git"].get("source") == str(repos["repo_a"])
    assert health._strict_critical_alarm_exists(stored["domains"], cat_retired) is False
    v_ro = health.evaluate_health(cat_retired, local_root, _FakeSystemd(), t0 + timedelta(days=1, minutes=5), decisions_dir=dec_dir)
    assert v_ro.state == "ok", v_ro.problems
    assert v_ro.alarms == {} and v_ro.alarm is False

    # Locked reconciliation archives alarm-*-git-superseded.json and clears alarms.json.
    prune_now(cat_retired, _ports(t0 + timedelta(days=1, minutes=6)), apply=True)
    assert list((local_root / "receipts").glob("alarm-*-git-superseded*.json"))
    assert json.loads((local_root / "receipts" / "alarms.json").read_text(encoding="utf-8"))["domains"] == {}

    # Old clean K snapshot still restores repo_a cleanly.
    restored = vault.restore_group(cat_retired, "K", clean_k_snap, tmp_path / "restore-k")
    repo_key = str(repos["repo_a"])
    assert repo_key in restored["repositories"]
    git_dir = Path(restored["repositories"][repo_key]["to"]) / "git"
    assert subprocess.check_output(["git", "--git-dir", str(git_dir), "show", "HEAD:README.md"], text=True) == "hello-repo_a\n"


def test_pack_unit_sqlite_degraded_notice_uses_source_path_not_home(tmp_path, monkeypatch):
    """[ap:F7GXN8] Cause 2d (new behavior): standard SQLite degradation records home/source path, never $HOME."""
    cat, cfg_path, home, local_root, _state, dec_dir = _make_engine_fixture(tmp_path)
    cfg = json.loads(cfg_path.read_text(encoding="utf-8"))
    v_rel = ".local/state/opencode-companion/manager-v2/v2.sqlite3"
    cfg["groups"]["V"] = {
        "title": "standard SQLite",
        "kind": "sqlite",
        "source": v_rel,
        "criticality": "standard",
        "retention_domain": "ladder",
        "shrink_policy": "strict",
        "required": False,
        "tiers": ["15m"],
    }
    cfg_path.write_text(json.dumps(cfg), encoding="utf-8")
    cat_v = catalog.load_catalog(cfg_path, dec_dir)
    expected_path = str(home / v_rel)
    t0 = datetime(2026, 12, 18, 6, 0, tzinfo=timezone.utc)

    # Branch 1: pack_sqlite_group returns status != 'ok' (absent non-required SQLite file).
    rc1, e1 = run_tier(cat_v, "15m", _ports(t0))
    assert rc1 == 0 and e1["outcome"] == "degraded"
    v_notices = [n for n in e1["notices"] if n.get("group") == "V" and n.get("code") == "degraded_capture"]
    assert len(v_notices) == 1
    assert v_notices[0]["path"] == expected_path and v_notices[0]["path"] != str(home)

    # Branch 2: pack_sqlite_group raises SnapshotError for V.
    real_pack_sqlite = engine.pack_sqlite_group

    def boom_on_v(c, asset, *args, **kwargs):
        if asset.group == "V":
            raise SnapshotError("forced sqlite failure")
        return real_pack_sqlite(c, asset, *args, **kwargs)

    monkeypatch.setattr(engine, "pack_sqlite_group", boom_on_v)
    rc2, e2 = run_tier(cat_v, "15m", _ports(t0 + timedelta(minutes=15)))
    assert rc2 == 0 and e2["outcome"] == "degraded"
    v_notices2 = [n for n in e2["notices"] if n.get("group") == "V" and n.get("code") == "degraded_capture"]
    assert len(v_notices2) == 1
    assert v_notices2[0]["path"] == expected_path and v_notices2[0]["path"] != str(home)


def test_verify_plan_local_skips_absent_retired_critical_group_only(tmp_path):
    """[ap:F7GXN8] Cause 2d (new behavior): _verify_plan_local excludes retired critical groups from absent while keeping active ones."""
    cat, cfg_path, _home, local_root, _state, dec_dir = _make_engine_fixture(tmp_path)
    cfg = json.loads(cfg_path.read_text(encoding="utf-8"))
    cfg["groups"]["R"] = {
        "title": "retired critical sqlite",
        "kind": "sqlite",
        "source": ".local/state/opencode-companion/old/retired.sqlite3",
        "criticality": "critical",
        "retention_domain": "ladder",
        "shrink_policy": "strict",
        "required": False,
        "tiers": [],
    }
    cfg_path.write_text(json.dumps(cfg), encoding="utf-8")
    cat_r = catalog.load_catalog(cfg_path, dec_dir)

    _picks, absent_empty = engine._verify_plan_local(cat_r, [], None)
    assert "R" not in absent_empty
    assert "A" in absent_empty

    t0 = datetime(2026, 12, 18, 6, 0, tzinfo=timezone.utc)
    assert run_tier(cat_r, "daily", _ports(t0))[0] == 0
    _picks2, absent_after = engine._verify_plan_local(cat_r, list_snapshots(local_root), None)
    assert absent_after == []


def test_active_git_k_missing_root_stays_latched_red_visible_and_thinning_paused(tmp_path):
    """[ap:F7GXN8] Preservation 5a (green on both baseline and fix): active Git K missing root stays latched, red, App-visible, and thinning-paused."""
    backup_status = _load_backup_status_for_engine()
    cat, _cfg_path, _cfg, _home, local_root, repos_root, _repos, dec_dir = _make_git_k_fixture(tmp_path, repo_names=("repo_a",))
    t0 = datetime(2026, 12, 10, 5, 15, tzinfo=timezone.utc)
    sd = _FakeSystemd()

    # Create 3 excess clean git snapshots (by copying snapshot folders with earlier stamps) so thinning would delete older ones if unpaused.
    rc0, e0 = run_tier(cat, "daily", _ports(t0))
    assert rc0 == 0, e0
    base_git_snap = next(s for s in e0["snapshots"] if s.endswith("-git"))
    for day_num in (8, 9):
        older_name = f"2026120{day_num}T0515Z-daily-git"
        dst = local_root / "snapshots" / older_name
        shutil.copytree(local_root / "snapshots" / base_git_snap, dst)
        r = json.loads((dst / "receipt.json").read_text(encoding="utf-8"))
        r["snapshot"] = older_name
        r["started_at"] = f"2026-12-0{day_num}T05:15:00Z"
        r["finished_at"] = f"2026-12-0{day_num}T05:15:05Z"
        (dst / "receipt.json").write_text(json.dumps(r), encoding="utf-8")
    git_snaps_before = {s["name"] for s in list_snapshots(local_root) if s["name"].endswith("-git")}
    assert len(git_snaps_before) == 3

    # Remove repos_root and run daily -> pack_git_group emits missing_required -> latches domains['git'].
    shutil.rmtree(repos_root)
    rc1, e1 = run_tier(cat, "daily", _ports(t0 + timedelta(days=1)))
    assert rc1 == EXIT_ALARM, e1
    alarmed_git = next(s for s in e1["snapshots"] if s.endswith("-git"))
    k_rcpt = json.loads((local_root / "snapshots" / alarmed_git / "receipt.json").read_text(encoding="utf-8"))["groups"]["K"]
    assert str(repos_root) in k_rcpt["missing_required"]

    raw_alarms = json.loads((local_root / "receipts" / "alarms.json").read_text(encoding="utf-8"))["domains"]
    assert raw_alarms["git"]["group"] == "K" and raw_alarms["git"]["kind"] == "missing_required"
    assert health._strict_critical_alarm_exists(raw_alarms, cat) is True
    assert "git" in health.load_alarms(local_root, cat)

    verdict = health.evaluate_health(cat, local_root, sd, t0 + timedelta(days=1, minutes=5), decisions_dir=dec_dir)
    assert verdict.state == "red" and verdict.alarm is True
    assert "git" in verdict.alarms and verdict.domains["git"]["alarm"] is not None
    rows, _texts = backup_status._problems(verdict.to_dict())
    assert any("alarm latched on domain git" in r["text"] for r in rows), rows

    # Both dry-run and locked prune keep 'git' paused, keep all older git snapshots, and archive NO superseded file.
    _rc_dry, dry = prune_now(cat, _ports(t0 + timedelta(days=1, minutes=6)), apply=False)
    assert "git" in dry["paused_domains"]
    _rc_app, applied = prune_now(cat, _ports(t0 + timedelta(days=1, minutes=7)), apply=True)
    assert "git" in applied["paused_domains"]
    assert not any(n.endswith("-git") for n in applied["removed"])
    assert not list((local_root / "receipts").glob("alarm-*-git-superseded*.json"))
    assert git_snaps_before.issubset({s["name"] for s in list_snapshots(local_root)})

    # plan_library_thinning pauses library-repository while git domain is latched.
    repo_sets = [
        {
            "name": f"2026120{d}T0535Z-nexus-data",
            "at": datetime(2026, 12, d, 5, 35, tzinfo=timezone.utc),
            "receipt": {"items": {"K": {"status": "ok"}}},
        }
        for d in range(1, 7)
    ]
    lib_plan = engine.plan_library_thinning(
        [], [], cat, repository=repo_sets, latched_domains=set(health.load_alarms(local_root, cat))
    )
    assert lib_plan["remove"] == []
    assert all(any("domain git alarm latched" in why for why in lib_plan["keep"][s["name"]]) for s in repo_sets)

    # Explicit ack clears git alarm and writes acknowledged archive.
    acked = health.ack_alarms(cat, local_root, domain="git", systemd_port=sd, now=t0 + timedelta(days=1, minutes=10))
    assert acked == ["git"]
    assert health.load_alarms(local_root, cat) == {}
    assert list((local_root / "receipts").glob("alarm-*-git-acknowledged*.json"))


def test_active_git_k_vanished_repo_and_legacy_alarm_stay_latched_until_ack(tmp_path):
    """[ap:F7GXN8] Preservation 5b (green on both baseline and fix): vanished repo & legacy source-less K alarms stay latched until ack."""
    backup_status = _load_backup_status_for_engine()
    cat, _cfg_path, _cfg, _home, local_root, _repos_root, repos, dec_dir = _make_git_k_fixture(
        tmp_path, repo_names=("repo_a", "repo_b")
    )
    t0 = datetime(2026, 12, 10, 5, 15, tzinfo=timezone.utc)
    sd = _FakeSystemd()

    rc0, e0 = run_tier(cat, "daily", _ports(t0))
    assert rc0 == 0, e0
    shutil.rmtree(repos["repo_a"])

    rc1, e1 = run_tier(cat, "daily", _ports(t0 + timedelta(days=1)))
    assert rc1 == EXIT_ALARM, e1
    alarmed_git = next(s for s in e1["snapshots"] if s.endswith("-git"))
    k_rcpt = json.loads((local_root / "snapshots" / alarmed_git / "receipt.json").read_text(encoding="utf-8"))["groups"]["K"]
    assert k_rcpt["missing_required"] == [str(repos["repo_a"])]

    assert "git" in health.load_alarms(local_root, cat)
    v1 = health.evaluate_health(cat, local_root, sd, t0 + timedelta(days=1, minutes=2), decisions_dir=dec_dir)
    assert v1.state == "red" and "git" in v1.alarms
    rows1, _ = backup_status._problems(v1.to_dict())
    assert any("alarm latched on domain git" in r["text"] for r in rows1)

    # Also verify a legacy source-less domains['git'] missing_required alarm stays strictly latched while K is active.
    alarms_path = local_root / "receipts" / "alarms.json"
    doc = json.loads(alarms_path.read_text(encoding="utf-8"))
    doc["domains"]["git"].pop("source", None)
    alarms_path.write_text(json.dumps(doc), encoding="utf-8")

    assert health._strict_critical_alarm_exists(doc["domains"], cat) is True
    assert "git" in health.load_alarms(local_root, cat)
    _rc, applied = prune_now(cat, _ports(t0 + timedelta(days=1, minutes=3)), apply=True)
    assert "git" in applied["paused_domains"]
    assert "git" in health.load_alarms(local_root, cat)
    assert not list((local_root / "receipts").glob("alarm-*-git-superseded*.json"))
    v2 = health.evaluate_health(cat, local_root, sd, t0 + timedelta(days=1, minutes=4), decisions_dir=dec_dir)
    assert v2.state == "red" and "git" in v2.alarms


def test_active_cross_tier_degraded_notices_survive_unrelated_15m_run(tmp_path):
    """[ap:F7GXN8] Preservation (green on both baseline and fix): active 1h G, daily I, and K git_repo_missed_once notices survive a 15m run."""
    cat, cfg_path, home, local_root, _state, dec_dir = _make_engine_fixture(tmp_path, with_git=True)
    cfg = json.loads(cfg_path.read_text(encoding="utf-8"))
    daemon = tmp_path / "daemon"
    daemon.mkdir(parents=True)
    cfg["retention_domains"]["nodes"] = {"keep": {"max_copies": 1000, "1h": 2, "daily": 2}, "max_removals_per_run": 4}
    cfg["groups"]["G"] = {
        "title": "nodes",
        "kind": "nodes",
        "root": str(daemon),
        "criticality": "critical",
        "retention_domain": "nodes",
        "shrink_policy": "floor_only",
        "shrink_floor": {"min_nodes": 1},
        "folder": "nodes",
        "tiers": ["1h"],
    }
    cfg["groups"]["I"] = {
        "title": "rebuild",
        "kind": "rebuild",
        "criticality": "standard",
        "retention_domain": "ladder",
        "shrink_policy": "off",
        "tiers": ["daily"],
    }
    cfg_path.write_text(json.dumps(cfg), encoding="utf-8")
    cat2 = catalog.load_catalog(cfg_path, dec_dir)

    t0 = datetime(2026, 12, 18, 6, 0, tzinfo=timezone.utc)
    assert run_tier(cat2, "15m", _ports(t0))[0] == 0

    carried = [
        health.ItemNotice("degraded_capture", "G", str(daemon), "g notice", "2026-12-18T05:00:00Z", 2, "20261218T0405Z-1h-nodes").to_dict(),
        health.ItemNotice("degraded_capture", "I", str(home / ".bashrc"), "i notice", "2026-12-18T05:15:00Z", 1, "20261217T0515Z-daily").to_dict(),
        health.ItemNotice("git_repo_missed_once", "K", "/repos/demo", "demo missed once", "2026-12-18T05:15:00Z", 1, "20261217T0515Z-daily-git").to_dict(),
    ]
    h_path = local_root / "receipts" / "health.json"
    h_doc = json.loads(h_path.read_text(encoding="utf-8"))
    h_doc["notices"] = carried
    h_path.write_text(json.dumps(h_doc), encoding="utf-8")

    rc, ent = run_tier(cat2, "15m", _ports(t0 + timedelta(minutes=15)))
    assert rc == 0 and ent["outcome"] == "degraded"
    h_after = json.loads(h_path.read_text(encoding="utf-8"))
    by_group = {n["group"]: n for n in h_after["notices"] if n["group"] in {"G", "I", "K"}}
    assert set(by_group) == {"G", "I", "K"}
    assert by_group["K"]["code"] == "git_repo_missed_once"
    assert by_group["K"]["pinned_snapshot"] == "20261217T0515Z-daily-git"

