"""Unit 8 O8 tests for U8-P9 clean restore, opener maintenance lock, fail-closed OS probes, decisions, and health.

All 11 locked test IDs (15-s15:327-329) run strictly in pytest tmp_path / Store.memory() with zero live store contact.
"""
from __future__ import annotations

import errno
import fcntl
import gzip
import json
import os
import socket
import sqlite3
import subprocess
import sys
from dataclasses import replace
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import pytest

SCRIPTS_DIR = Path(__file__).resolve().parent
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

from adapters import os_probes
from backup import catalog, decisions, health, vault
from backup.catalog import load_catalog
from backup.decisions import GuardError
from backup.health import UnitState, evaluate_health
from engine.state import messages as engine_messages
from engine.state import schema as state_schema
from engine.store import Store, StoreError, maintenance_lock_path


class _CleanSystemd:
    def __init__(
        self,
        states: dict[str, UnitState] | None = None,
        *,
        last_error: str | None = None,
    ) -> None:
        self._states = states or {}
        self.last_error = last_error

    def unit_states(self, units: Any) -> dict[str, UnitState]:
        return {u: self._states[u] for u in units if u in self._states}


def _make_fake_proc(tmp_path: Path) -> tuple[Path, Path]:
    fake_proc = tmp_path / "fake_proc"
    fake_proc.mkdir(parents=True, exist_ok=True)
    fake_locks = tmp_path / "fake_locks"
    fake_locks.write_text("", encoding="utf-8")
    return fake_proc, fake_locks


def _make_restore_env(
    tmp_path: Path,
    *,
    with_group_p: bool = False,
) -> tuple[catalog.Catalog, Path, Path, Path, Path, str]:
    """Create a tmp_path backup vault with a real Group N Store snapshot (and optional Group P snapshot)."""
    home = tmp_path / "home"
    local_root = tmp_path / "vault"
    state_dir = tmp_path / "state"
    dec_dir = tmp_path / "decisions"
    engine_dir = home / ".local" / "state" / "opencode-companion" / "engine"
    engine_dir.mkdir(parents=True, exist_ok=True)
    target_n = engine_dir / "engine.sqlite3"

    # Build a real Group N Store with waiting, passing, done messages + a waiting covered: ring.
    seed_store = Store.open(target_n, create=True)
    try:
        state_schema.ensure(seed_store)
        with seed_store.write("state") as tx:
            tx.execute(
                """INSERT INTO sessions (
                    id, engine, program, socket, parent, role,
                    model, requested_model, requested_ladder, requested_rung,
                    generation, pid, pid_start, boot_id, binding_sha256,
                    spool, read_offset, seat, seat_number, holds_seat, seat_input,
                    covered_seq, stop_kind, stopped_at,
                    context_tokens, context_window, context_at,
                    started_at, started_by_job, close_requested_at, close_requested_by,
                    engine_session_id, program_kind, transcript_path, run_dir, cwd, effort, run_scope,
                    drained_generation, close_on_done, label, excluded_families, prompt_source
                ) VALUES (
                    'sess-owner-1', 'opencode', NULL, NULL, NULL, 'worker',
                    'openai/gpt-6-sol', 'openai/gpt-6-sol', NULL, NULL,
                    NULL, NULL, NULL, NULL, NULL,
                    NULL, NULL, NULL, NULL, 0, NULL,
                    0, NULL, NULL,
                    1000, 200000, 100.0,
                    100.0, NULL, NULL, NULL,
                    NULL, NULL, NULL, NULL, NULL, NULL, NULL,
                    NULL, 0, NULL, NULL, NULL
                )"""
            )
            tx.execute(
                """INSERT INTO messages (
                    key, kind, sender, "to", body, delivery, record, reply_to, supersedes,
                    carry_of, wake, door, state, created_at, claims
                ) VALUES
                    ('m:wait:1', 'steer', 'sess-owner-1', 'role:primary', 'waiting msg', 'steer',
                     NULL, NULL, NULL, NULL, 'now', NULL, 'waiting', 1000.0, 0),
                    ('m:pass:1', 'steer', 'sess-owner-1', 'role:primary', 'passing msg', 'steer',
                     NULL, NULL, NULL, NULL, 'now', NULL, 'passing', 1001.0, 1),
                    ('m:passed:1', 'steer', 'sess-owner-1', 'role:primary', 'passed msg', 'steer',
                     NULL, NULL, NULL, NULL, 'now', NULL, 'passed', 1002.0, 1)
                """
            )
            wait_id = tx.execute("SELECT id FROM messages WHERE key = 'm:wait:1'").fetchone()[0]
            tx.execute(
                """INSERT INTO messages (
                    key, kind, sender, "to", body, delivery, record, reply_to, supersedes,
                    carry_of, wake, door, state, created_at, claims
                ) VALUES (
                    'r:cov:1', 'ring', 'engine', 'sess-owner-1', 'covered ring', 'steer',
                    NULL, NULL, NULL, NULL, ?, NULL, 'waiting', 1003.0, 0
                )""",
                (f"covered:{wait_id}",),
            )
        with seed_store._held():
            seed_store._run("PRAGMA wal_checkpoint(TRUNCATE)").fetchall()
            seed_store._run("PRAGMA journal_mode=DELETE").fetchone()
    finally:
        seed_store.close()

    groups: dict[str, Any] = {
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
            "restore": {
                "in_place_enabled": True,
                "stop": "the engine",
                "start": "start the engine again",
            },
        }
    }
    target_p = home / ".local" / "state" / "opencode-companion" / "memory" / "claims.sqlite3"
    if with_group_p:
        target_p.parent.mkdir(parents=True, exist_ok=True)
        con_p = sqlite3.connect(str(target_p))
        try:
            con_p.execute("CREATE TABLE claims (id INTEGER PRIMARY KEY, body TEXT)")
            con_p.execute("INSERT INTO claims VALUES (1, 'old-claim')")
            con_p.commit()
        finally:
            con_p.close()
        groups["P"] = {
            "title": "memory claims DB",
            "kind": "sqlite",
            "source": ".local/state/opencode-companion/memory/claims.sqlite3",
            "criticality": "critical",
            "retention_domain": "ladder",
            "shrink_policy": "strict",
            "level": 1,
            "required": True,
            "tiers": ["15m", "daily"],
            "restore": {
                "in_place_enabled": True,
                "restore_marker": ".local/state/opencode-companion/memory/claims-restore-marker.json",
                "stop": "memory",
                "start": "start memory again",
            },
        }

    cfg = {
        "schema_version": 2,
        "user": "tester",
        "home": str(home),
        "local_root": str(local_root),
        "library_root": None,
        "state_dir": str(state_dir),
        "decisions_dir": str(dec_dir),
        "universal_excludes": ["*.lock", "*.pid", "*.tmp", "*.part"],
        "watched_roots": [".local/state/opencode-companion"],
        "known_unbacked": {},
        "known_ephemeral": {".local/state/opencode-companion": ["backup"]},
        "ladder": {"15m": 4, "hourly": 4, "6h": 4, "daily": 4, "weekly": 0, "monthly": 0},
        "retention_domains": {
            "ladder": {"keep": {"max_copies": 1000, "15m": 4, "hourly": 4, "6h": 4, "daily": 4, "weekly": 0, "monthly": 0}, "max_removals_per_run": 4},
            "engine": {"keep": {"max_copies": 1000, "15m": 4, "hourly": 4, "daily": 4, "weekly": 4}, "max_removals_per_run": 4},
        },
        "shrink": {"limit": 0.3, "min_files": 5, "tree_min_bytes": 100, "db_min_bytes": 100},
        "backup_due_s": {"15m": 2700, "daily": 93600},
        "stage_reserve_bytes": 0,
        "gzip_workers": 1,
        "groups": groups,
    }
    cfg_path = tmp_path / "backup.json"
    cfg_path.write_text(json.dumps(cfg), encoding="utf-8")
    cat = load_catalog(cfg_path, dec_dir)
    vault.init_vaults(cat, now=datetime(2026, 12, 15, 10, 0, tzinfo=timezone.utc))

    # Pack a clean snapshot with N (and P if requested).
    snap_name = "20261215T1000Z-15m"
    snap_dir = local_root / "snapshots" / snap_name
    snap_dir.mkdir(parents=True, exist_ok=True)
    snap_groups: dict[str, Any] = {}

    n_gz = snap_dir / "N.sqlite3.gz"
    n_raw = target_n.read_bytes()
    with gzip.GzipFile(n_gz, mode="wb", compresslevel=1, mtime=0) as gz:
        gz.write(n_raw)
    snap_groups["N"] = {
        "status": "ok",
        "mode": "full",
        "bytes": len(n_raw),
        "quick_check": "ok",
        "measure": {"bytes": len(n_raw)},
        "packed": [{"file": "N.sqlite3.gz", "bytes": n_gz.stat().st_size, "sha256": vault.sha256_file(n_gz)}],
        "notices": [],
    }
    if with_group_p:
        p_gz = snap_dir / "P.sqlite3.gz"
        p_raw = target_p.read_bytes()
        with gzip.GzipFile(p_gz, mode="wb", compresslevel=1, mtime=0) as gz:
            gz.write(p_raw)
        snap_groups["P"] = {
            "status": "ok",
            "mode": "full",
            "bytes": len(p_raw),
            "quick_check": "ok",
            "measure": {"bytes": len(p_raw)},
            "packed": [{"file": "P.sqlite3.gz", "bytes": p_gz.stat().st_size, "sha256": vault.sha256_file(p_gz)}],
            "notices": [],
        }

    receipt = {
        "tool": "oc-backup",
        "schema": "backup-snapshot/1",
        "version": 2,
        "snapshot": snap_name,
        "tier": "15m",
        "started_at": "2026-12-15T10:00:00Z",
        "finished_at": "2026-12-15T10:00:05Z",
        "depends_on": [],
        "groups": snap_groups,
        "alarms": [],
        "notices": [],
    }
    (snap_dir / "receipt.json").write_text(json.dumps(receipt, indent=1), encoding="utf-8")
    return cat, home, local_root, target_n, target_p, snap_name


# ------------------------------------------------------------------ 1-3: C0 Store opener lock & missing store


def test_store_open_refuses_during_exclusive_maintenance_lock(tmp_path):
    """U8-P9: Store.open refuses store_maintenance while <store>.maintenance.lock is held exclusively."""
    db_path = tmp_path / "engine.sqlite3"
    s = Store.open(db_path, create=True)
    s.close()

    lock_path = maintenance_lock_path(db_path)
    lock_fd = os.open(lock_path, os.O_RDWR | os.O_CREAT | os.O_CLOEXEC, 0o600)
    try:
        fcntl.flock(lock_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        with pytest.raises(StoreError, match="store_maintenance"):
            Store.open(db_path, create=False)
        with pytest.raises(StoreError, match="store_maintenance"):
            Store.open(db_path, create=True)
    finally:
        fcntl.flock(lock_fd, fcntl.LOCK_UN)
        os.close(lock_fd)

    reopened = Store.open(db_path, create=False)
    try:
        assert reopened.path == db_path.resolve()
    finally:
        reopened.close()


def test_store_open_refuses_missing_store(tmp_path):
    """U8-P9: Store.open(create=False) and Store.reader refuse store_missing and never re-create an absent store."""
    db_path = tmp_path / "missing-engine.sqlite3"
    assert not db_path.exists()

    with pytest.raises(StoreError, match="store_missing"):
        Store.open(db_path)
    assert not db_path.exists()

    with pytest.raises(StoreError, match="store_missing"):
        Store.open(db_path, create=False)
    assert not db_path.exists()

    with pytest.raises(StoreError, match="store_missing"):
        Store.reader(db_path)
    assert not db_path.exists()

    created = Store.open(db_path, create=True)
    try:
        assert db_path.exists()
    finally:
        created.close()


def test_reader_takes_maintenance_lock(tmp_path):
    """U8-P9: Store.reader holds a shared non-blocking flock on <store>.maintenance.lock and refuses store_maintenance."""
    db_path = tmp_path / "engine.sqlite3"
    s = Store.open(db_path, create=True)
    s.close()

    lock_path = maintenance_lock_path(db_path)
    reader1 = Store.reader(db_path)
    try:
        # Concurrent reader succeeds on shared flock.
        reader2 = Store.reader(db_path)
        reader2.close()

        # Exclusive lock attempt is blocked while reader holds shared flock.
        probe_fd = os.open(lock_path, os.O_RDWR | os.O_CREAT | os.O_CLOEXEC, 0o600)
        try:
            with pytest.raises(BlockingIOError):
                fcntl.flock(probe_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        finally:
            os.close(probe_fd)
    finally:
        reader1.close()

    # Holding exclusive lock makes Store.reader refuse store_maintenance.
    excl_fd = os.open(lock_path, os.O_RDWR | os.O_CREAT | os.O_CLOEXEC, 0o600)
    try:
        fcntl.flock(excl_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        with pytest.raises(StoreError, match="store_maintenance"):
            Store.reader(db_path)
    finally:
        fcntl.flock(excl_fd, fcntl.LOCK_UN)
        os.close(excl_fd)


# ------------------------------------------------------------------ 4-5: Restore exclusion & fixed restore record


def test_second_restore_refuses(tmp_path):
    """U8-P9: a second restore_in_place refuses store_maintenance while <target>.maintenance.lock is held exclusively."""
    cat, _home, _vault, target_n, _target_p, snap_name = _make_restore_env(tmp_path)
    fake_proc, fake_locks = _make_fake_proc(tmp_path)
    before_bytes = target_n.read_bytes()

    lock_path = target_n.with_name(f"{target_n.name}.maintenance.lock")
    lock_fd = os.open(lock_path, os.O_RDWR | os.O_CREAT | os.O_CLOEXEC, 0o600)
    try:
        fcntl.flock(lock_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        with pytest.raises(GuardError, match="store_maintenance"):
            vault.restore_in_place(
                cat,
                "N",
                snap_name,
                systemd_port=_CleanSystemd(),
                now=datetime(2026, 12, 15, 11, 0, tzinfo=timezone.utc),
                proc_root=fake_proc,
                proc_locks_path=fake_locks,
            )
    finally:
        fcntl.flock(lock_fd, fcntl.LOCK_UN)
        os.close(lock_fd)

    assert target_n.read_bytes() == before_bytes
    assert not target_n.with_name(f"{target_n.name}.restore.json").exists()


def test_new_restore_refuses_while_record_exists(tmp_path):
    """U8-P9: existing <target>.restore.json causes restore_in_place to refuse restore_in_progress naming listed files."""
    cat, _home, _vault, target_n, _target_p, snap_name = _make_restore_env(tmp_path)
    fake_proc, fake_locks = _make_fake_proc(tmp_path)
    record_path = target_n.with_name(f"{target_n.name}.restore.json")
    aside_sample = target_n.with_name("engine.sqlite3.before-restore-20261215T090000Z-deadbeef")
    record_path.write_text(
        json.dumps(
            {
                "schema": "backup-restore-record/1",
                "restore_id": "20261215T090000Z-deadbeef",
                "group": "N",
                "snapshot": snap_name,
                "target": str(target_n),
                "staged": "/tmp/staged.sqlite3",
                "moves": [{"src": str(target_n), "aside": str(aside_sample)}],
            }
        ),
        encoding="utf-8",
    )

    with pytest.raises(GuardError) as exc:
        vault.restore_in_place(
            cat,
            "N",
            snap_name,
            systemd_port=_CleanSystemd(),
            now=datetime(2026, 12, 15, 11, 0, tzinfo=timezone.utc),
            proc_root=fake_proc,
            proc_locks_path=fake_locks,
        )
    msg = str(exc.value)
    assert "restore_in_progress" in msg
    assert str(target_n) in msg
    assert str(aside_sample) in msg

    # Corrupt restore record ALSO refuses restore_in_progress explicitly naming unreadable.
    record_path.write_text("{corrupt-json", encoding="utf-8")
    with pytest.raises(GuardError) as exc2:
        vault.restore_in_place(
            cat,
            "N",
            snap_name,
            systemd_port=_CleanSystemd(),
            now=datetime(2026, 12, 15, 11, 5, tzinfo=timezone.utc),
            proc_root=fake_proc,
            proc_locks_path=fake_locks,
        )
    assert "restore_in_progress" in str(exc2.value)
    assert "unreadable" in str(exc2.value)


# ------------------------------------------------------------------ 6-7: Fail-closed owner_running & os_probes


def test_owner_running_refuses_hidden_and_unknown(tmp_path, monkeypatch):
    """Veto 4: owner_running refuses on hidden_count > 0, missing unit_states entry, unknown _unit_active, and _port_open errors."""
    cat, home, _vault, target_n, _target_p, _snap_name = _make_restore_env(tmp_path)
    fake_proc, fake_locks = _make_fake_proc(tmp_path)
    cat.groups["N"].restore.update({"units": ["oc-engine.service"], "ports": [19999]})

    # 1. Hidden /proc fd directories refuse.
    monkeypatch.setattr(
        os_probes,
        "scan_proc_fds",
        lambda *_a, **_kw: os_probes.ProcFdScan(pids=frozenset(), holders=(), hidden_count=3),
    )
    monkeypatch.setattr(vault, "_port_open", lambda _port: False)
    reasons_hidden = vault.owner_running(
        cat,
        "N",
        target_n,
        systemd_port=_CleanSystemd({"oc-engine.service": UnitState("oc-engine.service", "loaded", "success", "inactive", None, None, None, None)}),
        proc_root=fake_proc,
        proc_locks_path=fake_locks,
    )
    assert any("3 hidden" in r and "not known" in r for r in reasons_hidden), reasons_hidden

    # 2. Missing unit_states entry refuses (never treats absent entry as inactive).
    monkeypatch.setattr(
        os_probes,
        "scan_proc_fds",
        lambda *_a, **_kw: os_probes.ProcFdScan(pids=frozenset(), holders=(), hidden_count=0),
    )
    reasons_missing_unit = vault.owner_running(
        cat,
        "N",
        target_n,
        systemd_port=_CleanSystemd({}),
        proc_root=fake_proc,
        proc_locks_path=fake_locks,
    )
    assert any("oc-engine.service" in r and "not known" in r for r in reasons_missing_unit), reasons_missing_unit

    # 3. Unknown active_state or _unit_active returning None refuses.
    reasons_unknown_state = vault.owner_running(
        cat,
        "N",
        target_n,
        systemd_port=_CleanSystemd({"oc-engine.service": UnitState("oc-engine.service", "loaded", "success", "unknown", None, None, None, None)}),
        proc_root=fake_proc,
        proc_locks_path=fake_locks,
    )
    assert any("oc-engine.service" in r and "not known" in r for r in reasons_unknown_state), reasons_unknown_state

    monkeypatch.setattr(vault, "_unit_active", lambda _unit, _user: None)
    reasons_unit_none = vault.owner_running(
        cat,
        "N",
        target_n,
        systemd_port=None,
        proc_root=fake_proc,
        proc_locks_path=fake_locks,
    )
    assert any("oc-engine.service" in r and "not known" in r for r in reasons_unit_none), reasons_unit_none

    # 4. _port_open: ECONNREFUSED -> False, any other OSError -> OsProbeUnknown, which owner_running refuses.
    monkeypatch.undo()
    monkeypatch.setattr(
        os_probes,
        "scan_proc_fds",
        lambda *_a, **_kw: os_probes.ProcFdScan(pids=frozenset(), holders=(), hidden_count=0),
    )

    def _raise_econnrefused(*_a, **_kw):
        raise ConnectionRefusedError(errno.ECONNREFUSED, "refused")

    monkeypatch.setattr(socket, "create_connection", _raise_econnrefused)
    assert vault._port_open(19999) is False

    def _raise_eacces(*_a, **_kw):
        raise PermissionError(errno.EACCES, "blocked by firewall")

    monkeypatch.setattr(socket, "create_connection", _raise_eacces)
    with pytest.raises(os_probes.OsProbeUnknown, match="not known"):
        vault._port_open(19999)

    reasons_port = vault.owner_running(
        cat,
        "N",
        target_n,
        systemd_port=_CleanSystemd({"oc-engine.service": UnitState("oc-engine.service", "loaded", "success", "inactive", None, None, None, None)}),
        proc_root=fake_proc,
        proc_locks_path=fake_locks,
    )
    assert any("19999" in r and "not known" in r for r in reasons_port), reasons_port


def test_catalog_restore_membership_and_hints(tmp_path):
    """Restore membership stays in the catalog; printed hints name the maintained commands."""
    config_path = SCRIPTS_DIR.parent / "config" / "backup.json"
    cat = load_catalog(config_path, tmp_path / "decisions")
    e = cat.groups["E"].restore
    assert e["units"] == [
        "usage-db-sample.timer",
        "usage-db-build.timer",
        "usage-db-backup.timer",
        "usage-db-sample.service",
        "usage-db-build.service",
        "usage-db-backup.service",
    ]
    assert "user_units" not in config_path.read_text(encoding="utf-8")
    assert "in_place_enabled" not in e
    assert e["stop"] == (
        "the usage database's three timers (sudo -n systemctl stop "
        "usage-db-sample.timer usage-db-build.timer usage-db-backup.timer)"
    )
    assert e["start"] == (
        "sudo -n systemctl start usage-db-sample.timer usage-db-build.timer usage-db-backup.timer; "
        "then oc.sh usage_db build --since the gap (plan §6.1)"
    )

    n = cat.groups["N"].restore
    assert n["units"] == ["oc-engine.service"]
    assert n["in_place_enabled"] is True
    assert "engine stop" not in n["stop"]
    assert "engine start" not in n["start"]
    assert n["stop"] == "the Engine Room service (sudo -n systemctl stop oc-engine.service)"
    assert n["start"] == "sudo -n systemctl start oc-engine.service"

    p = cat.groups["P"].restore
    assert p["units"] == [
        "oc-mem-claims.service",
        "oc-mem-claims.timer",
        "oc-mem-ingest.service",
        "oc-mem-ingest.timer",
    ]
    assert p["in_place_enabled"] is True
    assert p["restore_marker"] == ".local/state/opencode-companion/memory/claims-restore-marker.json"
    assert p["locks"] == [
        ".local/state/opencode-companion/memory/claims/run.lock",
        ".local/state/opencode-companion/memory/ingest.lock",
    ]
    assert p["stop"] == (
        "sudo -n systemctl stop oc-mem-claims.timer oc-mem-claims.service "
        "oc-mem-ingest.timer oc-mem-ingest.service"
    )
    assert p["start"] == "sudo -n systemctl start oc-mem-claims.timer oc-mem-ingest.timer"
    for rules in (e, p):
        assert "--user" not in rules["stop"]
        assert "--user" not in rules["start"]
    assert "sudo systemctl stop oc-history-capture.timer" in cat.groups["D"].restore["stop"]
    assert cat.groups["B"].restore["stop"] == "OpenCode (opencode service stop)"


@pytest.mark.parametrize(
    "case",
    [
        "group_e",
        "user",
        "system_without_port",
        "undeclared",
        "registry_oserror",
        "registry_valueerror",
        "deleted_key",
        "empty_units",
        "missing_units",
    ],
)
def test_owner_running_resolves_manager_from_the_registry(tmp_path, monkeypatch, case):
    """The real owner check reads the registry once per call, with no manager guess or stale reuse."""
    import oc_tripwire

    cat = load_catalog(SCRIPTS_DIR.parent / "config" / "backup.json", tmp_path / "decisions")
    units = ["example.service", "example.timer"]
    if case == "group_e":
        units = [
            "usage-db-sample.timer",
            "usage-db-build.timer",
            "usage-db-backup.timer",
            "usage-db-sample.service",
            "usage-db-build.service",
            "usage-db-backup.service",
        ]
    elif case == "deleted_key":
        cat.groups["E"] = replace(cat.groups["E"], restore={"user_units": ["example.service"]})
    elif case == "missing_units":
        cat.groups["E"] = replace(cat.groups["E"], restore={})
    else:
        cat.groups["E"] = replace(cat.groups["E"], restore={"units": [] if case == "empty_units" else units})

    monkeypatch.setattr(
        os_probes,
        "scan_proc_fds",
        lambda *_a, **_kw: os_probes.ProcFdScan(pids=frozenset(), holders=(), hidden_count=0),
    )
    unit_calls = []

    def inactive(unit, user):
        unit_calls.append((unit, user))
        return False

    monkeypatch.setattr(vault, "_unit_active", inactive)

    class RecordingSystemd:
        last_error = None

        def __init__(self):
            self.calls = []

        def unit_states(self, names):
            self.calls.append(list(names))
            return {
                unit: UnitState(unit, "loaded", "success", "inactive", None, None, None, None)
                for unit in names
            }

    port = RecordingSystemd()
    real_load = oc_tripwire.load_unit_registry
    loads = []
    registry_error = None

    def load_registry():
        loads.append(None)
        if registry_error is not None:
            raise registry_error
        if case == "group_e":
            return real_load()
        if case == "undeclared":
            return [{"unit": "other.service", "timer": None, "manager": "system"}]
        return [{
            "unit": "example.service",
            "timer": "example.timer",
            "manager": "user" if case == "user" else "system",
        }]

    monkeypatch.setattr(oc_tripwire, "load_unit_registry", load_registry)
    target = tmp_path / "usage.sqlite"
    if case in ("registry_oserror", "registry_valueerror"):
        assert vault.owner_running(cat, "E", target, systemd_port=port) == []
        assert port.calls == [[unit] for unit in units]
        assert unit_calls == []
        port.calls.clear()
        registry_error = OSError("registry unreadable") if case == "registry_oserror" else ValueError("registry malformed")

    reasons = vault.owner_running(
        cat, "E", target, systemd_port=None if case == "system_without_port" else port,
    )
    if case in ("undeclared", "registry_oserror", "registry_valueerror"):
        assert len(reasons) == len(units)
        for unit in units:
            assert any(unit in reason and "not known" in reason for reason in reasons), reasons
        assert port.calls == []
        assert unit_calls == []
    else:
        assert reasons == []
        if case == "group_e":
            assert port.calls == [[unit] for unit in units]
            assert unit_calls == []
        elif case in ("user", "system_without_port"):
            assert port.calls == []
            assert unit_calls == [(unit, case == "user") for unit in units]
        else:
            assert port.calls == []
            assert unit_calls == []
    if case in ("deleted_key", "empty_units", "missing_units"):
        assert loads == []
    else:
        assert len(loads) == (2 if registry_error is not None else 1)


def test_os_probes_answer_not_known(tmp_path, monkeypatch):
    """Veto 4: every os_probes helper raises OsProbeUnknown ('not known (...)') on unreadable OS inputs."""
    missing_proc = tmp_path / "no-such-proc"
    with pytest.raises(os_probes.OsProbeUnknown, match="not known") as e1:
        os_probes.scan_proc_fds([tmp_path], proc_root=missing_proc)
    assert isinstance(e1.value, RuntimeError)

    # Missing SingletonLock returns None (genuinely absent); non-symlink file (EINVAL) raises OsProbeUnknown.
    assert os_probes.parse_singleton_lock(tmp_path / "missing-lock", "SingletonLock") is None

    bad_file = tmp_path / "not-a-symlink"
    bad_file.write_text("junk", encoding="utf-8")
    with pytest.raises(os_probes.OsProbeUnknown, match="not known"):
        os_probes.parse_singleton_lock(bad_file, "SingletonLock")

    with pytest.raises(os_probes.OsProbeUnknown, match="not known"):
        os_probes.lock_held(bad_file, proc_locks_path=tmp_path / "no-such-locks")

    with pytest.raises(os_probes.OsProbeUnknown, match="not known"):
        os_probes.list_processes(proc_root=missing_proc)

    # Also prove os.scandir PermissionError inside find_singleton_locks raises OsProbeUnknown, never ().
    def _deny_scandir(_p):
        raise PermissionError(errno.EACCES, "denied")

    monkeypatch.setattr(os, "scandir", _deny_scandir)
    with pytest.raises(os_probes.OsProbeUnknown, match="not known"):
        os_probes.find_singleton_locks(str(tmp_path))


# ------------------------------------------------------------------ 8-9: Corrupt decision & unreadable health -> red


def test_corrupt_decision_refused_and_red(tmp_path):
    """Veto 4: corrupt active decision file is refused by name in decisions and turns backup health red."""
    cat, _home, local_root, _target_n, _target_p, _snap_name = _make_restore_env(tmp_path)
    active_dir = cat.decisions_dir / "active"
    active_dir.mkdir(parents=True, exist_ok=True)
    bad_id = "bd-20261215T100000Z-deadbeef"
    bad_file = active_dir / f"{bad_id}.json"
    bad_file.write_text("{not valid json", encoding="utf-8")

    loaded = decisions.load_active(cat.decisions_dir)
    assert any(f"{bad_id}.json" in c for c in loaded.corrupt_files)

    with pytest.raises(GuardError, match=f"{bad_id}\\.json"):
        decisions.load_active(cat.decisions_dir, refuse_corrupt=True)

    with pytest.raises(GuardError, match=f"{bad_id}\\.json"):
        decisions.cancel_decision(bad_id, cat.decisions_dir)

    verdict = evaluate_health(
        cat,
        local_root,
        _CleanSystemd(),
        datetime(2026, 12, 15, 11, 0, tzinfo=timezone.utc),
        decisions_dir=cat.decisions_dir,
    )
    assert verdict.state == "red"
    assert any(f"{bad_id}.json" in p for p in verdict.problems), verdict.problems


def test_health_unreadable_is_red(tmp_path, monkeypatch):
    """Veto 4: systemd_port error, _tool_commit error, corrupt runs.jsonl, and unreadable receipt each turn health red."""
    cat, _home, local_root, _target_n, _target_p, snap_name = _make_restore_env(tmp_path)
    now = datetime(2026, 12, 15, 11, 0, tzinfo=timezone.utc)

    # 1. systemd_port.last_error -> red.
    v_sys = evaluate_health(
        cat,
        local_root,
        _CleanSystemd(last_error="systemctl timed out"),
        now,
        decisions_dir=cat.decisions_dir,
    )
    assert v_sys.state == "red"
    assert any("systemctl timed out" in p for p in v_sys.problems), v_sys.problems

    # 2. _tool_commit failure -> tool_commit starts with 'not known' and state == 'red'.
    def _fail_git(*_a, **_kw):
        raise OSError("git executable missing")

    monkeypatch.setattr(subprocess, "run", _fail_git)
    v_git = evaluate_health(cat, local_root, _CleanSystemd(), now, decisions_dir=cat.decisions_dir)
    assert v_git.tool_commit.startswith("not known"), v_git.tool_commit
    assert v_git.state == "red"
    assert any("tool_commit" in p for p in v_git.problems), v_git.problems
    monkeypatch.undo()

    # 3. Unparsable runs.jsonl line -> counted and named as red problem.
    runs_path = local_root / "receipts" / "runs.jsonl"
    runs_path.parent.mkdir(parents=True, exist_ok=True)
    runs_path.write_text('{"tier":"15m","outcome":"ok","finished_at":"2026-12-15T10:00:05Z"}\n{broken\n', encoding="utf-8")
    v_runs = evaluate_health(cat, local_root, _CleanSystemd(), now, decisions_dir=cat.decisions_dir)
    assert v_runs.state == "red"
    assert any("runs.jsonl" in p and "1 unparsable" in p for p in v_runs.problems), v_runs.problems
    runs_path.unlink()

    # 4. Corrupt snapshot receipt.json -> red.
    bad_snap = local_root / "snapshots" / "20261215T1015Z-15m"
    bad_snap.mkdir(parents=True, exist_ok=True)
    (bad_snap / "receipt.json").write_text("{corrupt receipt", encoding="utf-8")
    v_rcpt = evaluate_health(cat, local_root, _CleanSystemd(), now, decisions_dir=cat.decisions_dir)
    assert v_rcpt.state == "red"
    assert any("20261215T1015Z-15m" in p for p in v_rcpt.problems), v_rcpt.problems


# ------------------------------------------------------------------ 10: Group N staged mark_restored + main-first + Group P marker


def test_group_n_marks_staged_before_replace(tmp_path, monkeypatch):
    """U8-P9: Group N runs messages.mark_restored(tx) on staged BEFORE os.replace, moves main file before sidecars, writes zero Group N restore marker, and Group P keeps claims-restore-marker.json."""
    cat, _home, _vault, target_n, target_p, snap_name = _make_restore_env(tmp_path, with_group_p=True)
    fake_proc, fake_locks = _make_fake_proc(tmp_path)

    # Plant sidecars beside live Group N so move-aside ordering is exercised on real files.
    target_wal = Path(f"{target_n}-wal")
    target_shm = Path(f"{target_n}-shm")
    target_wal.write_bytes(b"old-wal-bytes")
    target_shm.write_bytes(b"old-shm-bytes")

    events: list[tuple[str, Any]] = []
    record_path = target_n.with_name(f"{target_n.name}.restore.json")
    record_snapshot_at_first_rename: dict[str, Any] = {}

    real_mark_restored = engine_messages.mark_restored
    real_rename = os.rename
    real_replace = os.replace

    def spy_mark_restored(tx, *, now=None):
        events.append(("mark_restored", str(tx.store.path)))
        return real_mark_restored(tx, now=now)

    def spy_rename(src, dst):
        src_p = Path(src)
        if src_p.parent == target_n.parent and src_p.name.startswith(target_n.name):
            if not record_snapshot_at_first_rename and record_path.exists():
                record_snapshot_at_first_rename.update(json.loads(record_path.read_text(encoding="utf-8")))
            events.append(("rename", src_p.name))
        return real_rename(src, dst)

    def spy_replace(src, dst):
        dst_p = Path(dst)
        if dst_p == target_n:
            events.append(("replace", str(src), str(dst)))
        return real_replace(src, dst)

    monkeypatch.setattr(os, "rename", spy_rename)
    monkeypatch.setattr(os, "replace", spy_replace)

    restored_at = datetime(2026, 12, 15, 11, 30, tzinfo=timezone.utc)
    res_n = vault.restore_in_place(
        cat,
        "N",
        snap_name,
        systemd_port=_CleanSystemd(),
        now=restored_at,
        proc_root=fake_proc,
        proc_locks_path=fake_locks,
        mark_restored_fn=spy_mark_restored,
    )
    monkeypatch.undo()

    # 1. Exact ordering: mark_restored on staged BEFORE any rename and BEFORE os.replace; main file moved BEFORE -wal and -shm.
    mark_idx = next(i for i, e in enumerate(events) if e[0] == "mark_restored")
    renames = [(i, e[1]) for i, e in enumerate(events) if e[0] == "rename"]
    replace_idx = next(i for i, e in enumerate(events) if e[0] == "replace")
    assert events[mark_idx][1] != str(target_n)
    assert mark_idx < renames[0][0] < replace_idx
    assert [name for _, name in renames] == ["engine.sqlite3", "engine.sqlite3-wal", "engine.sqlite3-shm"]

    # 2. Fixed restore record existed on disk before first rename with main file first, and is deleted on success.
    assert record_snapshot_at_first_rename["schema"] == "backup-restore-record/1"
    assert [Path(m["src"]).name for m in record_snapshot_at_first_rename["moves"]] == [
        "engine.sqlite3",
        "engine.sqlite3-wal",
        "engine.sqlite3-shm",
    ]
    assert not record_path.exists()

    # 3. Group N writes NO restore marker anywhere under engine dir; aside files exist.
    assert "restore_marker" not in res_n
    assert not list(target_n.parent.glob("*restore-marker*"))
    assert res_n["marked_restored"] == 3  # waiting msg + passing msg + waiting covered ring
    assert res_n["quick_check_in_place"] == "ok"
    assert res_n["beside"] == []
    for orig, aside_name in res_n["moved_aside"].items():
        assert aside_name.startswith(f"{orig}.before-restore-{res_n['restore_id']}")
        assert (target_n.parent / aside_name).exists()

    # 4. On-disk target ALREADY has waiting/passing rows marked 'not known' and deduped restore notices emitted.
    reader = Store.reader(target_n)
    try:
        rows = {
            r["key"]: r["state"]
            for r in reader.read("SELECT key, state FROM messages")
        }
        assert rows["m:wait:1"] == "not known"
        assert rows["m:pass:1"] == "not known"
        assert rows["r:cov:1"] == "not known"
        assert rows["m:passed:1"] == "passed"
        notice_keys = [k for k in rows if k.startswith("restored:")]
        assert len(notice_keys) >= 2
    finally:
        reader.close()

    # 5. Group P (claims.sqlite3) KEEPS its claims-restore-marker.json.
    res_p = vault.restore_in_place(
        cat,
        "P",
        snap_name,
        systemd_port=_CleanSystemd(),
        now=restored_at,
        proc_root=fake_proc,
        proc_locks_path=fake_locks,
    )
    marker_p = target_p.parent / "claims-restore-marker.json"
    assert marker_p.exists()
    assert res_p["restore_marker"] == str(marker_p)
    marker_data = json.loads(marker_p.read_text(encoding="utf-8"))
    assert marker_data["phase"] == "linked"
    assert marker_data["group"] == "P"
    assert marker_data["snapshot"] == snap_name


# ------------------------------------------------------------------ 11: Unknown unit Result -> 'not known' & red


def test_health_unknown_result_red(tmp_path):
    """Veto line 6 (15-s15:118): unit Result of 'unknown' or '' serializes as 'not known' and turns health red."""
    cat, _home, local_root, _target_n, _target_p, _snap_name = _make_restore_env(tmp_path)
    states = {
        "wsl-backup-15m.service": UnitState(
            "wsl-backup-15m.service", "loaded", "unknown", "inactive", "2026-12-15T10:00:00Z", "2026-12-15T10:00:05Z", 5.0, 1024
        ),
        "wsl-backup-daily.service": UnitState(
            "wsl-backup-daily.service", "loaded", "", "inactive", "2026-12-15T05:00:00Z", "2026-12-15T05:01:00Z", 60.0, 2048
        ),
    }
    verdict = evaluate_health(
        cat,
        local_root,
        _CleanSystemd(states),
        datetime(2026, 12, 15, 11, 0, tzinfo=timezone.utc),
        decisions_dir=cat.decisions_dir,
    )
    assert verdict.state == "red"
    assert verdict.units["wsl-backup-15m.service"]["result"] == "not known"
    assert verdict.units["wsl-backup-daily.service"]["result"] == "not known"
    assert any("wsl-backup-15m.service" in p and "not known" in p for p in verdict.problems), verdict.problems
    assert any("wsl-backup-daily.service" in p and "not known" in p for p in verdict.problems), verdict.problems
