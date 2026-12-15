"""Targeted tests for F2 core schemas, Store/cutover registration, X6/X12 fillers, and field_ownership.toml (Unit 7 7i-a)."""
from __future__ import annotations

from pathlib import Path
import sqlite3
import sys

import pytest

SCRIPTS_DIR = Path(__file__).resolve().parent
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

from engine.dev_roots import DEV_ROOTS_SCHEMA, SCHEMA_NAME as DEV_ROOTS_SCHEMA_NAME, ensure as ensure_dev_roots
from engine.purge import PURGE_SCHEMA, SCHEMA_NAME as PURGE_SCHEMA_NAME, ensure as ensure_purge
from engine.snapshots import SNAPSHOTS_SCHEMA, SCHEMA_NAME as SNAPSHOTS_SCHEMA_NAME, ensure as ensure_snapshots
from engine.state import cutover, schema as state_schema
from engine.store import (
    ALLOWED_MODULE_COMPOSITIONS,
    MODULES,
    SCHEMA_CODE_VERSIONS,
    Store,
    StoreError,
    WriteRefused,
    _EXACT_MODULE_TABLES,
)


def _index_names(store: Store, table: str) -> set[str]:
    return {r["name"] for r in store.read(f"PRAGMA index_list({table})")}


# ------------------------------------------------------------------ C1: F2 schemas, store.py, cutover.py


def test_f2_schemas_ensure_idempotent_indexes_and_cutover_7a(tmp_path: Path):
    assert "purge" in MODULES
    assert "dev_roots" in MODULES
    assert "snapshots" in MODULES
    assert _EXACT_MODULE_TABLES["purge"] == frozenset({"purges", "purge_uses", "history_captures"})
    assert _EXACT_MODULE_TABLES["dev_roots"] == frozenset({"dev_roots"})
    assert _EXACT_MODULE_TABLES["snapshots"] == frozenset({"snapshots"})
    assert SCHEMA_CODE_VERSIONS["purge"] == (1, "kept")
    assert SCHEMA_CODE_VERSIONS["dev_roots"] == (1, "kept")
    assert SCHEMA_CODE_VERSIONS["snapshots"] == (1, "kept")
    assert len(PURGE_SCHEMA) == 1
    assert len(DEV_ROOTS_SCHEMA) == 1
    assert len(SNAPSHOTS_SCHEMA) == 1
    assert not any("dev_roots" in comp or "snapshots" in comp for comp in ALLOWED_MODULE_COMPOSITIONS)
    assert ("purge", "state") in ALLOWED_MODULE_COMPOSITIONS

    # Memory idempotent ensure + exact floor recording + all 6 secondary indexes.
    store = Store.memory()
    try:
        assert ensure_purge(store) == 1
        assert ensure_purge(store) == 1
        assert ensure_dev_roots(store) == 1
        assert ensure_dev_roots(store) == 1
        assert ensure_snapshots(store) == 1
        assert ensure_snapshots(store) == 1

        rows = {
            r["name"]: (int(r["version"]), int(r["min_writer_version"]), int(r["min_reader_version"]))
            for r in store.read("SELECT name, version, min_writer_version, min_reader_version FROM engine_schema")
        }
        assert rows[PURGE_SCHEMA_NAME] == (1, 1, 1)
        assert rows[DEV_ROOTS_SCHEMA_NAME] == (1, 1, 1)
        assert rows[SNAPSHOTS_SCHEMA_NAME] == (1, 1, 1)

        assert {"purges_active_idx", "purges_native_idx"}.issubset(_index_names(store, "purges"))
        assert "purge_uses_active_idx" in _index_names(store, "purge_uses")
        assert "history_captures_native_idx" in _index_names(store, "history_captures")
        assert "dev_roots_program_state_idx" in _index_names(store, "dev_roots")
        assert "snapshots_scope_idx" in _index_names(store, "snapshots")
    finally:
        store.close()

    # cutover.apply_7a applies purge, dev_roots, and snapshots idempotently on disk in tmp_path.
    db_path = tmp_path / "cutover_f2.sqlite3"
    first = cutover.apply_7a(db_path)
    second = cutover.apply_7a(db_path)
    for name in ("purge", "dev_roots", "snapshots"):
        assert name in first["kept_schemas"]
        assert first["versions"][name] == 1
        assert second["versions"][name] == 1
    with Store.reader(db_path, raise_on_stale=True) as reader:
        for table in ("purges", "purge_uses", "history_captures", "dev_roots", "snapshots"):
            assert reader.table_exists(table)


def test_f2_store_write_module_isolation_and_composition():
    store = Store.memory()
    try:
        state_schema.ensure(store)
        ensure_purge(store)
        ensure_dev_roots(store)
        ensure_snapshots(store)

        # dev_roots and snapshots have ZERO write pairs with state or with each other.
        for bad_comp in (
            ("dev_roots", "state"),
            ("state", "dev_roots"),
            ("snapshots", "state"),
            ("state", "snapshots"),
            ("dev_roots", "snapshots"),
            ("dev_roots", "purge"),
            ("purge", "snapshots"),
        ):
            with pytest.raises(StoreError):
                with store.write(bad_comp):
                    pass

        # Single-module authorizer blocks cross-table writes.
        with store.write("dev_roots") as tx:
            tx.execute(
                "INSERT INTO dev_roots(root_path, program, kind, repo_path, state, created_by, created_at) "
                "VALUES ('/tmp/wt1', '[ap:P10001]', 'worktree', '/tmp/repo', 'active', 'cc-1', '2026-12-15T00:00:00Z')"
            )
            with pytest.raises(WriteRefused):
                tx.execute(
                    "INSERT INTO snapshots(handle, dock, mode, scope_key, created_at, created_by) "
                    "VALUES ('[ap:S10001]', 'f5e26e71', 'program', '', '2026-12-15T00:00:00Z', 'cc-1')"
                )

        with store.write("snapshots") as tx:
            tx.execute(
                "INSERT INTO snapshots(handle, dock, mode, scope_key, created_at, created_by) "
                "VALUES ('[ap:S10001]', 'f5e26e71', 'program', '', '2026-12-15T00:00:00Z', 'cc-1')"
            )
            with pytest.raises(WriteRefused):
                tx.execute("DELETE FROM dev_roots WHERE root_path = '/tmp/wt1'")

        # Canonical ("purge", "state") writes both state and purge tables atomically.
        with store.write(("purge", "state")) as tx:
            tx.execute(
                "INSERT INTO programs(id, kind, lifecycle, started_at, started_by) "
                "VALUES ('[ap:P10001]', 'full', 'open', 1.0, 'cc-mgr')"
            )
            tx.execute(
                "INSERT INTO purges(target, engine, engine_session_id, state, plan_count) "
                "VALUES ('cc-1', 'claude', 'cc-1', 'pending', 0)"
            )
            with pytest.raises(WriteRefused):
                tx.execute("DELETE FROM dev_roots WHERE root_path = '/tmp/wt1'")
    finally:
        store.close()


def test_purges_check_constraints():
    store = Store.memory()
    try:
        ensure_purge(store)

        # Valid rows: claude restored, opencode planned, antigravity deleting/purged, foreign deleting.
        with store.write("purge") as tx:
            tx.execute(
                "INSERT INTO purges(target, engine, engine_session_id, state, plan_count, archive_path, archive_sha256, "
                "members_json, started_at, started_by, ended_at, restored_at, restored_by) "
                "VALUES ('cc-restored', 'claude', 'cc-restored', 'restored', 1, '/tmp/a.tar.gz', 'abc', "
                "'[\"/tmp/x\"]', '2026-12-15T00:00:00Z', 'job:oc-history-sweep', '2026-12-15T00:01:00Z', "
                "'2026-12-15T01:00:00Z', 'cc-mgr')"
            )
            tx.execute(
                "INSERT INTO purges(target, engine, engine_session_id, state, plan_count, planned_at, plan_notice_key) "
                "VALUES ('ses_plan', 'opencode', 'ses_plan', 'planned', 1, '2026-12-15T00:00:00Z', 'purge-plan:0123456789abcdef')"
            )
            tx.execute(
                "INSERT INTO purges(target, engine, engine_session_id, state, plan_count, members_json) "
                "VALUES ('agy-purged', 'antigravity', 'cid-1', 'purged', 1, '[\"/tmp/c.db\"]')"
            )
            tx.execute(
                "INSERT INTO purges(target, engine, engine_session_id, state, plan_count, members_json) "
                "VALUES ('foreign:antigravity:cid-f', 'antigravity', 'cid-f', 'deleting', 0, '[\"/tmp/f.db\"]')"
            )

        bad_cases = [
            # Invalid engine
            "INSERT INTO purges(target, engine, state) VALUES ('b1', 'gemini', 'pending')",
            # Invalid state
            "INSERT INTO purges(target, engine, state) VALUES ('b2', 'claude', 'quarantined')",
            # Negative plan_count
            "INSERT INTO purges(target, engine, state, plan_count) VALUES ('b3', 'claude', 'pending', -1)",
            # Antigravity archive_path forbidden
            "INSERT INTO purges(target, engine, state, archive_path) VALUES ('b4', 'antigravity', 'pending', '/tmp/a.tar.gz')",
            # Antigravity archive_sha256 forbidden
            "INSERT INTO purges(target, engine, state, archive_sha256) VALUES ('b5', 'antigravity', 'pending', 'deadbeef')",
            # Antigravity restored_at forbidden
            "INSERT INTO purges(target, engine, state, restored_at) VALUES ('b6', 'antigravity', 'pending', '2026-12-15T00:00:00Z')",
            # Antigravity restored_by forbidden
            "INSERT INTO purges(target, engine, state, restored_by) VALUES ('b7', 'antigravity', 'pending', 'cc-mgr')",
            # Antigravity state='restored' forbidden
            "INSERT INTO purges(target, engine, state, members_json) VALUES ('b8', 'antigravity', 'restored', '[]')",
            # planned requires plan_notice_key
            "INSERT INTO purges(target, engine, state, plan_notice_key) VALUES ('b9', 'claude', 'planned', NULL)",
            # foreign:% forbids pending, planned, plan_returned
            "INSERT INTO purges(target, engine, state) VALUES ('foreign:claude:x1', 'claude', 'pending')",
            "INSERT INTO purges(target, engine, state, plan_notice_key) VALUES ('foreign:claude:x2', 'claude', 'planned', 'purge-plan:1234567890abcdef')",
            "INSERT INTO purges(target, engine, state) VALUES ('foreign:claude:x3', 'claude', 'plan_returned')",
            # deleting / purged require members_json
            "INSERT INTO purges(target, engine, state, members_json) VALUES ('b10', 'claude', 'deleting', NULL)",
            "INSERT INTO purges(target, engine, state, members_json) VALUES ('b11', 'claude', 'purged', NULL)",
        ]
        for sql in bad_cases:
            with pytest.raises(sqlite3.IntegrityError, match="CHECK constraint failed"):
                with store.write("purge") as tx:
                    tx.execute(sql)
    finally:
        store.close()


def test_purge_uses_and_history_captures_check_constraints():
    store = Store.memory()
    try:
        ensure_purge(store)

        with store.write("purge") as tx:
            tx.execute(
                "INSERT INTO purge_uses(use_id, engine, source_native_id, boot_id, state, created_at) "
                "VALUES ('u-active', 'opencode', 'ses_src', 'boot-1', 'active', '2026-12-15T00:00:00Z')"
            )
            for idx, why in enumerate(("drained", "failed_start", "engine_replied", "gate_refused", "reboot")):
                tx.execute(
                    "INSERT INTO purge_uses(use_id, engine, source_native_id, started_session, started_generation, "
                    "boot_id, state, created_at, ended_at, ended_why) "
                    "VALUES (?, 'claude', 'cc-src', 'cc-child', 1, 'boot-1', 'ended', '2026-12-15T00:00:00Z', '2026-12-15T00:05:00Z', ?)",
                    (f"u-end-{idx}", why),
                )
            tx.execute(
                "INSERT INTO history_captures(session_id, engine, engine_session_id, status, "
                "source_path, source_sha256, source_size, archive_key, body_sha256, recorded_at, recorded_by) "
                "VALUES ('agy-1', 'antigravity', 'cid-1', 'captured', "
                "'/tmp/t.pb', 'sha1', 42, 'antigravity:cid-1', 'bsha1', '2026-12-15T00:00:00Z', 'job:oc-history-capture')"
            )
            tx.execute(
                "INSERT INTO history_captures(session_id, engine, engine_session_id, status, "
                "recorded_at, recorded_by) "
                "VALUES ('agy-2', 'antigravity', NULL, 'operator_waived', '2026-12-15T00:00:00Z', 'cc-mgr')"
            )

        bad_sqls = [
            # purge_uses bad engine/state/ended_why
            "INSERT INTO purge_uses(use_id, engine, source_native_id, boot_id, state, created_at) VALUES ('p1', 'other', 's', 'b', 'active', '2026-12-15T00:00:00Z')",
            "INSERT INTO purge_uses(use_id, engine, source_native_id, boot_id, state, created_at) VALUES ('p2', 'claude', 's', 'b', 'closed', '2026-12-15T00:00:00Z')",
            "INSERT INTO purge_uses(use_id, engine, source_native_id, boot_id, state, created_at, ended_at, ended_why) VALUES ('p3', 'claude', 's', 'b', 'ended', '2026-12-15T00:00:00Z', '2026-12-15T00:01:00Z', 'timeout')",
            # active cannot have ended_at or ended_why
            "INSERT INTO purge_uses(use_id, engine, source_native_id, boot_id, state, created_at, ended_at) VALUES ('p4', 'claude', 's', 'b', 'active', '2026-12-15T00:00:00Z', '2026-12-15T00:01:00Z')",
            "INSERT INTO purge_uses(use_id, engine, source_native_id, boot_id, state, created_at, ended_why) VALUES ('p5', 'claude', 's', 'b', 'active', '2026-12-15T00:00:00Z', 'drained')",
            # ended requires both ended_at and ended_why
            "INSERT INTO purge_uses(use_id, engine, source_native_id, boot_id, state, created_at, ended_at) VALUES ('p6', 'claude', 's', 'b', 'ended', '2026-12-15T00:00:00Z', '2026-12-15T00:01:00Z')",
            "INSERT INTO purge_uses(use_id, engine, source_native_id, boot_id, state, created_at, ended_why) VALUES ('p7', 'claude', 's', 'b', 'ended', '2026-12-15T00:00:00Z', 'drained')",
            # history_captures forbids inferred status and mismatched nullability
            "INSERT INTO history_captures(session_id, engine, status, recorded_at, recorded_by) VALUES ('h1', 'antigravity', 'missing_file', '2026-12-15T00:00:00Z', 'cc-1')",
            "INSERT INTO history_captures(session_id, engine, status, source_path, source_sha256, source_size, archive_key, body_sha256, recorded_at, recorded_by) VALUES ('h2', 'antigravity', 'captured', NULL, 's', 1, 'k', 'b', '2026-12-15T00:00:00Z', 'cc-1')",
            "INSERT INTO history_captures(session_id, engine, status, source_path, source_sha256, source_size, archive_key, body_sha256, recorded_at, recorded_by) VALUES ('h3', 'antigravity', 'captured', '/p', NULL, 1, 'k', 'b', '2026-12-15T00:00:00Z', 'cc-1')",
            "INSERT INTO history_captures(session_id, engine, status, source_path, source_sha256, source_size, archive_key, body_sha256, recorded_at, recorded_by) VALUES ('h4', 'antigravity', 'captured', '/p', 's', NULL, 'k', 'b', '2026-12-15T00:00:00Z', 'cc-1')",
            "INSERT INTO history_captures(session_id, engine, status, source_path, source_sha256, source_size, archive_key, body_sha256, recorded_at, recorded_by) VALUES ('h5', 'antigravity', 'captured', '/p', 's', 1, NULL, 'b', '2026-12-15T00:00:00Z', 'cc-1')",
            "INSERT INTO history_captures(session_id, engine, status, source_path, source_sha256, source_size, archive_key, body_sha256, recorded_at, recorded_by) VALUES ('h6', 'antigravity', 'captured', '/p', 's', 1, 'k', NULL, '2026-12-15T00:00:00Z', 'cc-1')",
            "INSERT INTO history_captures(session_id, engine, status, source_path, recorded_at, recorded_by) VALUES ('h7', 'antigravity', 'operator_waived', '/p', '2026-12-15T00:00:00Z', 'cc-1')",
            "INSERT INTO history_captures(session_id, engine, status, archive_key, recorded_at, recorded_by) VALUES ('h8', 'antigravity', 'operator_waived', 'k', '2026-12-15T00:00:00Z', 'cc-1')",
        ]
        for sql in bad_sqls:
            with pytest.raises(sqlite3.IntegrityError, match="CHECK constraint failed"):
                with store.write("purge") as tx:
                    tx.execute(sql)
    finally:
        store.close()


def test_dev_roots_and_snapshots_check_constraints():
    store = Store.memory()
    try:
        ensure_dev_roots(store)
        ensure_snapshots(store)

        with store.write("dev_roots") as tx:
            tx.execute(
                "INSERT INTO dev_roots(root_path, program, kind, repo_path, state, created_by, created_at) "
                "VALUES ('/tmp/wt-a', '[ap:P10001]', 'worktree', '/tmp/repo', 'active', 'cc-1', '2026-12-15T00:00:00Z')"
            )
            tx.execute(
                "INSERT INTO dev_roots(root_path, program, kind, repo_path, state, created_by, created_at, removed_at, removed_by) "
                "VALUES ('/tmp/sc-a', '[ap:P10001]', 'scratch', NULL, 'removed', 'cc-1', '2026-12-15T00:00:00Z', "
                "'2026-12-15T01:00:00Z', 'job:oc-archive-daily')"
            )
            tx.execute(
                "INSERT INTO dev_roots(root_path, program, kind, repo_path, state, created_by, created_at) "
                "VALUES ('/tmp/cl-a', '[ap:P10001]', 'clone', NULL, 'active', 'cc-1', '2026-12-15T00:00:00Z')"
            )

        bad_dev_roots = [
            "INSERT INTO dev_roots(root_path, program, kind, repo_path, state, created_by, created_at) VALUES ('/tmp/b1', '[ap:P10001]', 'other', NULL, 'active', 'cc-1', '2026-12-15T00:00:00Z')",
            "INSERT INTO dev_roots(root_path, program, kind, repo_path, state, created_by, created_at) VALUES ('/tmp/b2', '[ap:P10001]', 'worktree', NULL, 'active', 'cc-1', '2026-12-15T00:00:00Z')",
            "INSERT INTO dev_roots(root_path, program, kind, repo_path, state, created_by, created_at) VALUES ('/tmp/b3', '[ap:P10001]', 'scratch', '/tmp/repo', 'active', 'cc-1', '2026-12-15T00:00:00Z')",
            "INSERT INTO dev_roots(root_path, program, kind, repo_path, state, created_by, created_at) VALUES ('/tmp/b4', '[ap:P10001]', 'clone', '/tmp/repo', 'active', 'cc-1', '2026-12-15T00:00:00Z')",
            "INSERT INTO dev_roots(root_path, program, kind, repo_path, state, created_by, created_at, removed_at) VALUES ('/tmp/b5', '[ap:P10001]', 'scratch', NULL, 'active', 'cc-1', '2026-12-15T00:00:00Z', '2026-12-15T01:00:00Z')",
            "INSERT INTO dev_roots(root_path, program, kind, repo_path, state, created_by, created_at, removed_by) VALUES ('/tmp/b6', '[ap:P10001]', 'scratch', NULL, 'active', 'cc-1', '2026-12-15T00:00:00Z', 'cc-1')",
            "INSERT INTO dev_roots(root_path, program, kind, repo_path, state, created_by, created_at, removed_at) VALUES ('/tmp/b7', '[ap:P10001]', 'scratch', NULL, 'removed', 'cc-1', '2026-12-15T00:00:00Z', '2026-12-15T01:00:00Z')",
            "INSERT INTO dev_roots(root_path, program, kind, repo_path, state, created_by, created_at, removed_by) VALUES ('/tmp/b8', '[ap:P10001]', 'scratch', NULL, 'removed', 'cc-1', '2026-12-15T00:00:00Z', 'cc-1')",
        ]
        for sql in bad_dev_roots:
            with pytest.raises(sqlite3.IntegrityError, match="CHECK constraint failed"):
                with store.write("dev_roots") as tx:
                    tx.execute(sql)

        with store.write("snapshots") as tx:
            for idx, (mode, scope_key) in enumerate((("program", ""), ("shelves", ""), ("scoped", "[ap:P10001],[ap:P10002]"))):
                tx.execute(
                    "INSERT INTO snapshots(handle, dock, mode, scope_key, root_uuid, created_at, created_by, etched_at) "
                    "VALUES (?, 'f5e26e71', ?, ?, NULL, '2026-12-15T00:00:00Z', 'cc-1', NULL)",
                    (f"[ap:S1000{idx}]", mode, scope_key),
                )
        with pytest.raises(sqlite3.IntegrityError, match="CHECK constraint failed"):
            with store.write("snapshots") as tx:
                tx.execute(
                    "INSERT INTO snapshots(handle, dock, mode, scope_key, created_at, created_by) "
                    "VALUES ('[ap:S99999]', 'f5e26e71', 'invalid', '', '2026-12-15T00:00:00Z', 'cc-1')"
                )
    finally:
        store.close()
