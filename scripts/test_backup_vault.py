"""Real-ext4 & real-SQLite tests for scripts/backup/vault.py (MasterSpec [ap:K22O85] §5.1, §5.7, §5.8)."""
from __future__ import annotations

import gzip
import hashlib
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

import pytest

SCRIPTS_DIR = Path(__file__).resolve().parent
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

from backup import catalog, decisions, engine, health, vault
from backup.decisions import DecisionRequest, GuardError
from backup.health import UnitState
from backup.vault import (
    LOCAL_ID,
    STAGE_ID,
    SnapshotError,
    SyncBackWindowError,
    check_root,
    execute_approved_delete,
    guarded_delete,
    init_vaults,
    refuse_in_syncback_window,
    restore_in_place,
    restore_side,
    sqlite_snapshot,
    zones,
)


def _make_config(tmp_path: Path, *, in_place_n: bool = False) -> tuple[Path, Path, Path, Path, Path]:
    home = tmp_path / "home"
    local_root = tmp_path / "vault"
    state_dir = tmp_path / "state"
    dec_dir = tmp_path / "decisions"
    (home / ".config" / "opencode").mkdir(parents=True, exist_ok=True)
    (home / ".config" / "opencode" / "app.json").write_text('{"ok": true}\n', encoding="utf-8")
    (home / ".local" / "state" / "opencode-companion" / "engine").mkdir(parents=True, exist_ok=True)
    (home / ".local" / "share" / "opencode").mkdir(parents=True, exist_ok=True)
    cfg = {
        "schema_version": 2,
        "user": "tester",
        "home": str(home),
        "local_root": str(local_root),
        "state_dir": str(state_dir),
        "decisions_dir": str(dec_dir),
        "universal_excludes": ["*.lock", "*.pid", "*.tmp", "*.part"],
        "watched_roots": [".config", ".local/state/opencode-companion"],
        "known_unbacked": {".config": ["procps"]},
        "known_ephemeral": {".local/state/opencode-companion": ["backup"]},
        "retention_domains": {
            "ladder": {"keep": {"max_copies": 1000, "15m": 4, "hourly": 4, "6h": 4, "daily": 4, "weekly": 2, "monthly": 2}, "max_removals_per_run": 4},
            "engine": {"keep": {"max_copies": 1000, "15m": 4, "hourly": 4, "daily": 4, "weekly": 2}, "max_removals_per_run": 4},
            "state": {"keep": {"max_copies": 1000, "daily": 4, "weekly": 2}, "max_removals_per_run": 4},
        },
        "ladder": {"15m": 4, "hourly": 4, "6h": 4, "daily": 4, "weekly": 2, "monthly": 2},
        "max_removals_per_run": 4,
        "shrink": {"limit": 0.3, "min_files": 5, "tree_min_bytes": 1024, "db_min_bytes": 1024},
        "backup_due_s": {"15m": 2700, "daily": 93600, "verify": 691200},
        "stage_reserve_bytes": 1024 * 1024,
        "gzip_workers": 2,
        "groups": {
            "A": {
                "title": "config allowlist",
                "kind": "tree",
                "criticality": "critical",
                "retention_domain": "ladder",
                "shrink_policy": "strict",
                "sources": [".config/opencode"],
                "required": [".config/opencode"],
                "exclude": [],
                "tiers": ["15m", "daily"],
            },
            "N": {
                "title": "Engine Room DB",
                "kind": "sqlite",
                "source": ".local/state/opencode-companion/engine/engine.sqlite3",
                "criticality": "critical",
                "retention_domain": "engine",
                "shrink_policy": "strict",
                "folder": "engine",
                "level": 1,
                "required": True,
                "tiers": ["15m", "daily"],
                "restore": {
                    "in_place_enabled": in_place_n,
                    "units": ["oc-engine.service"],
                    "stop": "oc-engine.service",
                    "start": "oc.sh engine start",
                },
            },
        },
    }
    cfg_path = tmp_path / "backup.json"
    cfg_path.write_text(json.dumps(cfg), encoding="utf-8")
    return cfg_path, home, local_root, state_dir, dec_dir


def _create_sqlite(db_path: Path, rows: list[tuple[int, str]], *, wal: bool = False) -> None:
    db_path.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(str(db_path))
    try:
        con.execute("PRAGMA journal_mode=WAL" if wal else "PRAGMA journal_mode=DELETE")
        con.execute("CREATE TABLE IF NOT EXISTS items (id INTEGER PRIMARY KEY, val TEXT)")
        con.executemany("INSERT OR REPLACE INTO items VALUES (?, ?)", rows)
        con.commit()
    finally:
        con.close()


def _create_real_hot_journal_db(db_path: Path) -> None:
    """Create a genuine SQLite database with a live hot rollback -journal (causing mode=ro readonly OperationalError)."""
    src = db_path.with_name("seed.sqlite3")
    _create_sqlite(src, [(1, "committed-v1"), (2, "committed-v2")], wal=False)
    con = sqlite3.connect(str(src), isolation_level=None)
    try:
        con.execute("PRAGMA journal_mode=DELETE")
        con.execute("PRAGMA synchronous=FULL")
        con.execute("BEGIN IMMEDIATE")
        con.execute("UPDATE items SET val = 'uncommitted-dirty' WHERE id = 1")
        # Flush dirty pages + rollback journal to disk while transaction is open (simulating SIGKILL!).
        con.execute("PRAGMA cache_size=1")
        for i in range(10, 60):
            con.execute("INSERT INTO items VALUES (?, ?)", (i, "x" * 2000))
        journal_src = Path(f"{src}-journal")
        assert journal_src.exists() and journal_src.stat().st_size > 0
        db_path.write_bytes(src.read_bytes())
        Path(f"{db_path}-journal").write_bytes(journal_src.read_bytes())
        con.execute("ROLLBACK")
    finally:
        con.close()
        src.unlink(missing_ok=True)
        Path(f"{src}-journal").unlink(missing_ok=True)


def _sha256(p: Path) -> str:
    return hashlib.sha256(p.read_bytes()).hexdigest()


def test_check_root_and_guarded_delete_support_n_and_s_and_refuse_violations(tmp_path):
    cfg_path, home, local_root, state_dir, dec_dir = _make_config(tmp_path)
    cat = catalog.load_catalog(cfg_path, dec_dir)
    info = init_vaults(cat)
    assert Path(info["local_root"]) == local_root.resolve()
    assert (local_root / "receipts" / "deletes").is_dir()

    # Guard 1: wrong marker, missing marker, inside home, relative path all refused.
    with pytest.raises(GuardError):
        check_root("relative/path", LOCAL_ID, cat)
    with pytest.raises(GuardError):
        check_root(local_root, STAGE_ID, cat)
    inside_home = home / "not-a-vault"
    inside_home.mkdir()
    with pytest.raises(GuardError):
        check_root(inside_home, LOCAL_ID, cat)

    z = zones(cat)
    # Valid v2 Group N and Group S snapshot folders pass guarded_delete cleanly.
    snap_n = z["snapshots"].container / "20261209T1015Z-15m-engine"
    snap_n.mkdir()
    (snap_n / "N.sqlite3.gz").write_bytes(b"gz")
    (snap_n / "receipt.json").write_text("{}", encoding="utf-8")
    assert guarded_delete(snap_n, z["snapshots"], cat) is True
    assert not snap_n.exists()

    snap_s = z["snapshots"].container / "20261209T0515Z-daily-state"
    snap_s.mkdir()
    (snap_s / "S.tar.gz").write_bytes(b"gz")
    (snap_s / "S-manifest.json.gz").write_bytes(b"gz")
    (snap_s / "receipt.json").write_text("{}", encoding="utf-8")
    assert guarded_delete(snap_s, z["snapshots"], cat) is True

    # Foreign file inside snapshot folder is refused and nothing deleted.
    bad_snap = z["snapshots"].container / "20261209T1030Z-15m"
    bad_snap.mkdir()
    (bad_snap / "foreign.txt").write_text("nope", encoding="utf-8")
    (bad_snap / "receipt.json").write_text("{}", encoding="utf-8")
    with pytest.raises(GuardError, match="foreign.txt"):
        guarded_delete(bad_snap, z["snapshots"], cat)
    assert (bad_snap / "receipt.json").exists()

    # Symlink refused.
    link = z["snapshots"].container / "20261209T1045Z-15m"
    link.symlink_to(bad_snap)
    with pytest.raises(GuardError, match="symlink"):
        guarded_delete(link, z["snapshots"], cat)


def test_group_v_stage_and_snapshot_guarded_delete_match_group_n(tmp_path):
    """Group V stages and packs SQLite snapshots via the exact same guarded_delete mechanism as Group N."""
    cfg_path, home, _local_root, _state_dir, dec_dir = _make_config(tmp_path)
    cat = catalog.load_catalog(cfg_path, dec_dir)
    init_vaults(cat)
    z = zones(cat)

    v2_db = home / ".local" / "state" / "opencode-companion" / "manager-v2" / "v2.sqlite3"
    _create_sqlite(v2_db, [(1, "turn-one"), (2, "turn-two")], wal=True)

    # Real online SQLite snapshot stages V-<pid>-<hex>.sqlite3 and deletes it cleanly via z["stage"].
    res = sqlite_snapshot(v2_db, "V", cat, z["stage"], recover_incidental_hot_journal=False)
    staged = res["staged"]
    assert staged.name.startswith("V-") and staged.name.endswith(".sqlite3")
    assert staged.is_file()
    assert guarded_delete(staged, z["stage"], cat) is True
    assert not staged.exists()

    # Sidecar and -recover staging files for Group V match Group N's exact STAGE_FILE_RE grammar.
    for sample in (
        "V-4113138-b15958cf.sqlite3",
        "V-4174044-854e977d.sqlite3-wal",
        "V-4174044-854e977d.sqlite3-shm",
        "V-4174044-854e977d-recover.sqlite3-journal",
    ):
        p = z["stage"].container / sample
        p.write_bytes(b"stage")
        assert guarded_delete(p, z["stage"], cat) is True
        assert not p.exists()

    # Snapshot folder containing V.sqlite3.gz passes guarded_delete during thinning/pruning.
    snap_v = z["snapshots"].container / "20261212T0215Z-15m"
    snap_v.mkdir()
    (snap_v / "V.sqlite3.gz").write_bytes(b"gz")
    (snap_v / "receipt.json").write_text("{}", encoding="utf-8")
    assert guarded_delete(snap_v, z["snapshots"], cat) is True
    assert not snap_v.exists()

    # Unregistered group letters are still refused by both stage and snapshot zones.
    bad_stage = z["stage"].container / "Z-1234-deadbeef.sqlite3"
    bad_stage.write_bytes(b"nope")
    with pytest.raises(GuardError, match="not one this tool makes"):
        guarded_delete(bad_stage, z["stage"], cat)
    assert bad_stage.exists()

    bad_snap = z["snapshots"].container / "20261212T0230Z-15m"
    bad_snap.mkdir()
    (bad_snap / "Z.sqlite3.gz").write_bytes(b"gz")
    (bad_snap / "receipt.json").write_text("{}", encoding="utf-8")
    with pytest.raises(GuardError, match="Z.sqlite3.gz"):
        guarded_delete(bad_snap, z["snapshots"], cat)
    assert (bad_snap / "receipt.json").exists()


def test_sqlite_snapshot_recovers_real_incidental_hot_journal_with_zero_source_writes(tmp_path):
    cfg_path, home, local_root, state_dir, dec_dir = _make_config(tmp_path)
    cat = catalog.load_catalog(cfg_path, dec_dir)
    init_vaults(cat)
    z = zones(cat)

    db_dir = home / ".config" / "opencode" / "hotdb"
    db_dir.mkdir(parents=True)
    db_path = db_dir / "Reporting and NEL"
    _create_real_hot_journal_db(db_path)
    journal_path = Path(f"{db_path}-journal")

    # Confirm raw mode=ro genuinely fails with readonly OperationalError on this real hot journal.
    with pytest.raises(sqlite3.OperationalError, match="(?i)readonly"):
        con = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
        try:
            con.execute("SELECT * FROM items").fetchall()
        finally:
            con.close()

    # Snapshot before hashes and mtimes to prove ZERO writes to source!
    db_sha_before = _sha256(db_path)
    j_sha_before = _sha256(journal_path)
    db_mtime_before = db_path.stat().st_mtime_ns
    j_mtime_before = journal_path.stat().st_mtime_ns

    # Without recover_incidental_hot_journal (declared SQLite group behavior): fails loudly.
    with pytest.raises(SnapshotError):
        sqlite_snapshot(db_path, "A", cat, z["stage"], recover_incidental_hot_journal=False)

    # With recover_incidental_hot_journal=True: recovers privately in staging with ZERO source writes!
    res = sqlite_snapshot(db_path, "A", cat, z["stage"], recover_incidental_hot_journal=True)
    try:
        assert res["recovered_hot_journal"] is True
        assert res["quick_check"] == "ok"
        with sqlite3.connect(f"file:{res['staged']}?mode=ro", uri=True) as con:
            rows = con.execute("SELECT id, val FROM items ORDER BY id").fetchall()
        assert rows == [(1, "committed-v1"), (2, "committed-v2")]
    finally:
        guarded_delete(res["staged"], z["stage"], cat)

    # Prove source DB and hot journal were 100% untouched byte-for-byte and mtime-for-mtime.
    assert _sha256(db_path) == db_sha_before
    assert _sha256(journal_path) == j_sha_before
    assert db_path.stat().st_mtime_ns == db_mtime_before
    assert journal_path.stat().st_mtime_ns == j_mtime_before

    # Unrecoverable corrupt DB + journal raises SnapshotError and leaves 0 leftovers in stage.
    bad_db = db_dir / "corrupt.sqlite3"
    bad_db.write_bytes(b"SQLite format 3\x00" + b"\xff" * 4096)
    Path(f"{bad_db}-journal").write_bytes(b"\xde\xad\xbe\xef" * 1024)
    with pytest.raises(SnapshotError):
        sqlite_snapshot(bad_db, "A", cat, z["stage"], recover_incidental_hot_journal=True)
    leftovers = [p.name for p in z["stage"].container.iterdir() if p.name != ".oc-backup-root.json"]
    assert leftovers == []


def test_execute_approved_delete_pinned_bottom_up_boolean_shell_exclusion_and_resume(tmp_path):
    cfg_path, home, local_root, state_dir, dec_dir = _make_config(tmp_path)
    cat = catalog.load_catalog(cfg_path, dec_dir)
    init_vaults(cat)

    # Target inside strict Group A source (.config/opencode/stale-cache) -> earns ShrinkCredit!
    target = home / ".config" / "opencode" / "stale-cache"
    (target / "nested" / "deep").mkdir(parents=True)
    (target / "a.txt").write_text("alpha", encoding="utf-8")
    (target / "nested" / "deep" / "b.txt").write_text("bravo-data", encoding="utf-8")
    (target / "nested" / "link.txt").symlink_to("deep/b.txt")

    req = DecisionRequest(
        action="delete",
        paths=[str(target)],
        by_role="dan",
        by_ref="[ap:3JKKW6]",
        reason="remove stale cache cleanly",
    )
    dec = decisions.create_decision(req, cat, dec_dir)

    # 1. Pure boolean shell/vault mutual exclusion: admit to shell -> vault skips without takeover_shell!
    admit = decisions.verify_and_admit_for_guard([str(target)], {"home": home, "catalog": cat}, dec_dir)
    assert admit.ok and admit.outcome == "allowed_by_decision"

    r_skip = execute_approved_delete(dec, cat, dec_dir, takeover_shell=False)
    assert r_skip.targets[0].post_state == "admitted_to_shell_pending"
    assert target.exists()  # untouched!

    # 2. Explicit takeover_shell=True deletes bottom-up via dir_fd + O_NOFOLLOW, mirrors receipt, records credit!
    r_ok = execute_approved_delete(dec, cat, dec_dir, takeover_shell=True)
    assert r_ok.executor == "backup.vault"
    assert r_ok.targets[0].post_state == "deleted"
    assert r_ok.targets[0].count_source == "witness_on_resume"
    assert r_ok.targets[0].removed_files == 3
    assert len(r_ok.targets[0].shrink_credit_ids) == 1
    assert not target.exists()
    assert (dec_dir / "consumed" / f"{dec.decision_id}.json").is_file()
    assert not (dec_dir / "active" / f"{dec.decision_id}.json").exists()
    assert (local_root / "receipts" / "deletes" / f"{r_ok.receipt_id}.json").is_file()

    # 3. Crashed executing resume (all files unlinked before crash -> witness_on_resume preserves shrink credit).
    t2 = home / ".config" / "opencode" / "crashed-dir"
    t2.mkdir()
    (t2 / "x.txt").write_text("hello-crash", encoding="utf-8")
    dec2 = decisions.create_decision(
        DecisionRequest("delete", [str(t2)], "manager", "[ap:TEST]", "crash test"), cat, dec_dir
    )
    decisions.claim_for_vault(dec2.decision_id, dec_dir)
    # Simulate crash after final unlink, before receipt write.
    (t2 / "x.txt").unlink()
    t2.rmdir()
    r2 = execute_approved_delete(dec2, cat, dec_dir)
    assert r2.targets[0].post_state == "deleted"
    assert r2.targets[0].count_source == "witness_on_resume"
    assert r2.targets[0].removed_files == 1
    assert len(r2.targets[0].shrink_credit_ids) == 1


def test_restore_group_n_in_place_gate_owner_running_and_l1_marker(tmp_path):
    class _FakeSystemd:
        def __init__(self, active: bool) -> None:
            self.active = active

        def unit_states(self, units):
            return {
                u: UnitState(name=u, active_state="active" if self.active else "inactive")
                for u in units
            }

    class _FakeClock:
        def __init__(self, dt: datetime) -> None:
            self._dt = dt

        def utc_now(self) -> datetime:
            return self._dt

        def local_now(self) -> datetime:
            return self._dt.astimezone()

    # Seed real Group N Store with a waiting message & run 15m backup with default in_place_enabled=False.
    from engine.state import schema as state_schema
    from engine.store import Store

    fake_proc = tmp_path / "fake_proc"
    fake_proc.mkdir()
    fake_locks = tmp_path / "fake_locks"
    fake_locks.write_text("", encoding="utf-8")

    cfg_path, home, local_root, state_dir, dec_dir = _make_config(tmp_path, in_place_n=False)
    engine_db = home / ".local" / "state" / "opencode-companion" / "engine" / "engine.sqlite3"
    s0 = Store.open(engine_db, create=True)
    try:
        state_schema.ensure(s0)
        with s0.write("state") as tx:
            tx.execute(
                """INSERT INTO messages (
                    key, kind, sender, "to", body, delivery, record, reply_to, supersedes,
                    carry_of, wake, door, state, created_at, claims
                ) VALUES (
                    'v:wait:1', 'steer', 'engine', 'role:primary', 'snapshot truth', 'steer',
                    NULL, NULL, NULL, NULL, 'now', NULL, 'waiting', 1000.0, 0
                )"""
            )
    finally:
        s0.close()
    cat = catalog.load_catalog(cfg_path, dec_dir)
    init_vaults(cat)

    t0 = datetime(2026, 12, 9, 10, 15, tzinfo=timezone.utc)
    ports = engine.BackupPorts(
        _FakeSystemd(False),
        vault.DefaultLibrarySettingsPort(),
        vault.DefaultSudoReadPort(),
        _FakeClock(t0),
        due_ring_port=lambda *_a, **_kw: [],
    )
    code, entry = engine.run_tier(cat, "15m", ports)
    assert code == 0, entry
    n_snap = next(s for s in entry["snapshots"] if s.endswith("-engine"))

    # 1. Side-folder restore works IMMEDIATELY even when in_place_enabled=False!
    side = tmp_path / "restore-n-side"
    side_res = restore_side(cat, "N", n_snap, side)
    assert side_res["quick_check"] == "ok"
    assert Path(side_res["path"]).is_file()

    # 2. In-place restore MUST refuse with in_place_disabled while in_place_enabled=False!
    with pytest.raises(GuardError, match="in_place_disabled"):
        restore_in_place(cat, "N", n_snap, systemd_port=_FakeSystemd(False), proc_root=fake_proc, proc_locks_path=fake_locks)

    # 3. Flip in_place_enabled=True: refuses if oc-engine.service active!
    cfg_enabled, _, _, _, _ = _make_config(tmp_path, in_place_n=True)
    cat_on = catalog.load_catalog(cfg_enabled, dec_dir)
    with pytest.raises(GuardError, match="owner_running"):
        restore_in_place(cat_on, "N", n_snap, systemd_port=_FakeSystemd(True), proc_root=fake_proc, proc_locks_path=fake_locks)

    # 4. Mutate live DB, stop oc-engine.service, run restore_in_place -> U8-P9 moves old aside, marks restored on staged, zero Group N marker!
    s_mut = Store.open(engine_db, create=False)
    try:
        with s_mut.write("state") as tx:
            tx.execute("UPDATE messages SET body = 'corrupted-later' WHERE key = 'v:wait:1'")
    finally:
        s_mut.close()
    res = restore_in_place(cat_on, "N", n_snap, systemd_port=_FakeSystemd(False), now=t0, proc_root=fake_proc, proc_locks_path=fake_locks)
    assert res["quick_check_in_place"] == "ok"
    assert res["marked_restored"] == 1
    assert "restore_marker" not in res
    assert not (engine_db.parent / "restore-marker.json").exists()
    assert not engine_db.with_name(f"{engine_db.name}.restore.json").exists()
    assert "engine.sqlite3" in res["moved_aside"]
    assert (engine_db.parent / res["moved_aside"]["engine.sqlite3"]).is_file()
    r = Store.reader(engine_db)
    try:
        row = r.read("SELECT body, state FROM messages WHERE key = 'v:wait:1'")[0]
        assert (row["body"], row["state"]) == ("snapshot truth", "not known")
    finally:
        r.close()


def test_syncback_window_typed_guard():
    inside = datetime(2026, 12, 9, 9, 0, tzinfo=timezone.utc).astimezone().replace(hour=9, minute=0)
    with pytest.raises(SyncBackWindowError):
        refuse_in_syncback_window(inside)


# ---------------------------------------------------------------- WO1: missing_required is never a good copy ([ap:T5RPDX])

def test_restore_gates_win_and_legacy_ok_missing_required_is_refused(tmp_path):
    """WO1 #2/#5: owner/W2-A gates unchanged, and the defensive clean-copy rule refuses a legacy `ok` + missing receipt."""

    class _FakeSystemd:
        def __init__(self, active: bool) -> None:
            self.active = active

        def unit_states(self, units):
            return {u: UnitState(name=u, active_state="active" if self.active else "inactive") for u in units}

    class _FakeClock:
        def __init__(self, dt: datetime) -> None:
            self._dt = dt

        def utc_now(self) -> datetime:
            return self._dt

        def local_now(self) -> datetime:
            return self._dt.astimezone()

    fake_proc = tmp_path / "fake_proc"
    fake_proc.mkdir()
    fake_locks = tmp_path / "fake_locks"
    fake_locks.write_text("", encoding="utf-8")
    cfg_path, home, local_root, _state, dec_dir = _make_config(tmp_path, in_place_n=False)
    engine_db = home / ".local" / "state" / "opencode-companion" / "engine" / "engine.sqlite3"
    _create_sqlite(engine_db, [(1, "snapshot-truth")], wal=True)
    cat = catalog.load_catalog(cfg_path, dec_dir)
    init_vaults(cat)
    t0 = datetime(2026, 12, 9, 10, 15, tzinfo=timezone.utc)
    ports = engine.BackupPorts(
        _FakeSystemd(False),
        vault.DefaultLibrarySettingsPort(),
        vault.DefaultSudoReadPort(),
        _FakeClock(t0),
        due_ring_port=lambda *_a, **_kw: [],
    )
    code, entry = engine.run_tier(cat, "15m", ports)
    assert code == 0, entry
    n_snap = next(s for s in entry["snapshots"] if s.endswith("-engine"))

    # A later, hand-written legacy receipt: status "ok" while it names a missing required source.
    legacy = "20261209T1030Z-15m-engine"
    legacy_path = local_root / "snapshots" / legacy
    legacy_path.mkdir()
    original = json.loads((local_root / "snapshots" / n_snap / "receipt.json").read_text(encoding="utf-8"))
    n_entry = dict(original["groups"]["N"], status="ok", missing_required=[".local/share/opencode/opencode.db"])
    n_entry.pop("error", None)
    shutil.copy2(local_root / "snapshots" / n_snap / "N.sqlite3.gz", legacy_path / "N.sqlite3.gz")
    (legacy_path / "receipt.json").write_text(
        json.dumps(
            {
                "tool": "oc-backup",
                "version": 2,
                "snapshot": legacy,
                "tier": "15m",
                "started_at": "2026-12-09T10:30:00Z",
                "finished_at": "2026-12-09T10:30:20Z",
                "groups": {"N": n_entry},
            }
        ),
        encoding="utf-8",
    )

    # The in_place_disabled gate answers first, for a legacy-shaped snapshot exactly as for a clean one.
    with pytest.raises(GuardError, match="in_place_disabled"):
        restore_in_place(cat, "N", legacy, systemd_port=_FakeSystemd(False), proc_root=fake_proc, proc_locks_path=fake_locks)

    # The owner gate answers next when in-place restore is enabled.
    cfg_enabled, _home2, _local2, _state2, _dec2 = _make_config(tmp_path, in_place_n=True)
    cat_on = catalog.load_catalog(cfg_enabled, dec_dir)
    with pytest.raises(GuardError, match="owner_running"):
        restore_in_place(cat_on, "N", legacy, systemd_port=_FakeSystemd(True), proc_root=fake_proc, proc_locks_path=fake_locks)

    # With both gates satisfied, the defensive clean-copy rule refuses the legacy receipt.
    with pytest.raises(SnapshotError, match="no good copy"):
        restore_in_place(cat_on, "N", legacy, systemd_port=_FakeSystemd(False), proc_root=fake_proc, proc_locks_path=fake_locks)

    # Side-folder restore applies the same rule, and the earlier clean copy still restores.
    with pytest.raises(SnapshotError, match="no good copy"):
        restore_side(cat, "N", legacy, tmp_path / "side-legacy")
    assert restore_side(cat, "N", n_snap, tmp_path / "side-clean")["quick_check"] == "ok"


# ---------------------------------------------------------------- WO1: truthful partial progress & same-approval resume

def _make_stubborn_tree(home: Path) -> Path:
    """A Group A tree whose `locked/` subfolder cannot be unlinked by this non-root test user (real EACCES)."""
    target = home / ".config" / "opencode" / "stubborn-tree"
    (target / "nested").mkdir(parents=True)
    (target / "locked").mkdir()
    (target / "a.txt").write_text("alpha", encoding="utf-8")        # 5 bytes
    (target / "b.txt").write_text("bravo!!", encoding="utf-8")      # 7 bytes
    (target / "nested" / "c.txt").write_text("charlie-data!", encoding="utf-8")  # 13 bytes
    (target / "locked" / "stuck.txt").write_text("stuck-bytes", encoding="utf-8")  # 11 bytes
    os.chmod(target / "locked", 0o555)
    return target


def _chmod_open(path: Path) -> None:
    try:
        os.chmod(path, 0o755)
    except FileNotFoundError:
        pass


def test_mid_tree_permission_error_keeps_progress_credits_and_resumes_same_decision(tmp_path):
    """WO1: one uncooperative child never aborts siblings; receipt counts/credit are truthful; same approval resumes."""
    cfg_path, home, _local_root, _state, dec_dir = _make_config(tmp_path)
    cat = catalog.load_catalog(cfg_path, dec_dir)
    init_vaults(cat)
    target = _make_stubborn_tree(home)
    locked = target / "locked"
    try:
        dec = decisions.create_decision(
            DecisionRequest("delete", [str(target)], "dan", "[ap:3JKKW6]", "remove a half-stubborn stale tree"),
            cat,
            dec_dir,
        )
        witness = dec.targets[0].witness
        assert witness is not None and witness.file_count == 4 and witness.size_bytes == 36

        # Pass 1: the locked child raises a real PermissionError mid-tree; every accessible sibling still goes.
        r1 = execute_approved_delete(dec, cat, dec_dir)
        rt1 = r1.targets[0]
        assert rt1.post_state == "error"
        assert rt1.removed_files == 3 and rt1.removed_bytes == 25  # never the false 0/0 pair
        assert "stuck.txt" in (rt1.error or "") and "PermissionError" in (rt1.error or "")
        assert len(rt1.shrink_credit_ids) == 1
        assert not (target / "a.txt").exists() and not (target / "b.txt").exists()
        assert not (target / "nested").exists() and (locked / "stuck.txt").exists()

        # The target stays unconsumed and its caught progress is recorded on the same decision (hash still valid).
        active_file = dec_dir / "active" / f"{dec.decision_id}.json"
        assert active_file.is_file()
        raw = json.loads(active_file.read_text(encoding="utf-8"))
        assert raw["targets"][0]["consumed_at"] is None
        assert raw["targets"][0]["vault_partial"] == {"files": 3, "dirs": 1, "bytes": 25, "error": rt1.error}
        live = decisions.DecisionRecord.from_dict(raw)
        assert decisions._verify_decision_sha256(live) is True

        # Pass 1's measured progress is credited exactly once (no zero-credit loss).
        delta1 = decisions.consume_shrink_credits("A", "1970-01-01T00:00:00Z", "snap-1", dec_dir, cat=cat)
        assert (delta1.removed_files, delta1.removed_bytes) == (3, 25)

        # Obstacle clears; applying the SAME decision resumes after its own caught progress and finishes.
        _chmod_open(locked)
        r2 = execute_approved_delete(dec, cat, dec_dir)
        rt2 = r2.targets[0]
        assert rt2.post_state == "deleted"
        assert rt2.count_source == "vault_partial_cumulative"
        assert rt2.removed_files == 4 and rt2.removed_bytes == 36
        assert not target.exists()
        assert (dec_dir / "consumed" / f"{dec.decision_id}.json").is_file()
        assert not active_file.exists()

        # Credit covers the original witness exactly once in total.
        delta2 = decisions.consume_shrink_credits("A", "1970-01-01T00:00:00Z", "snap-2", dec_dir, cat=cat)
        assert (delta2.removed_files, delta2.removed_bytes) == (1, 11)
        delta3 = decisions.consume_shrink_credits("A", "1970-01-01T00:00:00Z", "snap-3", dec_dir, cat=cat)
        assert (delta3.removed_files, delta3.removed_bytes) == (0, 0)
        sc = json.loads((dec_dir / "shrink-credits.json").read_text(encoding="utf-8"))
        key = decisions._hw_key(dec.decision_id, dec.targets[0].canonical_path, "A", ".config/opencode")
        assert sc["high_water"][key]["cumulative_credited_files"] == 4
        assert sc["high_water"][key]["cumulative_credited_bytes"] == 36
    finally:
        _chmod_open(locked)


def test_multi_target_partial_pass_consumes_finished_sibling_and_second_pass_finishes_only_the_rest(tmp_path):
    """WO1 #5: completed targets keep their independent consumed_at; Pass 2 skips them and finishes only the partial one."""
    cfg_path, home, _local_root, _state, dec_dir = _make_config(tmp_path)
    cat = catalog.load_catalog(cfg_path, dec_dir)
    init_vaults(cat)
    done_target = home / ".config" / "opencode" / "finished-sibling"
    (done_target / "sub").mkdir(parents=True)
    (done_target / "one.txt").write_text("one!", encoding="utf-8")
    (done_target / "sub" / "two.txt").write_text("two!", encoding="utf-8")
    stubborn = _make_stubborn_tree(home)
    locked = stubborn / "locked"
    try:
        dec = decisions.create_decision(
            DecisionRequest("delete", [str(done_target), str(stubborn)], "manager", "[ap:TEST]", "multi-target"),
            cat,
            dec_dir,
        )

        done_canon, stubborn_canon = (t.canonical_path for t in dec.targets)
        r1 = execute_approved_delete(dec, cat, dec_dir)
        states = {t.canonical_path: t.post_state for t in r1.targets}
        assert states[done_canon] == "deleted"
        assert states[stubborn_canon] == "error"
        raw = json.loads((dec_dir / "active" / f"{dec.decision_id}.json").read_text(encoding="utf-8"))
        by_path = {t["canonical_path"]: t for t in raw["targets"]}
        assert by_path[done_canon]["consumed_at"] is not None
        assert by_path[stubborn_canon]["consumed_at"] is None
        assert raw["state"] == "active"

        _chmod_open(locked)
        r2 = execute_approved_delete(dec, cat, dec_dir)
        assert [t.canonical_path for t in r2.targets] == [stubborn_canon]  # finished sibling skipped
        assert r2.targets[0].post_state == "deleted"
        assert r2.targets[0].removed_files == 4
        assert (dec_dir / "consumed" / f"{dec.decision_id}.json").is_file()

        # Total credited across both targets is exactly each original witness, once.
        delta = decisions.consume_shrink_credits("A", "1970-01-01T00:00:00Z", "snap-multi", dec_dir, cat=cat)
        assert (delta.removed_files, delta.removed_bytes) == (6, 44)  # finished 2 files/8B + stubborn 4 files/36B
    finally:
        _chmod_open(locked)


def test_new_file_or_inode_after_partial_progress_still_refuses_witness_changed(tmp_path):
    """WO1 #4: partial retry is monotonic only — additions still refuse, never a blanket allow_partial_retry."""
    cfg_path, home, _local_root, _state, dec_dir = _make_config(tmp_path)
    cat = catalog.load_catalog(cfg_path, dec_dir)
    init_vaults(cat)
    target = _make_stubborn_tree(home)
    locked = target / "locked"
    try:
        dec = decisions.create_decision(
            DecisionRequest("delete", [str(target)], "dan", "[ap:TEST]", "monotonic only"),
            cat,
            dec_dir,
        )
        r1 = execute_approved_delete(dec, cat, dec_dir)
        assert r1.targets[0].post_state == "error"

        _chmod_open(locked)
        added = target / "brand-new.txt"
        added.write_text("new data", encoding="utf-8")
        future_ns = time.time_ns() + 10_000_000_000
        os.utime(added, ns=(future_ns, future_ns))
        r_mut = execute_approved_delete(dec, cat, dec_dir)
        assert r_mut.targets[0].post_state == "witness_changed"
        assert r_mut.targets[0].removed_files == 3  # prior caught progress stays truthful, not reset to 0
        assert (dec_dir / "active" / f"{dec.decision_id}.json").is_file()

        # Removing the added file restores monotonic shrink and the same approval finishes.
        added.unlink()
        r2 = execute_approved_delete(dec, cat, dec_dir)
        assert r2.targets[0].post_state == "deleted"
        assert r2.targets[0].removed_files == 4
    finally:
        _chmod_open(locked)


def test_run_lock_uses_exact_kernel_flock_with_zero_sleep_and_port_open_has_no_timeout(tmp_path, monkeypatch):
    """WO-4: run_lock uses non-blocking or blocking kernel flock with zero time.sleep; _port_open passes no timeout=."""
    import socket
    import threading
    from backup import catalog, vault

    cfg_path, _home, _local, _state, dec_dir = _make_config(tmp_path)
    cat = catalog.load_catalog(cfg_path, decisions_dir=dec_dir)
    monkeypatch.setattr(vault.time, "sleep", lambda *_a, **_kw: (_ for _ in ()).throw(AssertionError("sleep forbidden")))

    # Non-waiting caller immediately receives busy=True with holder metadata.
    with vault.run_lock(cat, False, "15m") as first:
        assert first["busy"] is False
        with vault.run_lock(cat, False, "library") as second:
            assert second["busy"] is True
            assert second["holder"]["tier"] == "15m"

    # Waiting caller blocks in kernel LOCK_EX until holder releases, with zero sleep calls.
    held = threading.Event()
    release = threading.Event()

    def holder() -> None:
        with vault.run_lock(cat, False, "15m"):
            held.set()
            release.wait(10)

    t = threading.Thread(target=holder, daemon=True)
    t.start()
    assert held.wait(10)
    threading.Timer(0.15, release.set).start()
    with vault.run_lock(cat, True, "verify") as waited:
        assert waited["busy"] is False
    release.set()
    t.join(10)

    # _port_open calls socket.create_connection without timeout= and preserves ECONNREFUSED -> False.
    seen_kwargs: list[dict] = []

    def fake_create_connection(addr, **kwargs):
        seen_kwargs.append(kwargs)
        raise ConnectionRefusedError("refused")

    monkeypatch.setattr(socket, "create_connection", fake_create_connection)
    assert vault._port_open(19998) is False
    assert seen_kwargs == [{}]
