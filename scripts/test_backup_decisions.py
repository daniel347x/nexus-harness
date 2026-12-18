"""Real-ext4 & real-SQLite tests for scripts/backup/decisions.py (MasterSpec [ap:K22O85] §5.1, §5.5–§5.7, §5.9, §6.5)."""
from __future__ import annotations

import ast
import fcntl
import json
import os
import shutil
import socket
import sqlite3
import stat
import subprocess
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from backup import catalog as bc
from backup import decisions as bd

REPO_ROOT = Path(__file__).resolve().parent.parent
REAL_CONFIG_PATH = REPO_ROOT / "config" / "backup.json"


def _make_env(tmp_path: Path) -> tuple[bc.Catalog, Path, Path]:
    home = tmp_path / "home"
    local_root = tmp_path / "vault-local"
    library_root = tmp_path / "vault-library"
    state_dir = tmp_path / "state"
    dec_dir = tmp_path / "decisions"
    for p in (home, local_root, library_root, state_dir):
        p.mkdir(parents=True, exist_ok=True)
    # Mark local_root so receipt mirroring can be tested on a real marked vault.
    (local_root / bd.MARKER_FILE).write_text(json.dumps({"id": "oc-backup:local"}), encoding="utf-8")

    raw = json.loads(REAL_CONFIG_PATH.read_text(encoding="utf-8"))
    raw["home"] = str(home)
    raw["local_root"] = str(local_root)
    raw["library_root"] = str(library_root)
    raw["state_dir"] = str(state_dir)
    raw["decisions_dir"] = str(dec_dir)
    cfg_path = tmp_path / "backup.json"
    cfg_path.write_text(json.dumps(raw, indent=2), encoding="utf-8")
    cat = bc.load_catalog(cfg_path, decisions_dir=dec_dir)
    return cat, home, dec_dir


def _make_wal_sqlite(db_path: Path, rows: int = 10) -> None:
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(db_path)
    try:
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("CREATE TABLE t (id INTEGER PRIMARY KEY, body TEXT)")
        conn.executemany("INSERT INTO t(body) VALUES (?)", [(f"row-{i}",) for i in range(rows)])
        conn.commit()
    finally:
        conn.close()


def _make_hot_journal_sqlite(db_path: Path) -> Path:
    """Create a real SQLite DB with an active rollback -journal left behind by a killed writer."""
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(db_path)
    conn.execute("PRAGMA journal_mode=DELETE")
    conn.execute("CREATE TABLE items (id INTEGER PRIMARY KEY, val TEXT)")
    conn.execute("INSERT INTO items(val) VALUES ('initial')")
    conn.commit()
    conn.close()

    # Spawn a subprocess that begins an uncommitted EXCLUSIVE write (creating real -journal) and gets SIGKILLed.
    script = (
        "import os, signal, sqlite3, sys; "
        "c = sqlite3.connect(sys.argv[1], isolation_level=None); "
        "c.execute('PRAGMA journal_mode=DELETE'); "
        "c.execute('PRAGMA locking_mode=EXCLUSIVE'); "
        "c.execute('BEGIN EXCLUSIVE'); "
        "c.execute(\"INSERT INTO items(val) VALUES ('uncommitted-' || hex(randomblob(2048)))\"); "
        "os.kill(os.getpid(), signal.SIGKILL)"
    )
    subprocess.run([sys.executable, "-c", script, str(db_path)], check=False)
    journal = db_path.with_name(db_path.name + "-journal")
    assert journal.is_file() and journal.stat().st_size > 0
    return journal


# ---------------------------------------------------------------- pure stdlib & env seam

def test_decisions_module_uses_pure_python_stdlib_only():
    src = (REPO_ROOT / "scripts" / "backup" / "decisions.py").read_text(encoding="utf-8")
    tree = ast.parse(src)
    allowed = set(sys.stdlib_module_names) | {"__future__"}
    # W7 adds the project's own pure-stdlib H19 codecs and OS/NEXUS adapters (each imports only the
    # standard library itself); the isolated `-I` runtime import below still proves no site-packages need.
    allowed |= {"anchor_ids", "memory", "manager_session_ids", "adapters"}
    imported: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                imported.add(alias.name.split(".")[0])
        elif isinstance(node, ast.ImportFrom):
            if node.level == 0 and node.module:
                imported.add(node.module.split(".")[0])
            # Relative imports allowed ONLY inside `if TYPE_CHECKING:` (checked below).
    non_stdlib = imported - allowed
    assert not non_stdlib, f"Non-stdlib imports in decisions.py: {non_stdlib}"

    # Verify runtime import works in isolated stdlib-only Python (-I, no site-packages).
    env = dict(os.environ)
    env.pop("PYTHONPATH", None)
    proc = subprocess.run(
        [
            sys.executable,
            "-I",
            "-c",
            f"import sys; sys.path.insert(0, {str(REPO_ROOT / 'scripts')!r}); "
            "from backup import decisions; assert hasattr(decisions, 'verify_and_admit_for_guard')",
        ],
        capture_output=True,
        text=True,
        env=env,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr


def test_absent_decisions_dir_and_env_override(tmp_path, monkeypatch):
    missing = tmp_path / "does-not-exist"
    assert not hasattr(bd, "DECISIONS_DIR_ENV")
    monkeypatch.setenv("OC_BACKUP_DECISIONS_DIR", str(missing))
    assert bd.resolve_decisions_dir() != missing
    assert bd.resolve_decisions_dir(missing) == missing
    active = bd.load_active(missing)
    assert active.decisions == ()
    assert active.delete_paths == frozenset()
    assert bd.list_delete_receipts(missing) == []


# ---------------------------------------------------------------- guards, bidirectional containment, expires_at

def test_create_decision_defaults_expires_at_null_and_enforces_permissions(tmp_path):
    cat, home, dec_dir = _make_env(tmp_path)
    target = home / ".config" / "google-chrome-for-testing-headless" / "scoped_dir1"
    target.mkdir(parents=True)
    (target / "file.txt").write_text("hello", encoding="utf-8")

    rec = bd.create_decision(
        bd.DecisionRequest(
            action="delete",
            paths=[str(target)],
            by_role="dan",
            by_ref="[ap:3JKKW6]",
            reason="Leftover killed headless Chrome profile.",
        ),
        cat,
        decisions_dir=dec_dir,
    )
    assert rec.schema_version == 1
    assert rec.state == "active"
    assert rec.expires_at is None
    assert bd.DECISION_ID_RE.fullmatch(rec.decision_id)
    assert rec.targets[0].admitted_at is None
    assert rec.targets[0].consumed_at is None

    # Verify raw JSON on disk carries `"expires_at": null` and 0700/0600 permissions.
    active_file = dec_dir / "active" / f"{rec.decision_id}.json"
    raw = json.loads(active_file.read_text(encoding="utf-8"))
    assert "expires_at" in raw and raw["expires_at"] is None
    assert stat.S_IMODE(dec_dir.stat().st_mode) == 0o700
    assert stat.S_IMODE(active_file.stat().st_mode) == 0o600

    # Tampered decision_sha256 is rejected by load_active and claim_for_vault.
    raw["reason"] = "tampered"
    active_file.write_text(json.dumps(raw), encoding="utf-8")
    loaded = bd.load_active(dec_dir)
    assert loaded.decisions == ()
    assert f"{rec.decision_id}.json" in loaded.corrupt_files
    with pytest.raises(bd.GuardError):
        bd.claim_for_vault(rec.decision_id, decisions_dir=dec_dir)


def test_create_decision_refuses_bad_roles_refs_relative_globs_danger_managed_and_vaults(tmp_path):
    cat, home, dec_dir = _make_env(tmp_path)
    good = home / ".config" / "chrome-junk"
    good.mkdir(parents=True)
    (good / "a.txt").write_text("x", encoding="utf-8")

    # Role / ref / reason checks.
    with pytest.raises(bd.GuardError):
        bd.create_decision(
            bd.DecisionRequest("delete", [str(good)], "unknown-role", "[ap:000001]", "reason"),
            cat,
            dec_dir,
        )
    with pytest.raises(bd.GuardError):
        bd.create_decision(
            bd.DecisionRequest("delete", [str(good)], "dan", "   ", "reason"),
            cat,
            dec_dir,
        )
    with pytest.raises(bd.GuardError):
        bd.create_decision(
            bd.DecisionRequest("delete", [str(good)], "manager", "[ap:000001]", ""),
            cat,
            dec_dir,
        )

    # Relative paths, globs, parent traversal.
    for bad in ("relative/dir", "./dir", f"{home}/.config/chrome*", f"{home}/.config/a?b", f"{home}/.config/[a]", f"{home}/.config/a/../b"):
        with pytest.raises(bd.GuardError):
            bd.create_decision(
                bd.DecisionRequest("delete", [bad], "dan", "[ap:000001]", "test"),
                cat,
                dec_dir,
            )

    # danger_hit protected roots.
    for dpath in (
        "/",
        str(home),
        str(home / ".config"),
        str(home / ".local"),
        str(home / ".claude"),
        "/home",
        "/mnt",
        "/mnt/e",
        "/mnt/wsl",
        "/mnt/wslg",
    ):
        with pytest.raises(bd.GuardError):
            bd.create_decision(
                bd.DecisionRequest("delete", [dpath], "dan", "[ap:000001]", "test"),
                cat,
                dec_dir,
            )

    # P4 N1.5 MANAGED roots — exact bidirectional containment (self, child, AND ancestor!) + purge hint.
    managed_cases = [
        home / ".gemini" / "antigravity-cli",
        home / ".gemini" / "antigravity-cli" / "brain" / "sess-1",
        home / ".gemini",  # ancestor containing MANAGED root!
        home / ".local" / "state" / "opencode-companion" / "claude-headless",
        home / ".local" / "state" / "opencode-companion" / "claude-headless" / "run-1",
        home / ".local" / "state" / "opencode-companion",  # ancestor containing MANAGED root!
        home / ".local" / "state",  # ancestor containing MANAGED root!
    ]
    for mpath in managed_cases:
        mpath.mkdir(parents=True, exist_ok=True)
        with pytest.raises(bd.GuardError) as exc_info:
            bd.create_decision(
                bd.DecisionRequest("delete", [str(mpath)], "dan", "[ap:000001]", "test"),
                cat,
                dec_dir,
            )
        msg = str(exc_info.value)
        assert "oc.sh history purge --key K [--apply]" in msg
        assert msg.endswith("; use: oc.sh history purge --key K [--apply]")
        assert "history prune" not in msg

    # Configured Backup Vault / state / decisions roots — exact bidirectional containment.
    (cat.local_root / "snapshots" / "s1").mkdir(parents=True, exist_ok=True)
    (cat.library_root / "daily" / "d1").mkdir(parents=True, exist_ok=True)
    (cat.state_dir / "stage").mkdir(parents=True, exist_ok=True)
    dec_dir.mkdir(parents=True, exist_ok=True)
    vault_cases = [
        cat.local_root,
        cat.local_root / "snapshots" / "s1",
        cat.library_root,
        cat.library_root / "daily" / "d1",
        cat.state_dir,
        cat.state_dir / "stage",
        dec_dir,
        tmp_path,  # ancestor containing local_root / library_root / state_dir / decisions_dir!
    ]
    for vpath in vault_cases:
        with pytest.raises(bd.GuardError):
            bd.create_decision(
                bd.DecisionRequest("delete", [str(vpath)], "dan", "[ap:000001]", "test"),
                cat,
                dec_dir,
            )


def test_canonicalize_resolves_parent_symlink_without_following_top_level_symlink(tmp_path):
    cat, home, dec_dir = _make_env(tmp_path)
    real_parent = home / ".config" / "real-dir"
    real_parent.mkdir(parents=True)
    secret = home / ".config" / "keep-me.txt"
    secret.write_text("precious", encoding="utf-8")

    # Top-level symlink inside real_parent pointing to secret.
    top_link = real_parent / "link-to-secret"
    top_link.symlink_to(secret)
    # Parent symlink pointing to real_parent.
    parent_link = home / ".config" / "alias-dir"
    parent_link.symlink_to(real_parent)

    canon = bd.canonicalize_path(str(parent_link / "link-to-secret"), home=home)
    assert canon == str(real_parent / "link-to-secret")

    rec = bd.create_decision(
        bd.DecisionRequest("delete", [str(parent_link / "link-to-secret")], "manager", "[ap:000001]", "remove symlink"),
        cat,
        dec_dir,
    )
    assert rec.targets[0].canonical_path == str(real_parent / "link-to-secret")
    assert rec.targets[0].entry_type == "symlink"
    assert rec.targets[0].witness is not None
    assert rec.targets[0].witness.entry_type == "symlink"
    assert rec.targets[0].witness.st_ino == os.lstat(top_link).st_ino
    assert rec.targets[0].witness.st_ino != os.lstat(secret).st_ino


# ---------------------------------------------------------------- real-SQLite -shm & hot journal witnesses

def test_witness_is_shm_and_dir_mtime_immune_but_catches_real_mutations(tmp_path):
    cat, home, dec_dir = _make_env(tmp_path)
    prof = home / ".config" / "chrome-headless" / "scoped_dirA"
    db_path = prof / "Default" / "Reporting and NEL"
    _make_wal_sqlite(db_path, rows=20)
    # Also create a second real SQLite DB with a live hot rollback journal (-journal).
    hot_db = prof / "Default" / "HotJournalDB"
    hot_journal = _make_hot_journal_sqlite(hot_db)

    rec = bd.create_decision(
        bd.DecisionRequest("delete", [str(prof)], "dan", "[ap:3JKKW6]", "Remove killed Chrome profile."),
        cat,
        dec_dir,
    )
    target = rec.targets[0]
    assert target.witness is not None
    assert target.witness.file_count >= 3  # WAL db + hot db + hot -journal

    # Read-only SQLite open (creates/touches -shm) + explicit future mtime & growth on -shm + dir mtime bump.
    ro = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    try:
        ro.execute("SELECT count(*) FROM t").fetchall()
    finally:
        ro.close()

    shm_path = db_path.with_name(db_path.name + "-shm")
    shm_path.write_bytes(b"\x00" * 32768)
    future_ns = time.time_ns() + 60_000_000_000
    os.utime(shm_path, ns=(future_ns, future_ns))
    os.utime(db_path.parent, ns=(future_ns, future_ns))
    os.utime(prof, ns=(future_ns, future_ns))

    # Witness verification MUST still pass despite -shm / 0-byte -wal from mode=ro open and dir mtime bump!
    vr_ok = bd.verify_target(target, home=home, protected_roots=cat.protected_roots())
    assert vr_ok.ok is True, vr_ok
    assert vr_ok.post_state == "ok"

    # A REAL write to the WAL DB (non-empty -wal frames) MUST fail witness_changed!
    rw = sqlite3.connect(db_path)
    try:
        rw.execute("INSERT INTO t(body) VALUES ('mutated-row')")
        rw.commit()
    finally:
        rw.close()
    vr_wal_write = bd.verify_target(target, home=home, protected_roots=cat.protected_roots())
    assert vr_wal_write.ok is False
    assert vr_wal_write.post_state == "witness_changed"

    # Re-witness after WAL mutation, then verify mutating the hot -journal also trips witness_changed!
    rec_after = bd.create_decision(
        bd.DecisionRequest("delete", [str(prof)], "dan", "[ap:3JKKW6]", "Re-witness after WAL write."),
        cat,
        dec_dir,
    )
    os.utime(hot_journal, ns=(future_ns, future_ns))
    vr_mut = bd.verify_target(rec_after.targets[0], home=home, protected_roots=cat.protected_roots())
    assert vr_mut.ok is False
    assert vr_mut.post_state == "witness_changed"
    assert "max_data_mtime_ns" in vr_mut.changed_fields


def test_verify_target_catches_parent_symlink_swap_and_inode_replacement(tmp_path):
    cat, home, dec_dir = _make_env(tmp_path)
    parent = home / ".config" / "swap-parent"
    child = parent / "victim"
    child.mkdir(parents=True)
    (child / "data.txt").write_text("abc", encoding="utf-8")

    rec = bd.create_decision(
        bd.DecisionRequest("delete", [str(child)], "dan", "[ap:000001]", "test swap"),
        cat,
        dec_dir,
    )
    target = rec.targets[0]

    # Case 1: replace victim with a genuinely different directory inode at the same path
    # (allocate replacement before removing victim so ext4 cannot reuse the freed inode immediately).
    replacement = parent / "victim-new-inode"
    replacement.mkdir()
    (replacement / "data.txt").write_text("abc", encoding="utf-8")
    shutil.rmtree(child)
    replacement.rename(child)
    vr_ino = bd.verify_target(target, home=home)
    assert vr_ino.ok is False
    assert vr_ino.post_state == "witness_changed"
    assert "st_ino" in vr_ino.changed_fields

    # Re-create fresh decision on the new inode, then swap parent dir for a symlink.
    rec2 = bd.create_decision(
        bd.DecisionRequest("delete", [str(child)], "dan", "[ap:000001]", "test parent swap"),
        cat,
        dec_dir,
    )
    moved_parent = home / ".config" / "swap-parent-real"
    parent.rename(moved_parent)
    parent.symlink_to(moved_parent)
    vr_swap = bd.verify_target(rec2.targets[0], home=home)
    assert vr_swap.ok is False
    assert vr_swap.post_state == "witness_changed"
    assert "parent_realpath" in vr_swap.changed_fields


# ---------------------------------------------------------------- real live holders (/proc/*/fd + SingletonLock)

def test_verify_target_detects_live_open_fd_and_singleton_lock_pid(tmp_path):
    cat, home, dec_dir = _make_env(tmp_path)
    prof = home / ".config" / "chrome-live" / "scoped_dirLive"
    prof.mkdir(parents=True)
    held_file = prof / "lock.dat"
    held_file.write_text("busy", encoding="utf-8")

    rec = bd.create_decision(
        bd.DecisionRequest("delete", [str(prof)], "dan", "[ap:000001]", "test live fd"),
        cat,
        dec_dir,
    )
    target = rec.targets[0]

    # Spawn a real child holding held_file open.
    proc = subprocess.Popen(
        [sys.executable, "-c", "import sys, time; f=open(sys.argv[1], 'rb'); print('READY', flush=True); time.sleep(60)", str(held_file)],
        stdout=subprocess.PIPE,
        text=True,
    )
    try:
        assert proc.stdout is not None and proc.stdout.readline().strip() == "READY"
        vr_held = bd.verify_target(target, home=home)
        assert vr_held.ok is False
        assert vr_held.post_state == "held_in_use"
        assert vr_held.holder_evidence is not None
        assert proc.pid in vr_held.holder_evidence.open_fd_pids
        assert str(proc.pid) in (vr_held.reason or "")
    finally:
        proc.terminate()
        proc.wait(timeout=5)

    # Once the holder exits, verify_target passes.
    vr_clear = bd.verify_target(target, home=home)
    assert vr_clear.ok is True

    # Now test Chromium SingletonLock with a live PID vs dead PID vs mutated PID.
    prof2 = home / ".config" / "chrome-live" / "scoped_dirLock"
    prof2.mkdir(parents=True)
    (prof2 / "data.txt").write_text("abc", encoding="utf-8")
    sleeper = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
    lock_link = prof2 / "SingletonLock"
    try:
        lock_link.symlink_to(f"{socket.gethostname()}-{sleeper.pid}")
        rec2 = bd.create_decision(
            bd.DecisionRequest("delete", [str(prof2)], "dan", "[ap:000001]", "test singleton lock"),
            cat,
            dec_dir,
        )
        assert rec2.targets[0].witness is not None
        assert rec2.targets[0].witness.singleton_lock_target == f"{socket.gethostname()}-{sleeper.pid}"

        vr_live_lock = bd.verify_target(rec2.targets[0], home=home)
        assert vr_live_lock.ok is False
        assert vr_live_lock.post_state == "held_in_use"
        assert vr_live_lock.holder_evidence is not None
        assert any(ls["pid"] == sleeper.pid and ls["pid_alive"] is True for ls in vr_live_lock.holder_evidence.lock_symlinks)
    finally:
        sleeper.terminate()
        sleeper.wait(timeout=5)

    # After sleeper dies, the exact witnessed dead SingletonLock passes!
    vr_dead_lock = bd.verify_target(rec2.targets[0], home=home)
    assert vr_dead_lock.ok is True
    assert vr_dead_lock.holder_evidence is not None
    assert vr_dead_lock.holder_evidence.active_in_use is False

    # If a restarted Chrome replaced SingletonLock with a different PID (even dead), witness_changed catches it!
    lock_link.unlink()
    lock_link.symlink_to(f"{socket.gethostname()}-999999")
    vr_stolen = bd.verify_target(rec2.targets[0], home=home)
    assert vr_stolen.ok is False
    assert vr_stolen.post_state == "witness_changed"
    assert "singleton_lock_target" in vr_stolen.changed_fields


# ---------------------------------------------------------------- lock boundary (<1ms CAS only)

def test_decisions_lock_never_held_during_proc_scan_or_witness_walk(tmp_path, monkeypatch):
    cat, home, dec_dir = _make_env(tmp_path)
    target = home / ".config" / "opencode-companion" / "lock-check-dir"
    target.mkdir(parents=True)
    (target / "f1.txt").write_text("hello", encoding="utf-8")

    # Pre-create lock file so probe can always test flock non-blocking.
    bd._ensure_store_dirs(dec_dir)
    lock_file = dec_dir / "decisions.lock"
    lock_file.touch()

    probe_calls: list[str] = []

    def assert_lock_free(label: str) -> None:
        fd = os.open(lock_file, os.O_RDWR)
        try:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                pytest.fail(f"decisions.lock was illegally held during {label}!")
            finally:
                fcntl.flock(fd, fcntl.LOCK_UN)
        finally:
            os.close(fd)
        probe_calls.append(label)

    from adapters import os_probes

    orig_scan = os_probes.scan_proc_fds
    orig_witness = bd.capture_witness

    def wrapped_scan(paths, **kwargs):
        assert_lock_free("scan_proc_fds")
        return orig_scan(paths, **kwargs)

    def wrapped_witness(path: str) -> bd.Witness:
        assert_lock_free("capture_witness")
        return orig_witness(path)

    monkeypatch.setattr(os_probes, "scan_proc_fds", wrapped_scan)
    monkeypatch.setattr(bd, "capture_witness", wrapped_witness)

    rec = bd.create_decision(
        bd.DecisionRequest("delete", [str(target)], "dan", "[ap:000001]", "lock boundary test"),
        cat,
        dec_dir,
    )
    admit = bd.verify_and_admit_for_guard([str(target)], {"home": str(home), "catalog": cat}, dec_dir)
    assert admit.ok is True
    bd.consume_shrink_credits("A", "2020-01-01T00:00:00Z", "snap-lock", dec_dir, cat=cat)
    assert "scan_proc_fds" in probe_calls
    assert probe_calls.count("capture_witness") >= 3


# ---------------------------------------------------------------- pure boolean mutual exclusion & D24 retries

def test_pure_boolean_vault_shell_mutual_exclusion_and_takeover_shell(tmp_path):
    cat, home, dec_dir = _make_env(tmp_path)
    t1 = home / ".config" / "junk-one"
    t2 = home / ".config" / "junk-two"
    for p in (t1, t2):
        p.mkdir(parents=True)
        (p / "x.txt").write_text("data", encoding="utf-8")

    rec = bd.create_decision(
        bd.DecisionRequest("delete", [str(t1), str(t2)], "manager", "[ap:3JKKW6]", "mutual exclusion test"),
        cat,
        dec_dir,
    )

    # Shadow mode (dry_run=True) does NOT stamp admitted_at and writes zero receipts.
    shadow = bd.verify_and_admit_for_guard([str(t1)], {"home": str(home)}, dec_dir, dry_run=True)
    assert shadow.ok is True
    assert shadow.outcome == "would_allow_by_decision"
    assert shadow.receipt_ids == ()
    assert bd.load_active(dec_dir).decisions[0].targets[0].admitted_at is None

    # Enforce mode stamps admitted_at ONLY on t1 (keeps state='active', consumed_at=None).
    admit = bd.verify_and_admit_for_guard([str(t1)], {"home": str(home)}, dec_dir, dry_run=False)
    assert admit.ok is True
    assert admit.outcome == "allowed_by_decision"
    assert len(admit.receipt_ids) == 1

    # Backdate admitted_at by 10 days to prove ZERO wall-clock timer expiry!
    active_file = dec_dir / "active" / f"{rec.decision_id}.json"
    raw = json.loads(active_file.read_text(encoding="utf-8"))
    raw["targets"][0]["admitted_at"] = "2020-01-01T00:00:00Z"
    active_file.write_text(json.dumps(raw, indent=2), encoding="utf-8")

    # Default claim_for_vault(takeover_shell=False) skips t1 (shell_pending) and claims t2 ONLY!
    claimed = bd.claim_for_vault(rec.decision_id, dec_dir)
    assert claimed.claimed_paths == (str(t2),)
    assert claimed.shell_pending_paths == (str(t1),)
    assert claimed.state == "executing"

    # While state == "executing", verify_and_admit_for_guard MUST refuse immediately!
    refused_exec = bd.verify_and_admit_for_guard([str(t2)], {"home": str(home)}, dec_dir)
    assert refused_exec.ok is False
    assert refused_exec.outcome == "executing_in_vault"
    with pytest.raises(bd.GuardError):
        bd.cancel_decision(rec.decision_id, dec_dir)

    # Complete vault delete on t2 ONLY (partial progress: t1 stays unconsumed, state returns to 'active').
    now_iso = bd.utc_iso()
    receipt_t2 = bd.DeleteReceipt(
        schema_version=1,
        receipt_id="dr-20261209T101600Z-11112222",
        decision_id=rec.decision_id,
        decision_sha256=rec.decision_sha256,
        authorized_by=rec.authorized_by,
        executor="backup.vault",
        started_at=now_iso,
        finished_at=now_iso,
        targets=(
            bd.DeleteReceiptTarget(
                canonical_path=str(t2),
                witness=rec.targets[1].witness,
                removed_files=1,
                removed_dirs=1,
                removed_bytes=4,
                post_state="deleted",
                count_source="exact_walk",
            ),
            bd.DeleteReceiptTarget(
                canonical_path=str(t1),
                witness=rec.targets[0].witness,
                removed_files=0,
                removed_dirs=0,
                removed_bytes=0,
                post_state="admitted_to_shell_pending",
            ),
        ),
    )
    after_partial = bd.complete_vault_delete(rec.decision_id, receipt_t2, dec_dir)
    assert after_partial.state == "active"
    assert after_partial.targets[1].consumed_at == now_iso
    assert after_partial.targets[0].consumed_at is None
    assert active_file.is_file()

    # Now ONLY t1 remains (with admitted_at != None): claim_for_vault(takeover_shell=False) refuses to claim!
    skipped_all = bd.claim_for_vault(rec.decision_id, dec_dir, takeover_shell=False)
    assert skipped_all.claimed_paths == ()
    assert skipped_all.shell_pending_paths == (str(t1),)
    assert skipped_all.state == "active"  # Did NOT flip to executing!

    # Explicit takeover_shell=True claims t1 cleanly!
    taken = bd.claim_for_vault(rec.decision_id, dec_dir, takeover_shell=True)
    assert taken.claimed_paths == (str(t1),)
    assert taken.shell_pending_paths == ()
    assert taken.state == "executing"

    # Completing t1 moves the decision atomically active/ -> consumed/.
    receipt_t1 = bd.DeleteReceipt(
        schema_version=1,
        receipt_id="dr-20261209T101700Z-33334444",
        decision_id=rec.decision_id,
        decision_sha256=rec.decision_sha256,
        authorized_by=rec.authorized_by,
        executor="backup.vault",
        started_at=now_iso,
        finished_at=now_iso,
        targets=(
            bd.DeleteReceiptTarget(
                canonical_path=str(t1),
                witness=rec.targets[0].witness,
                removed_files=1,
                removed_dirs=1,
                removed_bytes=4,
                post_state="deleted",
                count_source="exact_walk",
            ),
        ),
    )
    done = bd.complete_vault_delete(rec.decision_id, receipt_t1, dec_dir)
    assert done.state == "consumed"
    assert not active_file.exists()
    assert (dec_dir / "consumed" / f"{rec.decision_id}.json").is_file()


def test_shell_retry_after_partial_unlink_and_reconcile_on_inode_replacement(tmp_path):
    cat, home, dec_dir = _make_env(tmp_path)
    target = home / ".config" / "opencode-companion" / "stale-dir"
    target.mkdir(parents=True)
    for i in range(4):
        (target / f"f{i}.txt").write_text("x" * 100, encoding="utf-8")
    (target / "SingletonLock").symlink_to(f"{socket.gethostname()}-999991")

    rec = bd.create_decision(
        bd.DecisionRequest("delete", [str(target)], "dan", "[ap:OJIWMN]", "D24 retry proof"),
        cat,
        dec_dir,
    )

    # First guard admission stamps admitted_at.
    r1 = bd.verify_and_admit_for_guard([str(target)], {"home": str(home), "catalog": cat}, dec_dir)
    assert r1.ok is True
    assert r1.outcome == "allowed_by_decision"

    # Simulate killed shell rm that unlinked 2 files + SingletonLock (bumping dir mtime!), leaving same dir inode.
    (target / "f0.txt").unlink()
    (target / "f1.txt").unlink()
    (target / "SingletonLock").unlink()

    # reconcile_admitted must NOT consume yet because approved inode is still present!
    assert bd.reconcile_admitted(cat, dec_dir) == []
    assert (dec_dir / "active" / f"{rec.decision_id}.json").is_file()

    # Retry on same partially-unlinked inode MUST be admitted cleanly (D24)!
    r2 = bd.verify_and_admit_for_guard([str(target)], {"home": str(home), "catalog": cat}, dec_dir)
    assert r2.ok is True
    assert r2.outcome == "allowed_by_decision"

    # Adding a brand-new newer file during retry MUST be refused (witness_changed)!
    extra = target / "brand_new.txt"
    extra.write_text("new", encoding="utf-8")
    future_ns = time.time_ns() + 10_000_000_000
    os.utime(extra, ns=(future_ns, future_ns))
    r_mut = bd.verify_and_admit_for_guard([str(target)], {"home": str(home), "catalog": cat}, dec_dir)
    assert r_mut.ok is False
    assert r_mut.outcome == "refused_decision_mismatch"
    assert r_mut.post_state == "witness_changed"
    extra.unlink()

    # Now finish deleting the directory and recreate a genuinely DIFFERENT directory inode at the same path
    # (allocate replacement before removing target so ext4 does not immediately reuse the freed inode).
    replacement = target.with_name("stale-dir-recreated")
    replacement.mkdir()
    (replacement / "fresh.txt").write_text("new object", encoding="utf-8")
    shutil.rmtree(target)
    replacement.rename(target)

    # Guard re-entry reconciles the old decision to consumed/ AND refuses the new unapproved object!
    r3 = bd.verify_and_admit_for_guard([str(target)], {"home": str(home), "catalog": cat}, dec_dir)
    assert r3.ok is False
    assert r3.outcome == "default"
    assert len(r3.reconciled_receipts) == 1
    assert r3.reconciled_receipts[0].targets[0].post_state == "deleted_by_shell"
    assert r3.reconciled_receipts[0].targets[0].count_source == "witnessed_on_reconcile"
    assert not (dec_dir / "active" / f"{rec.decision_id}.json").exists()
    assert (dec_dir / "consumed" / f"{rec.decision_id}.json").is_file()

    # Mirrored receipt landed in local_root/receipts/deletes/ and strict shrink credit recorded for Group A!
    mirrored = cat.local_root / "receipts" / "deletes" / f"{r3.reconciled_receipts[0].receipt_id}.json"
    assert mirrored.is_file()
    delta = bd.consume_shrink_credits("A", "2020-01-01T00:00:00Z", "snap-reconciled", dec_dir, cat=cat)
    assert delta.removed_files == rec.targets[0].witness.file_count
    assert delta.removed_bytes == rec.targets[0].witness.size_bytes
    assert ".config/opencode-companion" in delta.by_source


# ---------------------------------------------------------------- §5.5 shrink credits & monotonic high-water

def test_shrink_credit_monotonic_high_water_zero_double_count_and_false_rm_yields_zero(tmp_path):
    """Exact worked example from MasterSpec §5.5: witness=200 across Snap A(50) -> Snap B(50) -> Final C(100) = 200."""
    cat, home, dec_dir = _make_env(tmp_path)
    target = home / ".config" / "opencode-companion" / "bulk-stale"
    target.mkdir(parents=True)
    for i in range(200):
        (target / f"item-{i:03d}.dat").write_bytes(b"a" * 100)  # 200 files, 20,000 bytes

    rec = bd.create_decision(
        bd.DecisionRequest("delete", [str(target)], "dan", "[ap:3JKKW6]", "Bulk cleanup inside Group A."),
        cat,
        dec_dir,
    )
    assert rec.targets[0].witness is not None
    assert rec.targets[0].witness.file_count == 200
    assert rec.targets[0].witness.size_bytes == 20_000

    # Admit to shell (`false && rm`): all 200 files still on disk -> MUST yield 0 credit!
    admit = bd.verify_and_admit_for_guard([str(target)], {"home": str(home), "catalog": cat}, dec_dir)
    assert admit.ok is True
    delta_zero = bd.consume_shrink_credits("A", "2020-01-01T00:00:00Z", "snap-0", dec_dir, cat=cat)
    assert delta_zero.removed_files == 0
    assert delta_zero.removed_bytes == 0

    # Snap A: 50 files removed (150 remain on disk) -> delta_A = 50.
    for i in range(0, 50):
        (target / f"item-{i:03d}.dat").unlink()
    delta_a = bd.consume_shrink_credits("A", "2020-01-01T00:00:00Z", "snap-A", dec_dir, cat=cat)
    assert delta_a.removed_files == 50
    assert delta_a.removed_bytes == 5_000
    assert delta_a.apply_to_baseline(1000, 100_000) == (950, 95_000)

    # Snap B: 50 more files removed (100 remain on disk) -> delta_B = 100 - 50 = 50 (NOT 100!).
    for i in range(50, 100):
        (target / f"item-{i:03d}.dat").unlink()
    delta_b = bd.consume_shrink_credits("A", "2020-01-01T00:00:00Z", "snap-B", dec_dir, cat=cat)
    assert delta_b.removed_files == 50
    assert delta_b.removed_bytes == 5_000
    assert delta_b.apply_to_baseline(950, 95_000) == (900, 90_000)

    # Remaining 100 files deleted and reconciled -> finalized credit (200 files) recorded.
    shutil.rmtree(target)
    reconciled = bd.reconcile_admitted(cat, dec_dir)
    assert len(reconciled) == 1

    # Snap C: finalized credit -> delta_C = 200 - 100 = 100 (total 50 + 50 + 100 = 200!).
    delta_c = bd.consume_shrink_credits("A", "2020-01-01T00:00:00Z", "snap-C", dec_dir, cat=cat)
    assert delta_c.removed_files == 100
    assert delta_c.removed_bytes == 10_000
    assert delta_c.apply_to_baseline(900, 90_000) == (800, 80_000)
    assert len(delta_c.credit_ids) == 1

    # Snap D: already applied_in_snapshot='snap-C' -> delta_D = 0 (one-shot!).
    delta_d = bd.consume_shrink_credits("A", "2020-01-01T00:00:00Z", "snap-D", dec_dir, cat=cat)
    assert delta_d.removed_files == 0
    assert delta_d.removed_bytes == 0
    assert delta_a.removed_files + delta_b.removed_files + delta_c.removed_files + delta_d.removed_files == 200


def test_strict_shrink_credit_predicate_excludes_floor_only_unbacked_and_excluded_files(tmp_path):
    cat, home, dec_dir = _make_env(tmp_path)
    # 1. Strict Group A file -> matches ("A", ".config/opencode-companion").
    p_a = home / ".config" / "opencode-companion" / "sub" / "ok.json"
    p_a.parent.mkdir(parents=True)
    p_a.write_text("{}", encoding="utf-8")
    assert bd.matching_strict_sources(cat, str(p_a)) == [("A", ".config/opencode-companion")]

    # 2. Universal exclude (*.lock) inside Group A -> excluded (no credit).
    p_lock = home / ".config" / "opencode-companion" / "sub" / "busy.lock"
    p_lock.write_text("", encoding="utf-8")
    assert bd.matching_strict_sources(cat, str(p_lock)) == []

    # 3. Unbacked Chrome profile under ~/.config (outside Group A allowlist!) -> no credit.
    p_chrome = home / ".config" / "google-chrome-for-testing-headless" / "scoped_dir1"
    p_chrome.mkdir(parents=True)
    assert bd.matching_strict_sources(cat, str(p_chrome)) == []

    # 4. Group S (shrink_policy == "floor_only") -> no strict credit!
    p_s = home / ".local" / "state" / "opencode-companion" / "dictation" / "clip.wav"
    p_s.parent.mkdir(parents=True)
    p_s.write_bytes(b"wav")
    assert bd.matching_strict_sources(cat, str(p_s)) == []

    # 5. Dynamic allowlist into Group A IS covered by strict predicate!
    p_al = home / ".config" / "allowlisted-tool" / "cache-dir"
    p_al.mkdir(parents=True)
    bd.create_decision(
        bd.DecisionRequest("allowlist", [str(home / ".config" / "allowlisted-tool")], "dan", "[ap:000001]", "al", allowlist_group="A"),
        cat,
        dec_dir,
    )
    cat2 = bc.load_catalog(cat.config_path, decisions_dir=dec_dir)
    assert bd.matching_strict_sources(cat2, str(p_al)) == [("A", ".config/allowlisted-tool")]


def test_90_day_pruning_and_list_delete_receipts_ordering(tmp_path):
    cat, home, dec_dir = _make_env(tmp_path)
    bd._ensure_store_dirs(dec_dir)

    old_iso = bd.utc_iso(datetime.now(timezone.utc) - timedelta(days=95))
    fresh_iso = bd.utc_iso(datetime.now(timezone.utc) - timedelta(days=2))
    newest_iso = bd.utc_iso(datetime.now(timezone.utc) - timedelta(hours=1))

    # Seed old vs fresh consumed decisions.
    old_dec = dec_dir / "consumed" / "bd-20260101T000000Z-aaaa1111.json"
    fresh_dec = dec_dir / "consumed" / "bd-20261207T000000Z-bbbb2222.json"
    old_dec.write_text(json.dumps({"schema_version": 1, "created_at": old_iso, "targets": []}), encoding="utf-8")
    fresh_dec.write_text(json.dumps({"schema_version": 1, "created_at": fresh_iso, "targets": []}), encoding="utf-8")

    # Seed old, fresh, and newest receipts.
    auth = bd.AuthorizedBy("dan", "Dan", "[ap:000001]", None)
    for rid, ts in (
        ("dr-20260101T000000Z-00000001", old_iso),
        ("dr-20261207T000000Z-00000002", fresh_iso),
        ("dr-20261209T000000Z-00000003", newest_iso),
    ):
        r = bd.DeleteReceipt(1, rid, "bd-20261207T000000Z-bbbb2222", "0" * 64, auth, "backup.vault", ts, ts, ())
        bd.write_delete_receipt(r, dec_dir)

    # Seed old applied credit (pruned), old UNAPPLIED credit (kept!), and fresh applied credit (kept!).
    bd.record_shrink_credit(
        bd.ShrinkCredit("sc-20260101T000000Z-11111111", "bd-old", "A", ".config/opencode", "/x/1", 5, 50, old_iso, "snap-old"),
        dec_dir,
    )
    bd.record_shrink_credit(
        bd.ShrinkCredit("sc-20260101T000000Z-22222222", "bd-old-unapplied", "A", ".config/opencode", "/x/2", 5, 50, old_iso, None),
        dec_dir,
    )
    bd.record_shrink_credit(
        bd.ShrinkCredit("sc-20261207T000000Z-33333333", "bd-fresh", "A", ".config/opencode", "/x/3", 5, 50, fresh_iso, "snap-fresh"),
        dec_dir,
    )

    # Trigger write-path pruning via create_decision on a valid target.
    p = home / ".config" / "prune-trigger"
    p.mkdir(parents=True)
    (p / "a").write_text("1", encoding="utf-8")
    bd.create_decision(bd.DecisionRequest("delete", [str(p)], "dan", "[ap:000001]", "trigger prune"), cat, dec_dir)

    assert not old_dec.exists()
    assert fresh_dec.is_file()
    receipts = bd.list_delete_receipts(dec_dir, limit=10)
    assert [r.receipt_id for r in receipts] == [
        "dr-20261209T000000Z-00000003",
        "dr-20261207T000000Z-00000002",
    ]
    assert len(bd.list_delete_receipts(dec_dir, limit=1)) == 1

    sc_data = json.loads((dec_dir / "shrink-credits.json").read_text(encoding="utf-8"))
    remaining_ids = {row["credit_id"] for row in sc_data["credits"]}
    assert "sc-20260101T000000Z-11111111" not in remaining_ids  # old applied pruned
    assert "sc-20260101T000000Z-22222222" in remaining_ids      # old unapplied preserved!
    assert "sc-20261207T000000Z-33333333" in remaining_ids      # fresh applied preserved!


# ---------------------------------------------------------------- WO1: multi-pass cumulative shrink credits

def test_cumulative_pass2_credit_is_kept_and_preview_never_double_counts(tmp_path):
    """Pass 1 partial credit + Pass 2 higher cumulative credit = the witness exactly once, even in commit=False preview."""
    _cat, home, dec_dir = _make_env(tmp_path)
    target = str(home / ".config" / "opencode-companion" / "two-pass-tree")
    decision_id = "bd-20261209T101500Z-abcdef12"
    stamp = bd.utc_iso()

    def credit(cid: str, files: int, data: int) -> bd.ShrinkCredit:
        return bd.ShrinkCredit(cid, decision_id, "A", ".config/opencode-companion", target, files, data, stamp, None)

    bd.record_shrink_credit(credit("sc-20261209T101501Z-11111111", 2, 200), dec_dir)  # Pass 1 partial
    bd.record_shrink_credit(credit("sc-20261209T101502Z-22222222", 5, 500), dec_dir)  # Pass 2 cumulative
    # A non-increasing repeat (lower than the recorded max) and an exact duplicate id must never be stored again.
    bd.record_shrink_credit(credit("sc-20261209T101503Z-33333333", 3, 300), dec_dir)
    bd.record_shrink_credit(credit("sc-20261209T101502Z-22222222", 9, 900), dec_dir)
    rows = json.loads((dec_dir / "shrink-credits.json").read_text(encoding="utf-8"))["credits"]
    assert [row["credit_id"] for row in rows] == ["sc-20261209T101501Z-11111111", "sc-20261209T101502Z-22222222"]

    # The preview pass (commit=False) runs with hw_map unmutated; local high-water must still yield 5 once.
    preview1 = bd.consume_shrink_credits("A", "1970-01-01T00:00:00Z", "snap-preview-1", dec_dir, cat=_cat, commit=False)
    preview2 = bd.consume_shrink_credits("A", "1970-01-01T00:00:00Z", "snap-preview-2", dec_dir, cat=_cat, commit=False)
    for preview in (preview1, preview2):
        assert (preview.removed_files, preview.removed_bytes) == (5, 500)
        assert len(preview.credit_ids) == 2  # both contributing rows named, never the dropped repeats

    committed = bd.consume_shrink_credits("A", "1970-01-01T00:00:00Z", "snap-real", dec_dir, cat=_cat, commit=True)
    assert (committed.removed_files, committed.removed_bytes) == (5, 500)
    after = bd.consume_shrink_credits("A", "1970-01-01T00:00:00Z", "snap-after", dec_dir, cat=_cat, commit=True)
    assert (after.removed_files, after.removed_bytes) == (0, 0)
    data = json.loads((dec_dir / "shrink-credits.json").read_text(encoding="utf-8"))
    hw = data["high_water"][bd._hw_key(decision_id, target, "A", ".config/opencode-companion")]
    assert (hw["cumulative_credited_files"], hw["cumulative_credited_bytes"]) == (5, 500)
    assert {row["credit_id"]: row["applied_in_snapshot"] for row in data["credits"]} == {
        "sc-20261209T101501Z-11111111": "snap-real",
        "sc-20261209T101502Z-22222222": "snap-real",
    }


def test_pass_two_remainder_applies_only_when_pass_one_credit_was_already_applied(tmp_path):
    """An applied Pass 1 credit stays in history; Pass 2's higher cumulative credit contributes only the remainder."""
    _cat, _home, dec_dir = _make_env(tmp_path)
    target = "/home/x/.config/opencode-companion/three-pass-tree"
    decision_id = "bd-20261209T102000Z-abcdef34"
    stamp = bd.utc_iso()

    def credit(cid: str, files: int, data: int) -> bd.ShrinkCredit:
        return bd.ShrinkCredit(cid, decision_id, "A", ".config/opencode-companion", target, files, data, stamp, None)

    bd.record_shrink_credit(credit("sc-20261209T102001Z-aaaa0001", 2, 200), dec_dir)
    first = bd.consume_shrink_credits("A", "1970-01-01T00:00:00Z", "snap-one", dec_dir, cat=_cat, commit=True)
    assert (first.removed_files, first.removed_bytes) == (2, 200)

    bd.record_shrink_credit(credit("sc-20261209T102002Z-bbbb0002", 5, 500), dec_dir)
    preview = bd.consume_shrink_credits("A", "1970-01-01T00:00:00Z", "snap-two-preview", dec_dir, cat=_cat, commit=False)
    assert (preview.removed_files, preview.removed_bytes) == (3, 300)
    second = bd.consume_shrink_credits("A", "1970-01-01T00:00:00Z", "snap-two", dec_dir, cat=_cat, commit=True)
    assert (second.removed_files, second.removed_bytes) == (3, 300)
    third = bd.consume_shrink_credits("A", "1970-01-01T00:00:00Z", "snap-three", dec_dir, cat=_cat)
    assert (third.removed_files, third.removed_bytes) == (0, 0)


def test_vault_partial_fields_are_optional_and_never_change_the_decision_sha256(tmp_path):
    """A resumed record carrying caught vault progress still verifies its original checksum and claims cleanly."""
    cat, home, dec_dir = _make_env(tmp_path)
    target = home / ".config" / "opencode-companion" / "sha-stable"
    target.mkdir(parents=True)
    (target / "x.txt").write_text("x", encoding="utf-8")
    rec = bd.create_decision(
        bd.DecisionRequest("delete", [str(target)], "dan", "[ap:000001]", "sha stability"), cat, dec_dir
    )
    active_file = dec_dir / "active" / f"{rec.decision_id}.json"
    raw = json.loads(active_file.read_text(encoding="utf-8"))
    assert "vault_partial" not in raw["targets"][0]  # omitted at zero: existing records stay compatible
    raw["targets"][0]["vault_partial"] = {"files": 7, "dirs": 2, "bytes": 700, "error": "PermissionError: nope"}
    active_file.write_text(json.dumps(raw), encoding="utf-8")

    live = bd.DecisionRecord.from_dict(json.loads(active_file.read_text(encoding="utf-8")))
    assert bd._verify_decision_sha256(live) is True
    assert (live.targets[0].vault_partial_files, live.targets[0].vault_partial_dirs, live.targets[0].vault_partial_bytes) == (7, 2, 700)
    claimed = bd.claim_for_vault(rec.decision_id, dec_dir)
    assert claimed.claimed_paths == (str(target),)
    # claim_for_vault round-trips the partial progress unchanged into the executing record.
    executing = json.loads(active_file.read_text(encoding="utf-8"))
    assert executing["targets"][0]["vault_partial"]["files"] == 7


# ---------------------------------------------------------------- WO-1: I-3 session identity & null actor fact


def test_detect_session_uses_i3_identity_and_never_swallows_refusal(monkeypatch):
    """WO-1: _detect_session reads strictly from engine.identity.session_identity() with zero room.me() or swallow."""
    from engine.identity import SESSION_ENV_VARS, IdentityRefused

    for var in SESSION_ENV_VARS:
        monkeypatch.delenv(var, raising=False)

    # Absent I-3 env vars raise IdentityRefused("no_identity") instead of silently returning None.
    with pytest.raises(IdentityRefused) as no_id:
        bd._detect_session()
    assert no_id.value.code == "no_identity"

    # Single I-3 env var returns exact session ID.
    monkeypatch.setenv("AGY_CONTEXT_EXECUTION_ID", "agy-wo1-exact-123")
    assert bd._detect_session() == "agy-wo1-exact-123"

    # Multiple I-3 env vars raise IdentityRefused("several_identities").
    monkeypatch.setenv("CC_CONTEXT_EXECUTION_ID", "cc-wo1-other-456")
    with pytest.raises(IdentityRefused) as multi_id:
        bd._detect_session()
    assert multi_id.value.code == "several_identities"


def test_create_decision_records_i3_session_refusals_and_null_actor(tmp_path, monkeypatch):
    """WO-1: create_decision records exact I-3 session, named refusal reasons on IdentityRefused, and actor=None when omitted."""
    from engine.identity import SESSION_ENV_VARS

    cat, home, dec_dir = _make_env(tmp_path)
    target = home / ".config" / "wo1-target"
    target.mkdir(parents=True)
    (target / "f.txt").write_text("data", encoding="utf-8")

    for var in SESSION_ENV_VARS:
        monkeypatch.delenv(var, raising=False)

    # (a) Real I-3 env var + omitted --by-actor -> exact session, session_refusal=None, actor=None ("actor": null in JSON).
    monkeypatch.setenv("CC_CONTEXT_EXECUTION_ID", "cc-real-session-99")
    rec_ok = bd.create_decision(
        bd.DecisionRequest("ignore", [str(target)], "manager", "[ap:WO1001]", "test exact I-3 identity"),
        cat,
        dec_dir,
    )
    assert rec_ok.authorized_by.session == "cc-real-session-99"
    assert rec_ok.authorized_by.session_refusal is None
    assert rec_ok.authorized_by.actor is None
    raw_ok = json.loads((dec_dir / "active" / f"{rec_ok.decision_id}.json").read_text(encoding="utf-8"))
    assert raw_ok["authorized_by"]["actor"] is None
    assert raw_ok["authorized_by"]["session"] == "cc-real-session-99"
    assert "session_refusal" not in raw_ok["authorized_by"]
    parsed_ok = bd.DecisionRecord.from_dict(raw_ok)
    assert parsed_ok.authorized_by.actor is None
    assert parsed_ok.authorized_by.session == "cc-real-session-99"
    assert parsed_ok.authorized_by.session_refusal is None
    assert bd._verify_decision_sha256(parsed_ok) is True

    # (b1) Absent I-3 env vars -> session=None + session_refusal="no_identity", explicit --by-actor preserved.
    monkeypatch.delenv("CC_CONTEXT_EXECUTION_ID", raising=False)
    rec_none = bd.create_decision(
        bd.DecisionRequest("ignore", [str(target)], "dan", "[ap:WO1002]", "test no_identity", by_actor="  Dan  "),
        cat,
        dec_dir,
    )
    assert rec_none.authorized_by.session is None
    assert rec_none.authorized_by.session_refusal == "no_identity"
    assert rec_none.authorized_by.actor == "Dan"
    raw_none = json.loads((dec_dir / "active" / f"{rec_none.decision_id}.json").read_text(encoding="utf-8"))
    assert raw_none["authorized_by"]["session"] is None
    assert raw_none["authorized_by"]["session_refusal"] == "no_identity"
    assert raw_none["authorized_by"]["actor"] == "Dan"
    parsed_none = bd.DecisionRecord.from_dict(raw_none)
    assert parsed_none.authorized_by.session is None
    assert parsed_none.authorized_by.session_refusal == "no_identity"
    assert bd._verify_decision_sha256(parsed_none) is True

    # (b2) Multiple I-3 env vars + whitespace-only --by-actor -> session=None + session_refusal="several_identities", actor=None.
    monkeypatch.setenv("CC_CONTEXT_EXECUTION_ID", "cc-one")
    monkeypatch.setenv("OPENCODE_SESSION_ID", "ses_two")
    rec_multi = bd.create_decision(
        bd.DecisionRequest("ignore", [str(target)], "desk", "[ap:WO1003]", "test several_identities", by_actor="   "),
        cat,
        dec_dir,
    )
    assert rec_multi.authorized_by.session is None
    assert rec_multi.authorized_by.session_refusal == "several_identities"
    assert rec_multi.authorized_by.actor is None
    raw_multi = json.loads((dec_dir / "active" / f"{rec_multi.decision_id}.json").read_text(encoding="utf-8"))
    assert raw_multi["authorized_by"]["actor"] is None
    assert raw_multi["authorized_by"]["session"] is None
    assert raw_multi["authorized_by"]["session_refusal"] == "several_identities"
    parsed_multi = bd.DecisionRecord.from_dict(raw_multi)
    assert parsed_multi.authorized_by.actor is None
    assert parsed_multi.authorized_by.session is None
    assert parsed_multi.authorized_by.session_refusal == "several_identities"
    assert bd._verify_decision_sha256(parsed_multi) is True
