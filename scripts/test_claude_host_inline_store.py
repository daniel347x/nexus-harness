"""Unit 3 checkpoint 3e (U3-P2) tests for minimal inline host.sqlite3 Store.

All tests run exclusively inside pytest's ``tmp_path`` and never touch any live store.
"""
from __future__ import annotations

import importlib
from pathlib import Path
import sqlite3
import stat

import pytest

from claude_headless import store as host_store_mod
from claude_headless.store import (
    HOST_WAL_LIMIT,
    KEPT_TABLES,
    LEGACY_TABLES,
    Store,
    private_dir,
    private_file,
    sync_directory,
)


def _user_tables(db: sqlite3.Connection) -> set[str]:
    rows = db.execute(
        "SELECT name FROM sqlite_master WHERE type = 'table' AND name NOT LIKE 'sqlite_%'"
    ).fetchall()
    return {row[0] for row in rows}


def test_host_store_inline_full_no_meta_or_syncer(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # Ambient legacy sync env vars must have zero effect on plain inline PRAGMA synchronous=FULL.
    monkeypatch.setenv("CLAUDE_HOST_SYNC_MODE", "group")
    monkeypatch.setenv("CLAUDE_HOST_SYNC_MS", "500")
    monkeypatch.setenv("CLAUDE_HOST_SYNC", "off")

    root = tmp_path / "host-state"
    with Store(root) as store:
        assert store.root == root
        assert store.path == root / "host.sqlite3"
        assert stat.S_IMODE(store.root.stat().st_mode) == 0o700
        assert stat.S_IMODE(store.path.stat().st_mode) == 0o600

        assert store.db.execute("PRAGMA journal_mode").fetchone()[0].lower() == "wal"
        assert store.db.execute("PRAGMA synchronous").fetchone()[0] == 2  # FULL
        assert store.db.execute("PRAGMA foreign_keys").fetchone()[0] == 1
        assert store.db.execute("PRAGMA journal_size_limit").fetchone()[0] == HOST_WAL_LIMIT

        tables = _user_tables(store.db)
        assert tables == {"restart_operations", "restart_drained_streams"}
        assert "meta" not in tables
        assert "quota_frames" not in tables
        assert tables.isdisjoint(set(LEGACY_TABLES))

        # Exact 27-table legacy inventory with zero overlap against KEPT_TABLES.
        assert len(LEGACY_TABLES) == 27
        assert len(set(LEGACY_TABLES)) == 27
        assert "meta" in LEGACY_TABLES
        assert "workflowy_invocations" in LEGACY_TABLES
        assert set(KEPT_TABLES) == {"restart_operations", "restart_drained_streams"}
        assert set(LEGACY_TABLES).isdisjoint(set(KEPT_TABLES))

        # Inline commit persists valid restart_operations and restart_drained_streams rows.
        with store.transaction() as db:
            db.execute(
                """INSERT INTO restart_operations (
                    operation_id, kind, target_commit, phase, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?)""",
                ("op-1", "warm", "51fe65433", "planned", 100.0, 100.0),
            )
            db.execute(
                """INSERT INTO restart_drained_streams (
                    operation_id, session_id, generation
                ) VALUES (?, ?, ?)""",
                ("op-1", "cc-11111111-1111-4111-8111-111111111111", 1),
            )

        # CHECK constraint on kind and phase + FK constraint on restart_drained_streams.
        with pytest.raises(sqlite3.IntegrityError):
            with store.transaction() as db:
                db.execute(
                    """INSERT INTO restart_operations (
                        operation_id, kind, target_commit, phase, created_at, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?)""",
                    ("op-bad-kind", "bogus", "51fe65433", "planned", 101.0, 101.0),
                )

        with pytest.raises(sqlite3.IntegrityError):
            with store.transaction() as db:
                db.execute(
                    """INSERT INTO restart_operations (
                        operation_id, kind, target_commit, phase, created_at, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?)""",
                    ("op-bad-phase", "start", "51fe65433", "unknown_phase", 101.0, 101.0),
                )

        with pytest.raises(sqlite3.IntegrityError):
            with store.transaction() as db:
                db.execute(
                    """INSERT INTO restart_drained_streams (
                        operation_id, session_id, generation
                    ) VALUES (?, ?, ?)""",
                    ("op-missing", "cc-22222222-2222-4222-8222-222222222222", 1),
                )

    # Reopen confirms durable persistence and clean rollback of rejected writes.
    with Store(root) as reopened:
        ops = reopened.db.execute("SELECT operation_id, kind, phase, old_host_drained FROM restart_operations").fetchall()
        assert [(r["operation_id"], r["kind"], r["phase"], r["old_host_drained"]) for r in ops] == [
            ("op-1", "warm", "planned", 0)
        ]
        streams = reopened.db.execute(
            "SELECT operation_id, session_id, generation FROM restart_drained_streams"
        ).fetchall()
        assert [(r["operation_id"], r["session_id"], r["generation"]) for r in streams] == [
            ("op-1", "cc-11111111-1111-4111-8111-111111111111", 1)
        ]

    # Deleted syncer.py and workflowy.py modules are absent on disk and unimportable.
    pkg_dir = Path(host_store_mod.__file__).resolve().parent
    assert not (pkg_dir / "syncer.py").exists()
    assert not (pkg_dir / "workflowy.py").exists()
    with pytest.raises(ModuleNotFoundError):
        importlib.import_module("claude_headless.syncer")
    with pytest.raises(ModuleNotFoundError):
        importlib.import_module("claude_headless.workflowy")

    # Deleted legacy/tombstone/meta symbols are gone from store module and Store class.
    for removed_mod_attr in ("NEON_FORGET_TABLES", "FORGET_TABLES", "OrderBuild", "encode_incident", "decode_incident"):
        assert not hasattr(host_store_mod, removed_mod_attr)
    for removed_cls_attr in (
        "meta_get",
        "meta_set",
        "meta_put",
        "forget_batch",
        "agy_forget_admit",
        "agy_forget_finish",
        "agy_forgotten_pending",
        "batch",
        "put",
        "admit_receipt",
        "workflowy_invocation_put",
        "sync_hook",
        "journal_hook",
    ):
        assert not hasattr(Store, removed_cls_attr)

    # Pure filesystem helpers remain intact and private.
    helper_dir = private_dir(tmp_path / "priv-sub")
    sync_directory(helper_dir)
    secret_file = helper_dir / "secret.bin"
    private_file(secret_file, b"ok")
    assert secret_file.read_bytes() == b"ok"
    assert stat.S_IMODE(secret_file.stat().st_mode) == 0o600
    with pytest.raises(FileExistsError):
        private_file(secret_file, b"dup")


def test_drop_legacy_tables_removes_all_27_including_meta_preserving_restart_rows(tmp_path: Path) -> None:
    root = private_dir(tmp_path / "legacy-upgrade")
    db_path = root / "host.sqlite3"

    # Seed a legacy host.sqlite3 containing all 27 legacy tables with sample rows.
    seed = sqlite3.connect(db_path)
    try:
        for table in LEGACY_TABLES:
            seed.execute(f'CREATE TABLE "{table}" (k TEXT PRIMARY KEY, v TEXT)')
            seed.execute(f'INSERT INTO "{table}" (k, v) VALUES (?, ?)', ("sample", table))
        seed.commit()
    finally:
        seed.close()

    with Store(root) as store:
        # Both kept tables exist alongside the 27 legacy tables prior to drop_legacy_tables().
        assert set(LEGACY_TABLES).issubset(_user_tables(store.db))
        with store.transaction() as db:
            db.execute(
                """INSERT INTO restart_operations (
                    operation_id, kind, target_commit, phase, old_host_drained, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?)""",
                ("op-keep", "compact", "51fe65433", "old_stopped", 1, 200.0, 205.0),
            )
            db.execute(
                """INSERT INTO restart_drained_streams (
                    operation_id, session_id, generation
                ) VALUES (?, ?, ?)""",
                ("op-keep", "cc-33333333-3333-4333-8333-333333333333", 2),
            )

        dropped = store.drop_legacy_tables()
        assert dropped == LEGACY_TABLES
        assert len(dropped) == 27
        assert _user_tables(store.db) == {"restart_operations", "restart_drained_streams"}

    # Reopen confirms all 27 legacy tables remain gone and restart rows survived intact.
    with Store(root) as reopened:
        assert _user_tables(reopened.db) == {"restart_operations", "restart_drained_streams"}
        op = reopened.db.execute(
            "SELECT operation_id, kind, phase, old_host_drained FROM restart_operations WHERE operation_id = ?",
            ("op-keep",),
        ).fetchone()
        assert op is not None
        assert (op["operation_id"], op["kind"], op["phase"], op["old_host_drained"]) == (
            "op-keep",
            "compact",
            "old_stopped",
            1,
        )
        drained = reopened.db.execute(
            "SELECT operation_id, session_id, generation FROM restart_drained_streams"
        ).fetchall()
        assert [(r["operation_id"], r["session_id"], r["generation"]) for r in drained] == [
            ("op-keep", "cc-33333333-3333-4333-8333-333333333333", 2)
        ]
