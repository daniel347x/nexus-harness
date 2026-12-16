"""Targeted tests for F2 core schemas, Store/cutover registration, X6/X12 fillers, and field_ownership.toml (Unit 7 7i-a)."""
from __future__ import annotations

import hashlib
from pathlib import Path
import sqlite3
import sys
import tomllib

import pytest

SCRIPTS_DIR = Path(__file__).resolve().parent
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

from engine import identity
from engine.dev_roots import DEV_ROOTS_SCHEMA, SCHEMA_NAME as DEV_ROOTS_SCHEMA_NAME, ensure as ensure_dev_roots
from engine.mark import schema as mark_schema
from engine.purge import (
    PURGE_SCHEMA,
    SCHEMA_NAME as PURGE_SCHEMA_NAME,
    build_f2_fillers,
    ensure as ensure_purge,
    on_purge_fence,
    on_session_close,
    reconcile_purge_uses_for_boot,
)
from engine.snapshots import SNAPSHOTS_SCHEMA, SCHEMA_NAME as SNAPSHOTS_SCHEMA_NAME, ensure as ensure_snapshots
from engine.supervision import schema as supervision_schema
from engine.state import (
    StateRefused,
    close_write_modules,
    cutover,
    messages as state_messages,
    process as state_process,
    programs as state_programs,
    reopen_write_modules,
    schema as state_schema,
    seat_write_modules,
    sessions as state_sessions,
    start_write_modules,
)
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


# ------------------------------------------------------------------ C2: F2 X6/X12 fillers & field_ownership.toml


def _seed_session(
    store: Store,
    sid: str,
    *,
    engine: str = "claude",
    role: str = "worker",
    program: str | None = None,
    program_kind: str | None = None,
    seat: str | None = None,
    holds_seat: int = 0,
    engine_session_id: str | None = None,
    generation: int = 1,
    drained_generation: int | None = None,
    close_requested_at: float | None = None,
    binding_sha256: str | None = None,
) -> None:
    with store.write("state") as tx:
        tx.execute(
            "INSERT INTO sessions ("
            "id, engine, program, role, generation, holds_seat, seat, seat_number, "
            "covered_seq, started_at, close_requested_at, engine_session_id, "
            "program_kind, drained_generation, close_on_done, binding_sha256"
            ") VALUES (?, ?, ?, ?, ?, ?, ?, ?, 0, 100.0, ?, ?, ?, ?, 0, ?)",
            (
                sid,
                engine,
                program,
                role,
                generation,
                holds_seat,
                seat,
                1 if seat else None,
                close_requested_at,
                engine_session_id,
                program_kind,
                drained_generation,
                binding_sha256,
            ),
        )


def test_load_extension_fillers_and_field_ownership_toml():
    exts = identity.load_extension_fillers()
    assert "F2" in exts.pieces
    assert exts.get_hook("F2", "X6") is on_session_close
    assert exts.get_hook("F2", "X12") is on_purge_fence
    assert exts.get_hook("F2", "X1") is None
    assert exts.get_hook("F2", "X2") is None
    assert exts.store_modules_for("F2", "X6") == frozenset({"purge"})
    assert exts.store_modules_for("F2", "X12") == frozenset({"purge"})

    # Core write-module helpers: close/seat cover X6/X12 (F2 purge + F5 supervision);
    # start also includes F3 alloc + F8 operations (X1); reopen_write_modules() covers X12 only (F2 purge).
    assert close_write_modules() == ("purge", "state", "supervision")
    assert start_write_modules() == ("alloc", "operations", "purge", "state", "supervision")
    assert seat_write_modules() == ("purge", "state", "supervision")
    assert reopen_write_modules() == ("purge", "state")

    # Factory itself returns strictly X6 and X12.
    ctx = exts.context_for("F2")
    assert ctx is not None
    built = build_f2_fillers(ctx)
    assert set(built.keys()) == {"X6", "X12"}

    # TOML parse, F2 non_session_actors, and exact 1-to-1 F2 [[fields]] match against PRAGMA table_info.
    with identity.DEFAULT_OWNERSHIP_CONFIG.open("rb") as fh:
        data = tomllib.load(fh)
    assert isinstance(data["message_key_families"], list)
    f2_rows = [r for r in data["extension_fillers"] if r["piece"] == "F2"]
    assert len(f2_rows) == 1
    assert f2_rows[0]["factory"] == "engine.purge.fillers:build_f2_fillers"
    assert f2_rows[0]["interfaces"] == ["X6", "X12"]
    assert f2_rows[0]["store_modules"] == ["purge"]

    actors = identity.load_non_session_actors(identity.DEFAULT_OWNERSHIP_CONFIG)
    assert set(actors["oc-history-sweep.service"]["acts"]) == {"own_failure", "notice", "purge_sweep"}
    assert set(actors["oc-history-capture.service"]["acts"]) == {"own_failure", "history_capture"}
    assert set(actors["oc-engine-retention.service"]["acts"]) == {"own_failure", "drop_body"}
    assert set(actors["oc-archive-daily.service"]["acts"]) == {
        "own_failure", "notice", "dev_artifacts_clean", "archive_target", "archive_program",
    }

    f2_tables = {
        "purges": "engine.purge.purges",
        "purge_uses": "engine.purge.purge_uses",
        "history_captures": "engine.purge.history_captures",
        "dev_roots": "engine.dev_roots.dev_roots",
        "snapshots": "engine.snapshots.snapshots",
    }
    f2_fields = [r for r in data["fields"] if r["table"] in f2_tables]
    declared_pairs: set[tuple[str, str]] = set()
    for row in f2_fields:
        assert row["plane"] == "managed"
        assert row["block"] == f2_tables[row["table"]]
        assert row["field"] == row["column"]
        assert row["owner_script"].strip()
        assert row["moment"].strip()
        pair = (row["table"], row["column"])
        assert pair not in declared_pairs, f"duplicate F2 field row: {pair}"
        declared_pairs.add(pair)

    store = Store.memory()
    try:
        ensure_purge(store)
        ensure_dev_roots(store)
        ensure_snapshots(store)
        actual_pairs: set[tuple[str, str]] = set()
        for tbl in f2_tables:
            for col in store.read(f"PRAGMA table_info({tbl})"):
                actual_pairs.add((tbl, col["name"]))
        assert declared_pairs == actual_pairs
        assert len(declared_pairs) == 54
    finally:
        store.close()


def test_x6_inserts_purges_pending_via_real_closes_and_writes_zero_purge_uses():
    store = Store.memory()
    try:
        state_schema.ensure(store)
        ensure_purge(store)
        supervision_schema.ensure(store)
        primary_binding = "bind-primary-x6"
        primary_env = {
            "CC_CONTEXT_SESSION": "cc-primary",
            "CC_CONTEXT_GENERATION": "1",
            "CC_CONTEXT_BINDING": primary_binding,
        }
        _seed_session(
            store,
            "cc-primary",
            engine="claude",
            role="primary",
            seat="role:primary",
            holds_seat=1,
            binding_sha256=hashlib.sha256(primary_binding.encode("utf-8")).hexdigest(),
        )
        _seed_session(store, "cc-worker", engine="claude", role="worker")
        _seed_session(store, "ses_oc1", engine="opencode", role="worker")
        _seed_session(store, "agy-with-cid", engine="antigravity", role="worker", engine_session_id="conv-abc")
        _seed_session(store, "agy-null-cid", engine="antigravity", role="worker", engine_session_id=None)

        # Pre-seed an existing purge row on ses_oc1 (withdrawn) to prove ON CONFLICT(target) DO NOTHING.
        with store.write("purge") as tx:
            tx.execute(
                "INSERT INTO purges(target, engine, engine_session_id, state, plan_count, why) "
                "VALUES ('ses_oc1', 'opencode', 'ses_oc1', 'withdrawn', 2, 'kept')"
            )

        # Close via real sessions.request_close (attested primary caller) and close_failed_start.
        with store.write(close_write_modules()) as tx:
            state_sessions.request_close(tx, session="cc-worker", by="cc-primary", env=primary_env, now=200.0)
            state_sessions.request_close(tx, session="ses_oc1", by="cc-primary", env=primary_env, now=201.0)
            state_sessions.close_failed_start(tx, session="agy-with-cid", now=202.0)
            state_sessions.close_failed_start(tx, session="agy-null-cid", now=203.0)

        rows = {r["target"]: dict(r) for r in store.read("SELECT * FROM purges")}
        assert rows["cc-worker"]["engine"] == "claude"
        assert rows["cc-worker"]["engine_session_id"] == "cc-worker"
        assert rows["cc-worker"]["state"] == "pending"
        assert rows["cc-worker"]["plan_count"] == 0

        # Existing row was not overwritten.
        assert rows["ses_oc1"]["state"] == "withdrawn"
        assert rows["ses_oc1"]["plan_count"] == 2
        assert rows["ses_oc1"]["why"] == "kept"

        # Antigravity preserves both non-null engine_session_id and NULL engine_session_id.
        assert rows["agy-with-cid"]["engine"] == "antigravity"
        assert rows["agy-with-cid"]["engine_session_id"] == "conv-abc"
        assert rows["agy-with-cid"]["state"] == "pending"
        assert rows["agy-null-cid"]["engine"] == "antigravity"
        assert rows["agy-null-cid"]["engine_session_id"] is None
        assert rows["agy-null-cid"]["state"] == "pending"

        # X6 writes ZERO purge_uses rows.
        assert store.read("SELECT * FROM purge_uses") == []

        # Missing session row refuses loudly.
        with pytest.raises(StateRefused) as exc_info:
            with store.write(("purge", "state")) as tx:
                on_session_close(tx, session="no-such-session")
        assert exc_info.value.code == "no_session_row"
    finally:
        store.close()


def test_x12_fences_strictly_on_deleting_and_readonly_inside_mark_tx():
    store = Store.memory()
    try:
        state_schema.ensure(store)
        ensure_purge(store)
        mark_schema.ensure(store)

        with store.write("state") as tx:
            tx.execute(
                "INSERT INTO programs(id, kind, lifecycle, started_at, started_by, excluded_families) "
                "VALUES ('[ap:P20001]', 'full', 'sealed', 10.0, 'cc-primary', '[]')"
            )
            tx.execute(
                "INSERT INTO programs(id, kind, lifecycle, started_at, started_by, excluded_families) "
                "VALUES ('[ap:P20002]', 'full', 'sealed', 10.0, 'cc-primary', '[]')"
            )
        primary_binding = "bind-primary-x12"
        primary_env = {
            "CC_CONTEXT_SESSION": "cc-primary",
            "CC_CONTEXT_GENERATION": "1",
            "CC_CONTEXT_BINDING": primary_binding,
        }
        _seed_session(
            store,
            "cc-primary",
            engine="claude",
            role="primary",
            seat="role:primary",
            holds_seat=1,
            binding_sha256=hashlib.sha256(primary_binding.encode("utf-8")).hexdigest(),
        )
        _seed_session(store, "agy-owner-1", engine="antigravity", program="[ap:P20001]", engine_session_id="conv-shared")
        _seed_session(store, "agy-owner-2", engine="antigravity", program="[ap:P20002]", engine_session_id="conv-shared")
        _seed_session(store, "cc-other", engine="claude", program="[ap:P20002]")

        # Non-deleting states MUST NOT block session_fence or program_fence.
        for state_name, extra in (
            ("pending", {}),
            ("planned", {"plan_notice_key": "purge-plan:0123456789abcdef"}),
            ("withdrawn", {}),
            ("plan_returned", {}),
            ("purged", {"members_json": "[]"}),
        ):
            with store.write("purge") as tx:
                tx.execute("DELETE FROM purges")
                tx.execute(
                    "INSERT INTO purges(target, engine, engine_session_id, state, plan_count, plan_notice_key, members_json) "
                    "VALUES ('agy-owner-1', 'antigravity', 'conv-shared', ?, 0, ?, ?)",
                    (state_name, extra.get("plan_notice_key"), extra.get("members_json")),
                )
            with store.write("mark") as tx:
                on_purge_fence(tx, phase="session_fence", session="agy-owner-1")
                on_purge_fence(tx, phase="session_fence", session="agy-owner-2")
                on_purge_fence(tx, phase="program_fence", program="[ap:P20001]")
                on_purge_fence(tx, phase="program_fence", program="[ap:P20002]")

        # Transition agy-owner-1 to deleting: BOTH agy-owner-1 AND sibling agy-owner-2 (via purges_native_idx) refuse!
        with store.write("purge") as tx:
            tx.execute(
                "UPDATE purges SET state = 'deleting', members_json = '[\"/tmp/c.db\"]' WHERE target = 'agy-owner-1'"
            )

        # Strictly read-only inside Store.write("mark"): raises purge_in_progress, NEVER WriteRefused!
        with store.write("mark") as tx:
            with pytest.raises(StateRefused) as e1:
                on_purge_fence(tx, phase="session_fence", session="agy-owner-1")
            assert e1.value.code == "purge_in_progress"
            with pytest.raises(StateRefused) as e2:
                on_purge_fence(tx, phase="session_fence", session="agy-owner-2")
            assert e2.value.code == "purge_in_progress"
            with pytest.raises(StateRefused) as e3:
                on_purge_fence(tx, phase="program_fence", program="[ap:P20001]")
            assert e3.value.code == "purge_in_progress"
            with pytest.raises(StateRefused) as e4:
                on_purge_fence(tx, phase="program_fence", program="[ap:P20002]")
            assert e4.value.code == "purge_in_progress"
            # Unrelated session passes cleanly inside Store.write("mark") and can write mark_marks.
            on_purge_fence(tx, phase="session_fence", session="cc-other")
            tx.execute(
                "INSERT INTO mark_marks(subject, kind, value, meta_json, set_at) "
                "VALUES ('session:cc-other', 'keep', '', '{}', 50.0)"
            )

        # Real core programs.reopen and messages gone: ring invoke X12 and refuse purge_in_progress.
        with pytest.raises(StateRefused) as e_reopen:
            with store.write(reopen_write_modules()) as tx:
                state_programs.reopen(tx, id="[ap:P20001]", caller="cc-primary", env=primary_env)
        assert e_reopen.value.code == "purge_in_progress"

        with pytest.raises(StateRefused) as e_ring:
            with store.write(("purge", "state")) as tx:
                state_messages.insert_message(
                    tx,
                    sender="cc-primary",
                    to="cc-other",
                    kind="ring",
                    key="ring-purge-test",
                    delivery="steer",
                    wake="gone:agy-owner-2",
                    body="watch",
                    now=210.0,
                )
        assert e_ring.value.code == "purge_in_progress"
    finally:
        store.close()


def test_x12_purge_uses_lifecycle_and_boot_reconciliation(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    boot_file = tmp_path / "boot_id"
    boot_file.write_text("boot-alpha\n", encoding="utf-8")
    monkeypatch.setattr(state_process, "BOOT_ID_PATH", boot_file)

    store = Store.memory()
    try:
        state_schema.ensure(store)
        ensure_purge(store)

        # 1) OpenCode pre_effect through real sessions.pre_effect_start -> active purge_uses row.
        with store.write(start_write_modules()) as tx:
            state_sessions.pre_effect_start(
                tx,
                start_key="oc-fork-1",
                engine="opencode",
                native_source="ses_src_1",
                now=1000.0,
            )
            state_sessions.pre_effect_start(
                tx,
                start_key="oc-fork-2",
                engine="opencode",
                native_source="ses_src_2",
                now=1001.0,
            )
            state_sessions.pre_effect_start(
                tx,
                start_key="oc-fork-3",
                engine="opencode",
                native_source="ses_src_3",
                now=1002.0,
            )

        # Deleting source refuses pre_effect and start with purge_in_progress.
        with store.write("purge") as tx:
            tx.execute(
                "INSERT INTO purges(target, engine, engine_session_id, state, plan_count, members_json) "
                "VALUES ('ses_del', 'opencode', 'ses_del', 'deleting', 1, '[]')"
            )
        with pytest.raises(StateRefused) as e_pre:
            with store.write(start_write_modules()) as tx:
                state_sessions.pre_effect_start(
                    tx, start_key="oc-del", engine="opencode", native_source="ses_del", now=1003.0
                )
        assert e_pre.value.code == "purge_in_progress"

        # 2) OpenCode outcomes: created -> engine_replied (+ started_session), error -> engine_replied, refused:* -> gate_refused.
        with store.write("purge") as tx:
            on_purge_fence(tx, phase="outcome", session="ses_new_1", start_key="oc-fork-1", outcome="created", now=1010.0)
            on_purge_fence(tx, phase="outcome", session=None, start_key="oc-fork-2", outcome="error", now=1011.0)
            on_purge_fence(
                tx, phase="outcome", session="ses_ref_3", start_key="oc-fork-3", outcome="refused:x11_denied", now=1012.0
            )
            # 0-row match on already-ended start_key does not raise.
            on_purge_fence(tx, phase="outcome", session="ses_new_1", start_key="oc-fork-1", outcome="created", now=1013.0)

        uses = {r["use_id"]: dict(r) for r in store.read("SELECT * FROM purge_uses")}
        assert uses["oc-fork-1"]["state"] == "ended"
        assert uses["oc-fork-1"]["ended_why"] == "engine_replied"
        assert uses["oc-fork-1"]["started_session"] == "ses_new_1"
        assert uses["oc-fork-1"]["boot_id"] == "boot-alpha"
        assert uses["oc-fork-2"]["state"] == "ended"
        assert uses["oc-fork-2"]["ended_why"] == "engine_replied"
        assert uses["oc-fork-2"]["started_session"] is None
        assert uses["oc-fork-3"]["state"] == "ended"
        assert uses["oc-fork-3"]["ended_why"] == "gate_refused"
        assert uses["oc-fork-3"]["started_session"] == "ses_ref_3"

        # Missing start_key on OpenCode outcome refuses invalid_argument (zero fuzzy scan).
        for bad_out in ("created", "error", "refused:x11"):
            with pytest.raises(StateRefused) as e_miss:
                with store.write("purge") as tx:
                    on_purge_fence(tx, phase="outcome", session="s", start_key=None, outcome=bad_out, now=1015.0)
            assert e_miss.value.code == "invalid_argument"

        # 3) Claude/Neon start requires explicit integer generation (None/bool/0 refused loudly).
        for bad_gen in (None, True, False, 0, -1):
            with pytest.raises(StateRefused) as e_gen:
                with store.write("purge") as tx:
                    on_purge_fence(
                        tx,
                        phase="start",
                        session="cc-child",
                        engine="claude",
                        source="cc-src",
                        generation=bad_gen,  # type: ignore[arg-type]
                        now=1020.0,
                    )
            assert e_gen.value.code == "invalid_argument"

        with store.write("purge") as tx:
            on_purge_fence(
                tx, phase="start", session="cc-child", engine="claude", source="cc-src", generation=1, now=1020.0
            )
            on_purge_fence(
                tx, phase="start", session="cc-child", engine="claude", source="cc-src", generation=2, now=1021.0
            )
            on_purge_fence(
                tx, phase="start", session="agy-fail", engine="antigravity", source="cid-src", generation=1, now=1022.0
            )
            on_purge_fence(
                tx, phase="start", session="cc-boot", engine="claude", source="cc-src2", generation=1, now=1023.0
            )

        # Drain generation 1 ends only gen <= 1, leaving gen 2 active.
        with store.write("purge") as tx:
            on_purge_fence(tx, phase="outcome", session="cc-child", outcome="drained", generation=1, now=1030.0)
            on_purge_fence(tx, phase="outcome", session="agy-fail", outcome="failed_start", now=1031.0)

        uses = {r["use_id"]: dict(r) for r in store.read("SELECT * FROM purge_uses")}
        assert uses["cc-child:1"]["state"] == "ended" and uses["cc-child:1"]["ended_why"] == "drained"
        assert uses["cc-child:2"]["state"] == "active"
        assert uses["agy-fail:1"]["state"] == "ended" and uses["agy-fail:1"]["ended_why"] == "failed_start"
        assert uses["cc-boot:1"]["state"] == "active"

        # 4) reconcile_purge_uses_for_boot ends ONLY boot_id != current_boot_id as 'reboot'.
        # Even if cc-child has drained_generation = 2 in sessions, same-boot reconcile MUST NOT touch it!
        _seed_session(store, "cc-child", engine="claude", generation=2, drained_generation=2)
        with store.write(("purge", "state")) as tx:
            assert reconcile_purge_uses_for_boot(tx, current_boot_id="boot-alpha", now="2026-12-15T18:00:00Z") == 0
        uses_same_boot = {r["use_id"]: dict(r) for r in store.read("SELECT * FROM purge_uses")}
        assert uses_same_boot["cc-child:2"]["state"] == "active"
        assert uses_same_boot["cc-boot:1"]["state"] == "active"

        # After reboot (boot-beta), both active rows from boot-alpha end as 'reboot'.
        with store.write(("purge", "state")) as tx:
            assert reconcile_purge_uses_for_boot(tx, current_boot_id="boot-beta", now="2026-12-15T19:00:00Z") == 2
        uses_after_boot = {r["use_id"]: dict(r) for r in store.read("SELECT * FROM purge_uses")}
        assert uses_after_boot["cc-child:2"]["state"] == "ended" and uses_after_boot["cc-child:2"]["ended_why"] == "reboot"
        assert uses_after_boot["cc-boot:1"]["state"] == "ended" and uses_after_boot["cc-boot:1"]["ended_why"] == "reboot"

        # Unknown phase / unknown outcome / unreadable boot_id refuse loudly.
        with pytest.raises(StateRefused) as e_ph:
            with store.write("purge") as tx:
                on_purge_fence(tx, phase="mystery")
        assert e_ph.value.code == "invalid_argument"

        with pytest.raises(StateRefused) as e_out:
            with store.write("purge") as tx:
                on_purge_fence(tx, phase="outcome", session="cc-child", outcome="guessed")
        assert e_out.value.code == "invalid_argument"

        monkeypatch.setattr(state_process, "BOOT_ID_PATH", tmp_path / "missing_boot_id")
        with pytest.raises(StateRefused) as e_boot:
            with store.write("purge") as tx:
                on_purge_fence(
                    tx, phase="start", session="cc-noboot", engine="claude", source="cc-src", generation=1, now=1040.0
                )
        assert e_boot.value.code == "boot_id_unavailable"
    finally:
        store.close()

