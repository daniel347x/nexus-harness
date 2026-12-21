"""Targeted tests for F2 Room readers and widened Room.trim_facts (Unit 7 7i-a)."""
from __future__ import annotations

from pathlib import Path
import sys

import pytest

SCRIPTS_DIR = Path(__file__).resolve().parent
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

from engine.dev_roots import ensure as ensure_dev_roots
from engine.mark import schema as mark_schema
from engine.purge import ensure as ensure_purge
from engine.room import Room
from engine.snapshots import ensure as ensure_snapshots
from engine.state import process as state_process, schema as state_schema
from engine.store import Store


def _make_full_f2_store() -> Store:
    store = Store.memory()
    state_schema.ensure(store)
    mark_schema.ensure(store)
    ensure_purge(store)
    ensure_dev_roots(store)
    ensure_snapshots(store)
    return store


def _seed_session(
    store: Store,
    sid: str,
    *,
    engine: str = "claude",
    role: str = "worker",
    program: str | None = None,
    program_kind: str | None = None,
    engine_session_id: str | None = None,
    close_requested_at: float | None = None,
    live_state: str = "running",
    last_activity_at: float | None = None,
    transcript_path: str | None = None,
    run_dir: str | None = None,
    run_scope: str | None = None,
    pid: int | None = None,
    pid_start: int | None = None,
    boot_id: str | None = None,
    generation: int = 1,
    drained_generation: int | None = None,
) -> None:
    with store.write("state") as tx:
        tx.execute(
            "INSERT INTO sessions ("
            "id, engine, program, role, generation, pid, pid_start, boot_id, "
            "holds_seat, covered_seq, started_at, close_requested_at, "
            "engine_session_id, program_kind, transcript_path, run_dir, run_scope, "
            "drained_generation, close_on_done, live_state, last_activity_at"
            ") VALUES (?, ?, ?, ?, ?, ?, ?, ?, 0, 0, 100.0, ?, ?, ?, ?, ?, ?, ?, 0, ?, ?)",
            (
                sid,
                engine,
                program,
                role,
                generation,
                pid,
                pid_start,
                boot_id,
                close_requested_at,
                engine_session_id,
                program_kind,
                transcript_path,
                run_dir,
                run_scope,
                drained_generation,
                live_state,
                last_activity_at,
            ),
        )


def test_f2_room_readers_absent_tables_fail_closed_unknown_coverage():
    store = Store.memory()
    try:
        state_schema.ensure(store)
        mark_schema.ensure(store)
        _seed_session(store, "cc-1", engine="claude", program_kind="freestanding")
        room = Room.over(store)

        calls = [
            room.purge("cc-1"),
            room.purges_active(),
            room.purges_by_native("claude", "cc-1"),
            room.purge_uses_active("claude", "cc-1"),
            room.history_capture("cc-1"),
            room.history_captures_by_native("antigravity", "cid-1"),
            room.dev_roots(program="[ap:P10001]"),
            room.dev_roots(root_path="/tmp/wt1"),
            room.snapshots("f5e26e71", "program", ""),
            room.snapshot("[ap:S10001]"),
            room.trim_facts("cc-1"),
        ]
        for ans in calls:
            assert ans["ok"] is False
            assert ans["code"] == "unknown_coverage"
    finally:
        store.close()


def test_purges_and_history_capture_room_readers_pagination_null_refusal_and_tx():
    store = _make_full_f2_store()
    try:
        room = Room.over(store)

        # Absent PK lookups return not_found; blank arguments return invalid_argument.
        assert room.purge("missing")["code"] == "not_found"
        assert room.purge("   ")["code"] == "invalid_argument"
        assert room.history_capture("missing")["code"] == "not_found"
        assert room.history_capture("")["code"] == "invalid_argument"

        # Null/empty refusal on native readers (NULL rows never grouped).
        for fn in (room.purges_by_native, room.purge_uses_active, room.history_captures_by_native):
            assert fn("antigravity", None)["code"] == "invalid_argument"  # type: ignore[arg-type]
            assert fn("antigravity", "")["code"] == "invalid_argument"
            assert fn("antigravity", "   ")["code"] == "invalid_argument"
            assert fn("unknown", "cid-1")["code"] == "invalid_argument"

        with store.write("purge") as tx:
            # Seed all 7 states plus NULL engine_session_id rows.
            tx.execute(
                "INSERT INTO purges(target, engine, engine_session_id, state, plan_count, members_json) "
                "VALUES ('cc-del', 'claude', 'cc-del', 'deleting', 1, '[\"/tmp/x\"]')"
            )
            tx.execute(
                "INSERT INTO purges(target, engine, engine_session_id, state, plan_count) "
                "VALUES ('agy-p1', 'antigravity', 'cid-shared', 'pending', 0)"
            )
            tx.execute(
                "INSERT INTO purges(target, engine, engine_session_id, state, plan_count) "
                "VALUES ('agy-p2', 'antigravity', 'cid-shared', 'pending', 0)"
            )
            tx.execute(
                "INSERT INTO purges(target, engine, engine_session_id, state, plan_count) "
                "VALUES ('agy-null', 'antigravity', NULL, 'pending', 0)"
            )
            tx.execute(
                "INSERT INTO purges(target, engine, engine_session_id, state, plan_count, plan_notice_key) "
                "VALUES ('ses_pl', 'opencode', 'ses_pl', 'planned', 2, 'purge-plan:0123456789abcdef')"
            )
            tx.execute(
                "INSERT INTO purges(target, engine, engine_session_id, state, plan_count, why) "
                "VALUES ('cc-ret', 'claude', 'cc-ret', 'plan_returned', 1, 'plan_notice_returned:closed')"
            )
            tx.execute(
                "INSERT INTO purges(target, engine, engine_session_id, state, plan_count, why) "
                "VALUES ('cc-wd', 'claude', 'cc-wd', 'withdrawn', 1, 'kept')"
            )
            tx.execute(
                "INSERT INTO purges(target, engine, engine_session_id, state, plan_count, members_json) "
                "VALUES ('agy-done', 'antigravity', 'cid-done', 'purged', 1, '[]')"
            )
            tx.execute(
                "INSERT INTO purges(target, engine, engine_session_id, state, plan_count, members_json, restored_at, restored_by) "
                "VALUES ('cc-rest', 'claude', 'cc-rest', 'restored', 1, '[]', '2026-12-15T01:00:00Z', 'cc-mgr')"
            )
            tx.execute(
                "INSERT INTO purge_uses(use_id, engine, source_native_id, started_session, started_generation, boot_id, state, created_at) "
                "VALUES ('u-1', 'antigravity', 'cid-shared', 'agy-child', 1, 'boot-1', 'active', '2026-12-15T00:00:00Z')"
            )
            tx.execute(
                "INSERT INTO purge_uses(use_id, engine, source_native_id, started_session, started_generation, boot_id, state, created_at, ended_at, ended_why) "
                "VALUES ('u-2', 'antigravity', 'cid-shared', 'agy-old', 1, 'boot-1', 'ended', '2026-12-15T00:00:00Z', '2026-12-15T00:05:00Z', 'drained')"
            )
            tx.execute(
                "INSERT INTO history_captures(session_id, engine, engine_session_id, status, "
                "source_path, source_sha256, source_size, archive_key, body_sha256, recorded_at, recorded_by) "
                "VALUES ('agy-p1', 'antigravity', 'cid-shared', 'captured', '/tmp/t1', 'sha1', 10, 'antigravity:cid-shared', 'bsha1', '2026-12-15T00:00:00Z', 'job:oc-history-capture')"
            )
            tx.execute(
                "INSERT INTO history_captures(session_id, engine, engine_session_id, status, recorded_at, recorded_by) "
                "VALUES ('agy-null', 'antigravity', NULL, 'operator_waived', '2026-12-15T00:00:00Z', 'cc-mgr')"
            )

            # In-transaction tx= visibility before commit!
            in_tx = room.purge("cc-del", tx=tx)
            assert in_tx["ok"] and in_tx["data"]["state"] == "deleting"
            assert len(room.purges_by_native("antigravity", "cid-shared", tx=tx)["items"]) == 2
            assert len(room.purge_uses_active("antigravity", "cid-shared", tx=tx)["items"]) == 1
            assert room.history_capture("agy-p1", tx=tx)["data"]["status"] == "captured"
            assert len(room.history_captures_by_native("antigravity", "cid-shared", tx=tx)["items"]) == 1

        # Keyset pagination of purges_active (7 active rows; purged & restored excluded).
        collected: list[tuple[str, str]] = []
        cursor = None
        pages = 0
        while True:
            page = room.purges_active(limit=2, cursor=cursor)
            assert page["ok"] is True
            pages += 1
            collected.extend((it["state"], it["target"]) for it in page["items"])
            if not page["has_more"]:
                assert page["next_cursor"] is None
                break
            assert page["next_cursor"] is not None
            cursor = page["next_cursor"]
        assert pages == 4
        assert collected == [
            ("deleting", "cc-del"),
            ("pending", "agy-null"),
            ("pending", "agy-p1"),
            ("pending", "agy-p2"),
            ("plan_returned", "cc-ret"),
            ("planned", "ses_pl"),
            ("withdrawn", "cc-wd"),
        ]

        # Limit & cursor validation.
        assert room.purges_active(limit=0)["code"] == "invalid_argument"
        assert room.purges_active(limit=501)["code"] == "invalid_argument"
        assert room.purges_active(limit=True)["code"] == "invalid_argument"  # type: ignore[arg-type]
        assert room.purges_active(cursor="not-a-valid-cursor")["code"] == "invalid_argument"

        # Native lookups return exact non-null cohort only.
        nat_p = room.purges_by_native("antigravity", "cid-shared")
        assert nat_p["ok"] and [r["target"] for r in nat_p["items"]] == ["agy-p1", "agy-p2"]
        nat_u = room.purge_uses_active("antigravity", "cid-shared")
        assert nat_u["ok"] and [r["use_id"] for r in nat_u["items"]] == ["u-1"]
        nat_hc = room.history_captures_by_native("antigravity", "cid-shared")
        assert nat_hc["ok"] and [r["session_id"] for r in nat_hc["items"]] == ["agy-p1"]
    finally:
        store.close()


def test_dev_roots_and_snapshots_room_readers():
    store = _make_full_f2_store()
    try:
        room = Room.over(store)

        # Unbounded dev_roots calls MUST be refused.
        assert room.dev_roots()["code"] == "invalid_argument"
        assert room.dev_roots(state="active")["code"] == "invalid_argument"
        assert room.dev_roots(program="[ap:P10001]", state="bad")["code"] == "invalid_argument"
        assert room.dev_roots(program="[ap:P10001]", limit=501)["code"] == "invalid_argument"
        assert room.dev_roots(program="not-an-ap")["code"] == "invalid_argument"

        with store.write("dev_roots") as tx:
            tx.execute(
                "INSERT INTO dev_roots(root_path, program, kind, repo_path, state, created_by, created_at) "
                "VALUES ('/tmp/wt-1', '[ap:P10001]', 'worktree', '/tmp/repo', 'active', 'cc-1', '2026-12-15T00:00:00Z')"
            )
            tx.execute(
                "INSERT INTO dev_roots(root_path, program, kind, repo_path, state, created_by, created_at, removed_at, removed_by) "
                "VALUES ('/tmp/sc-1', '[ap:P10001]', 'scratch', NULL, 'removed', 'cc-1', '2026-12-15T00:00:00Z', '2026-12-15T01:00:00Z', 'job:oc-archive-daily')"
            )
            tx.execute(
                "INSERT INTO dev_roots(root_path, program, kind, repo_path, state, created_by, created_at) "
                "VALUES ('/tmp/cl-2', '[ap:P20002]', 'clone', NULL, 'active', 'cc-2', '2026-12-15T00:00:00Z')"
            )
            assert len(room.dev_roots(root_path="/tmp/wt-1", tx=tx)["items"]) == 1

        by_prog = room.dev_roots(program="[ap:P10001]")
        assert by_prog["ok"] and [r["root_path"] for r in by_prog["items"]] == ["/tmp/wt-1", "/tmp/sc-1"]
        by_prog_active = room.dev_roots(program="[ap:P10001]", state="active")
        assert by_prog_active["ok"] and [r["root_path"] for r in by_prog_active["items"]] == ["/tmp/wt-1"]
        by_pk = room.dev_roots(root_path="/tmp/wt-1")
        assert by_pk["ok"] and len(by_pk["items"]) == 1 and by_pk["items"][0]["repo_path"] == "/tmp/repo"
        by_pk_mismatch = room.dev_roots(root_path="/tmp/wt-1", state="removed")
        assert by_pk_mismatch["ok"] and by_pk_mismatch["items"] == []

        # Snapshots readers.
        assert room.snapshot("[ap:S10001]")["code"] == "not_found"
        assert room.snapshot("not-an-ap")["code"] == "invalid_argument"
        assert room.snapshots("f5e26e71", "bad-mode")["code"] == "invalid_argument"
        assert room.snapshots("f5e26e71", "program", limit=501)["code"] == "invalid_argument"
        assert room.snapshots("", "program")["code"] == "invalid_argument"

        with store.write("snapshots") as tx:
            tx.execute(
                "INSERT INTO snapshots(handle, dock, mode, scope_key, root_uuid, created_at, created_by, etched_at) "
                "VALUES ('[ap:S10001]', 'f5e26e71', 'program', '', 'uuid-1', '2026-12-15T00:00:00Z', 'cc-1', '2026-12-15T00:00:05Z')"
            )
            tx.execute(
                "INSERT INTO snapshots(handle, dock, mode, scope_key, root_uuid, created_at, created_by, etched_at) "
                "VALUES ('[ap:S10002]', 'f5e26e71', 'program', '', NULL, '2026-12-15T01:00:00Z', 'cc-1', NULL)"
            )
            tx.execute(
                "INSERT INTO snapshots(handle, dock, mode, scope_key, root_uuid, created_at, created_by, etched_at) "
                "VALUES ('[ap:S10003]', 'f5e26e71', 'scoped', '[ap:P10001],[ap:P20002]', 'uuid-3', '2026-12-15T02:00:00Z', 'cc-1', '2026-12-15T02:00:02Z')"
            )
            assert room.snapshot("[ap:S10001]", tx=tx)["data"]["root_uuid"] == "uuid-1"

        snaps = room.snapshots("f5e26e71", "program")
        assert snaps["ok"] and [s["handle"] for s in snaps["items"]] == ["[ap:S10002]", "[ap:S10001]"]
        scoped = room.snapshots("f5e26e71", "scoped", "[ap:P10001],[ap:P20002]")
        assert scoped["ok"] and [s["handle"] for s in scoped["items"]] == ["[ap:S10003]"]
        one = room.snapshot("[ap:S10002]")
        assert one["ok"] and one["data"]["root_uuid"] is None
    finally:
        store.close()


def test_dev_roots_and_snapshots_keyset_pagination_and_cursor_validation():
    from engine.room import _cursor

    store = _make_full_f2_store()
    try:
        room = Room.over(store)
        with store.write("dev_roots") as tx:
            for idx in range(5):
                tx.execute(
                    "INSERT INTO dev_roots(root_path, program, kind, repo_path, state, created_by, created_at) "
                    "VALUES (?, '[ap:P90001]', 'scratch', NULL, 'active', 'cc-1', '2026-12-15T00:00:00Z')",
                    (f"/tmp/act-{idx:02d}",),
                )
            for idx in range(3):
                tx.execute(
                    "INSERT INTO dev_roots("
                    "root_path, program, kind, repo_path, state, created_by, created_at, removed_at, removed_by"
                    ") VALUES (?, '[ap:P90001]', 'scratch', NULL, 'removed', 'cc-1', '2026-12-15T00:00:00Z', '2026-12-15T01:00:00Z', 'cc-1')",
                    (f"/tmp/rem-{idx:02d}",),
                )
            # In-tx pagination visibility before commit.
            p1_tx = room.dev_roots(program="[ap:P90001]", state="active", limit=2, tx=tx)
            assert p1_tx["ok"] is True and p1_tx["has_more"] is True and p1_tx["next_cursor"] is not None
            p2_tx = room.dev_roots(
                program="[ap:P90001]", state="active", limit=2, cursor=p1_tx["next_cursor"], tx=tx
            )
            assert p2_tx["ok"] is True and [r["root_path"] for r in p2_tx["items"]] == ["/tmp/act-02", "/tmp/act-03"]

        # Active-only pagination (5 rows, limit=2 -> 3 pages).
        seen_active: list[str] = []
        cursor = None
        pages = 0
        while True:
            page = room.dev_roots(program="[ap:P90001]", state="active", limit=2, cursor=cursor)
            assert page["ok"] is True
            pages += 1
            seen_active.extend(r["root_path"] for r in page["items"])
            if not page["has_more"]:
                assert page["next_cursor"] is None
                break
            assert page["next_cursor"] is not None and page["next_cursor"] != cursor
            cursor = page["next_cursor"]
        assert pages == 3
        assert seen_active == [f"/tmp/act-{i:02d}" for i in range(5)]

        # All-state pagination (5 active + 3 removed = 8 rows, limit=3 -> 3 pages in (state ASC, root_path ASC)).
        seen_all: list[tuple[str, str]] = []
        cursor = None
        pages = 0
        while True:
            page = room.dev_roots(program="[ap:P90001]", limit=3, cursor=cursor)
            assert page["ok"] is True
            pages += 1
            seen_all.extend((r["state"], r["root_path"]) for r in page["items"])
            if not page["has_more"]:
                assert page["next_cursor"] is None
                break
            assert page["next_cursor"] is not None and page["next_cursor"] != cursor
            cursor = page["next_cursor"]
        assert pages == 3
        assert seen_all == [
            *[("active", f"/tmp/act-{i:02d}") for i in range(5)],
            *[("removed", f"/tmp/rem-{i:02d}") for i in range(3)],
        ]

        # Invalid cursors refused cleanly on dev_roots.
        first_active = room.dev_roots(program="[ap:P90001]", state="active", limit=2)["next_cursor"]
        assert first_active is not None
        assert room.dev_roots(program="[ap:P90001]", state="active", cursor="bad-cursor")["code"] == "invalid_argument"
        assert room.dev_roots(program="[ap:P90001]", state="active", cursor="")["code"] == "invalid_argument"
        assert room.dev_roots(program="[ap:P90001]", state="removed", cursor=first_active)["code"] == "invalid_argument"
        assert room.dev_roots(root_path="/tmp/act-00", cursor=first_active)["code"] == "invalid_argument"
        assert room.dev_roots(
            program="[ap:P90001]", cursor=_cursor("purges_active", ["pending", "cc-1"])
        )["code"] == "invalid_argument"
        assert room.dev_roots(
            program="[ap:P90001]", cursor=_cursor("dev_roots", ["bogus", "/tmp/x"])
        )["code"] == "invalid_argument"
        assert room.dev_roots(
            program="[ap:P90001]", cursor=_cursor("dev_roots", ["active", ""])
        )["code"] == "invalid_argument"

        # Snapshots pagination across tied created_at values (ORDER BY created_at DESC, handle ASC).
        snap_rows = [
            ("[ap:SN0001]", "2026-12-15T02:00:00Z"),
            ("[ap:SN0002]", "2026-12-15T02:00:00Z"),
            ("[ap:SN0003]", "2026-12-15T02:00:00Z"),
            ("[ap:SN0004]", "2026-12-15T01:00:00Z"),
            ("[ap:SN0005]", "2026-12-15T00:00:00Z"),
        ]
        with store.write("snapshots") as tx:
            for handle, ts in snap_rows:
                tx.execute(
                    "INSERT INTO snapshots(handle, dock, mode, scope_key, root_uuid, created_at, created_by, etched_at) "
                    "VALUES (?, 'dock9999', 'program', '', NULL, ?, 'cc-1', NULL)",
                    (handle, ts),
                )

        seen_snaps: list[str] = []
        cursor = None
        pages = 0
        while True:
            page = room.snapshots("dock9999", "program", "", limit=2, cursor=cursor)
            assert page["ok"] is True
            pages += 1
            seen_snaps.extend(s["handle"] for s in page["items"])
            if not page["has_more"]:
                assert page["next_cursor"] is None
                break
            assert page["next_cursor"] is not None and page["next_cursor"] != cursor
            cursor = page["next_cursor"]
        assert pages == 3
        assert seen_snaps == ["[ap:SN0001]", "[ap:SN0002]", "[ap:SN0003]", "[ap:SN0004]", "[ap:SN0005]"]

        # Invalid cursors refused cleanly on snapshots.
        assert room.snapshots("dock9999", "program", cursor="bad-cursor")["code"] == "invalid_argument"
        assert room.snapshots("dock9999", "program", cursor="")["code"] == "invalid_argument"
        assert room.snapshots("dock9999", "program", cursor=first_active)["code"] == "invalid_argument"
        assert room.snapshots(
            "dock9999", "program", cursor=_cursor("snapshots", ["", "[ap:SN0001]"])
        )["code"] == "invalid_argument"
        assert room.snapshots(
            "dock9999", "program", cursor=_cursor("snapshots", ["2026-12-15T02:00:00Z", ""])
        )["code"] == "invalid_argument"
    finally:
        store.close()


def test_f2_readers_use_all_6_secondary_indexes_via_explain_query_plan():
    store = _make_full_f2_store()
    try:
        checks = [
            (
                "purges_active_idx",
                "SELECT * FROM purges INDEXED BY purges_active_idx "
                "WHERE state IN ('pending', 'planned', 'withdrawn', 'plan_returned', 'deleting') "
                "AND (state, target) > (?, ?) ORDER BY state ASC, target ASC LIMIT ?",
                ("pending", "a", 10),
            ),
            (
                "purges_native_idx",
                "SELECT * FROM purges INDEXED BY purges_native_idx "
                "WHERE engine = ? AND engine_session_id = ? AND engine_session_id IS NOT NULL ORDER BY target ASC",
                ("antigravity", "cid-1"),
            ),
            (
                "purge_uses_active_idx",
                "SELECT * FROM purge_uses INDEXED BY purge_uses_active_idx "
                "WHERE engine = ? AND source_native_id = ? AND state = 'active' ORDER BY use_id ASC",
                ("antigravity", "cid-1"),
            ),
            (
                "history_captures_native_idx",
                "SELECT * FROM history_captures INDEXED BY history_captures_native_idx "
                "WHERE engine = ? AND engine_session_id = ? AND engine_session_id IS NOT NULL ORDER BY session_id ASC",
                ("antigravity", "cid-1"),
            ),
            (
                "dev_roots_program_state_idx",
                "SELECT * FROM dev_roots INDEXED BY dev_roots_program_state_idx "
                "WHERE program = ? AND state = ? AND root_path > ? ORDER BY root_path ASC LIMIT ?",
                ("[ap:P10001]", "active", "/tmp/a", 10),
            ),
            (
                "dev_roots_program_state_idx",
                "SELECT * FROM dev_roots INDEXED BY dev_roots_program_state_idx "
                "WHERE program = ? AND (state, root_path) > (?, ?) ORDER BY state ASC, root_path ASC LIMIT ?",
                ("[ap:P10001]", "active", "/tmp/a", 10),
            ),
            (
                "snapshots_scope_idx",
                "SELECT * FROM snapshots INDEXED BY snapshots_scope_idx "
                "WHERE dock = ? AND mode = ? AND scope_key = ? "
                "AND (created_at < ? OR (created_at = ? AND handle > ?)) "
                "ORDER BY created_at DESC, handle ASC LIMIT ?",
                ("f5e26e71", "program", "", "2026-12-15T02:00:00Z", "2026-12-15T02:00:00Z", "[ap:S10001]", 10),
            ),
        ]
        for expected_idx, sql, args in checks:
            plan = " ".join(r["detail"] for r in store.read(f"EXPLAIN QUERY PLAN {sql}", args))
            assert expected_idx in plan, f"expected {expected_idx} in EXPLAIN QUERY PLAN: {plan}"
            assert "SCAN " not in plan or expected_idx in plan
    finally:
        store.close()


def test_widened_trim_facts_and_post_c7_neon_inventory(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    boot_file = tmp_path / "boot_id"
    boot_file.write_text("boot-trim\n", encoding="utf-8")
    monkeypatch.setattr(state_process, "BOOT_ID_PATH", boot_file)
    monkeypatch.setattr(state_process, "PROC", tmp_path / "proc")

    store = _make_full_f2_store()
    try:
        with store.write("state") as tx:
            tx.execute(
                "INSERT INTO programs(id, kind, lifecycle, started_at, started_by) "
                "VALUES ('[ap:P30001]', 'full', 'sealed', 10.0, 'cc-mgr')"
            )
        _seed_session(
            store,
            "agy-prog",
            engine="antigravity",
            program="[ap:P30001]",
            program_kind="program",
            engine_session_id="cid-300",
            live_state="stopped", last_activity_at=150.0,
            transcript_path="/tmp/t300.pb",
        )
        _seed_session(
            store,
            "agy-null-cid",
            engine="antigravity",
            program=None,
            program_kind="freestanding",
            engine_session_id=None,
            live_state="stopped", last_activity_at=151.0,
        )
        _seed_session(
            store,
            "agy-open",
            engine="antigravity",
            program="[ap:P30001]",
            program_kind="program",
            engine_session_id="cid-open",
            close_requested_at=None,
            transcript_path="/tmp/topen.pb",
        )

        # Marks on BOTH session:agy-prog and program:[ap:P30001], plus session-only on agy-null-cid.
        with store.write("mark") as tx:
            tx.execute(
                "INSERT INTO mark_marks(subject, kind, value, meta_json, set_at) "
                "VALUES ('session:agy-prog', 'star', '', '{}', 1.0)"
            )
            tx.execute(
                "INSERT INTO mark_marks(subject, kind, value, meta_json, set_at) "
                "VALUES ('program:[ap:P30001]', 'keep', '', '{}', 2.0)"
            )
            tx.execute(
                "INSERT INTO mark_marks(subject, kind, value, meta_json, set_at) "
                "VALUES ('program:[ap:P30001]', 'star', '', '{}', 3.0)"
            )
            tx.execute(
                "INSERT INTO mark_marks(subject, kind, value, meta_json, set_at) "
                "VALUES ('session:agy-null-cid', 'keep', '', '{}', 4.0)"
            )

        with store.write("purge") as tx:
            tx.execute(
                "INSERT INTO purges(target, engine, engine_session_id, state, plan_count) "
                "VALUES ('agy-prog', 'antigravity', 'cid-300', 'pending', 0)"
            )
            tx.execute(
                "INSERT INTO purges(target, engine, engine_session_id, state, plan_count) "
                "VALUES ('agy-null-cid', 'antigravity', NULL, 'pending', 0)"
            )
            tx.execute(
                "INSERT INTO purges(target, engine, engine_session_id, state, plan_count, members_json) "
                "VALUES ('foreign:antigravity:cid-f', 'antigravity', 'cid-f', 'deleting', 0, '[]')"
            )
            tx.execute(
                "INSERT INTO purge_uses(use_id, engine, source_native_id, started_session, started_generation, boot_id, state, created_at) "
                "VALUES ('agy-child:1', 'antigravity', 'cid-300', 'agy-child', 1, 'boot-trim', 'active', '2026-12-15T00:00:00Z')"
            )
            tx.execute(
                "INSERT INTO purge_uses(use_id, engine, source_native_id, started_session, started_generation, boot_id, state, created_at, ended_at, ended_why) "
                "VALUES ('agy-old:1', 'antigravity', 'cid-300', 'agy-old', 1, 'boot-trim', 'ended', '2026-12-15T00:00:00Z', '2026-12-15T00:01:00Z', 'drained')"
            )
            tx.execute(
                "INSERT INTO history_captures(session_id, engine, engine_session_id, status, "
                "source_path, source_sha256, source_size, archive_key, body_sha256, recorded_at, recorded_by) "
                "VALUES ('agy-prog', 'antigravity', 'cid-300', 'captured', '/tmp/t300.pb', 'sha300', 300, 'antigravity:cid-300', 'bsha300', '2026-12-15T00:00:00Z', 'job:oc-history-capture')"
            )

        room = Room.over(store)

        f_prog = room.trim_facts("agy-prog")
        assert f_prog["ok"] is True
        d = f_prog["data"]
        assert d["program_scope"] == ("program", "[ap:P30001]")
        assert d["program_lifecycle"] == "sealed"
        assert d["purge"]["target"] == "agy-prog" and d["purge"]["state"] == "pending"
        assert [u["use_id"] for u in d["purge_uses"]] == ["agy-child:1"]
        assert d["history_capture"]["status"] == "captured"
        assert d["history_capture"]["source_path"] == "/tmp/t300.pb"
        assert {(m["subject"], m["kind"]) for m in d["marks"]} == {
            ("session:agy-prog", "star"),
            ("program:[ap:P30001]", "keep"),
            ("program:[ap:P30001]", "star"),
        }

        # Null engine_session_id on Antigravity yields empty purge_uses (never groups NULLs) and session-only marks.
        f_null = room.trim_facts("agy-null-cid")
        assert f_null["ok"] is True
        dn = f_null["data"]
        assert dn["program_scope"] == ("freestanding", None)
        assert dn["purge"]["target"] == "agy-null-cid"
        assert dn["purge_uses"] == []
        assert dn["history_capture"] is None
        assert {(m["subject"], m["kind"]) for m in dn["marks"]} == {("session:agy-null-cid", "keep")}

        # tx= support on trim_facts.
        with store.write("purge") as tx:
            assert room.trim_facts("agy-prog", tx=tx)["ok"] is True

        # Post-C7 Neon inventory: open_sessions(engine='antigravity', live=False) U purges_active (non-foreign antigravity).
        open_ids = [s["id"] for s in room.running_sessions(engine="antigravity", live=False)["items"]]
        active_purge_ids = [
            p["target"]
            for p in room.purges_active(limit=50)["items"]
            if p["engine"] == "antigravity" and not p["target"].startswith("foreign:")
        ]
        inventory = list(dict.fromkeys([*open_ids, *active_purge_ids]))
        assert inventory == ["agy-open", "agy-null-cid", "agy-prog"]
    finally:
        store.close()
