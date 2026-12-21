"""Comprehensive real-boundary & EXPLAIN QUERY PLAN tests for Unit 8 O0 (`engine.operations`, F8).

Covers:
- Exact 9-table schema, 2 secondary indexes, zero defaults/triggers, exact-table WriteRefused
  enforcement, CHECK constraints, and cutover.apply_7a installation.
- All single-owner short-tx writers across opencode restarts, standing stand-downs (N-1),
  program waits (N-2), delete guard mode (N-3), backup deadlines (N-10), archive targets &
  program archives (§11.5), and halt recovery sessions (X-13).
- Real production F8 CoreExtensions fillers (X1, X5, X7, read-only X21 over both Tx and
  Mail.step _ReadOnlyTxView).
- All 12 operations Room readers (11 new + existing Room.halt_recovery_session): behavior,
  keyset paging, absent-table unknown_coverage, and 100% SEARCH (zero SCAN / zero TEMP B-TREE)
  un-hinted EXPLAIN QUERY PLAN verification.
- Production config/field_ownership.toml F8 filler & 1-to-1 45-column [[fields]] verification.

Uses tmp_path and Store.memory() strictly; zero live stores, zero fake repo modules.
"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
import sqlite3
import tomllib
from typing import Any

import pytest

from engine import identity
from engine import store as store_mod
from engine.alloc import schema as alloc_schema
from engine.app import schema as app_schema
from engine.desk import schema as desk_schema
from engine.login import fillers as login_fillers
from engine.login import schema as login_schema
from engine.mark import schema as mark_schema
from engine.msg.store import Mail
from engine.msg.worker import pass_one
from engine.operations import (
    OPERATIONS_SCHEMA,
    SCHEMA_NAME,
    STANDING_STAND_DOWN_SEATS,
    VALID_DELETE_GUARD_MODES,
    build_f8_fillers,
    cancel_opencode_restart_request,
    cancel_unrunnable_waiting_restart_requests,
    claim_ready_opencode_restart_cohort,
    clear_program_wait,
    create_opencode_restart_request,
    ensure as operations_ensure,
    finish_opencode_restart_run,
    issue_first_backup_deadline,
    mark_interrupted_opencode_restart_runs,
    read_halt_recovery_preflight,
    record_halt_recovery_session,
    record_program_archive,
    record_standing_stand_down,
    recover_opencode_restart_run,
    renew_backup_deadline,
    set_archive_target,
    set_delete_guard_mode,
    set_program_wait,
    stand_down_standing_seat,
    stand_down_write_modules,
)
from engine.purge import schema as purge_schema
from engine.room import Room
from engine.state import (
    StateRefused,
    cutover,
    programs,
    schema as state_schema,
    seal_write_modules,
    sessions,
    start_write_modules,
    stop_write_modules,
)
from engine.store import Store, WriteRefused
from engine.supervision import schema as supervision_schema

_EXPECTED_TABLES: dict[str, list[str]] = {
    "opencode_restart_runs": [
        "id",
        "boot_id",
        "state",
        "started_at",
        "finished_at",
        "answer_json",
    ],
    "opencode_restart_requests": [
        "id",
        "requested_by",
        "requested_at",
        "admission_state",
        "ready_at",
        "stop_generation",
        "run_id",
        "cancelled_at",
        "cancelled_by",
        "cancel_reason",
    ],
    "standing_stand_downs": [
        "seat",
        "seat_number",
        "stood_down_at",
        "stood_down_by",
    ],
    "program_waits": [
        "program",
        "waited_on_at",
        "waited_on_by",
    ],
    "delete_guard_mode": [
        "id",
        "mode",
        "version",
        "set_at",
        "set_by",
    ],
    "backup_deadlines": [
        "key",
        "n",
        "message_id",
    ],
    "archive_targets": [
        "program",
        "dock",
        "set_by",
        "set_at",
    ],
    "program_archives": [
        "program",
        "archive_path",
        "archive_sha256",
        "observed_by",
        "observed_at",
        "basis",
    ],
    "halt_recovery_sessions": [
        "incident_id",
        "session_id",
        "granted_by",
        "granted_at",
    ],
    "lifecycle_dispositions": [
        "session",
        "generation",
        "disposition",
        "reason",
        "decided_by",
        "decided_at",
    ],
    "flood_holds": [
        "target",
        "state",
        "episode",
        "held_at",
        "trigger_count",
        "notice_message_id",
        "released_through",
        "released_at",
        "released_by",
    ],
}

_CATALOG: dict[str, Any] = {
    "models": {
        "anthropic/claude-opus-5-5": {"family": "anthropic", "provider": "anthropic"},
        "openai/gpt-6-sol": {"family": "openai", "provider": "openai"},
        "google/gemini-4-neon": {"family": "google", "provider": "google"},
    },
    "ladders": {},
}

_WITNESS = {"pid": 4242, "pid_start": 99001, "boot_id": "boot-ops-1"}


def _sha256(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _make_full_store() -> Store:
    store = Store.memory()
    state_schema.ensure(store)
    alloc_schema.ensure(store)
    supervision_schema.ensure(store)
    purge_schema.ensure(store)
    mark_schema.ensure(store)
    desk_schema.ensure(store)
    login_schema.ensure(store)
    app_schema.ensure(store)
    operations_ensure(store)
    return store


def _seed_program(
    tx: Any,
    prog_id: str,
    *,
    kind: str = "full",
    lifecycle: str = "open",
) -> None:
    tx.execute(
        "INSERT INTO programs (id, kind, title, started_at, started_by, excluded_families, lifecycle) "
        "VALUES (?, ?, 'Test Prog', 100.0, 'mgr-1', '[]', ?)",
        (prog_id, kind, lifecycle),
    )


def _seed_session(
    tx: Any,
    sid: str,
    *,
    engine: str = "opencode",
    role: str = "worker",
    program: str | None = None,
    seat: str | None = None,
    seat_number: int | None = None,
    holds_seat: int = 0,
    generation: int | None = None,
    # [ap:40QKKD] rev 5 §2.1: live_state and stop_act_generation replace retired close_requested_at.
    live_state: str = "running",
    stop_act_generation: int | None = None,
    close_on_done: int = 0,
    model: str | None = "openai/gpt-6-sol",
    requested_model: str | None = "openai/gpt-6-sol",
    pid: int | None = None,
    pid_start: int | None = None,
    boot_id: str | None = None,
    binding: str | None = None,
) -> None:
    if engine in ("claude", "antigravity"):
        if generation is None:
            generation = 1
        if pid is None:
            pid = 5001
        if pid_start is None:
            pid_start = 7001
        if boot_id is None:
            boot_id = "boot-ops-1"
    else:
        generation = None
        pid = None
        pid_start = None
        boot_id = None
    b_sha = _sha256(binding) if binding else None
    tx.execute(
        """INSERT INTO sessions (
            id, engine, program, socket, parent, role,
            model, requested_model, requested_ladder, requested_rung,
            generation, pid, pid_start, boot_id, binding_sha256,
            spool, read_offset, seat, seat_number, holds_seat, seat_input,
            covered_seq, stop_kind, stopped_at,
            context_tokens, context_window, context_at,
            started_at, started_by_job, live_state, stop_act_generation,
            engine_session_id, program_kind, transcript_path, run_dir, cwd, effort, run_scope,
            drained_generation, close_on_done, label, excluded_families, prompt_source
        ) VALUES (
            ?, ?, ?, NULL, NULL, ?,
            ?, ?, NULL, NULL,
            ?, ?, ?, ?, ?,
            NULL, NULL, ?, ?, ?, NULL,
            0, NULL, NULL,
            1000, 200000, 100.0,
            100.0, NULL, ?, ?,
            NULL, ?, NULL, NULL, NULL, NULL, NULL,
            NULL, ?, NULL, '[]', NULL
        )""",
        (
            sid,
            engine,
            program,
            role,
            model,
            requested_model,
            generation,
            pid,
            pid_start,
            boot_id,
            b_sha,
            seat,
            seat_number,
            holds_seat,
            live_state,
            stop_act_generation,
            "program" if program else "freestanding",
            close_on_done,
        ),
    )


def _setup_attested_unit(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    *,
    unit_name: str,
    actor_id: str,
    acts: list[str],
) -> None:
    ns_link = tmp_path / f"ns_{unit_name}"
    ns_link.symlink_to(identity.INIT_CGROUP_NS)
    cg_file = tmp_path / f"cg_{unit_name}"
    cg_file.write_text(f"0::/system.slice/{unit_name}\n", encoding="utf-8")

    acts_toml = ", ".join(f'"{a}"' for a in acts)
    cfg = tmp_path / f"ownership_{unit_name}.toml"
    cfg.write_text(
        'message_key_families = []\n\n'
        '[[extension_fillers]]\n'
        'piece = "F4"\n'
        'factory = "engine.app.fillers:build_f4_fillers"\n'
        'interfaces = ["X14"]\n'
        'store_modules = []\n\n'
        '[[extension_fillers]]\n'
        'piece = "F8"\n'
        'factory = "engine.operations.fillers:build_f8_fillers"\n'
        'interfaces = ["X1", "X5", "X7", "X21"]\n'
        'store_modules = ["operations"]\n\n'
        '[[non_session_actors]]\n'
        f'id = "{actor_id}"\n'
        'kind = "job"\n'
        f'unit = "{unit_name}"\n'
        f'acts = [{acts_toml}]\n',
        encoding="utf-8",
    )
    monkeypatch.setattr(identity, "DEFAULT_OWNERSHIP_CONFIG", cfg)
    monkeypatch.setattr(identity, "DEFAULT_CGROUP_FILE", cg_file)
    monkeypatch.setattr(identity, "DEFAULT_NS_LINK", ns_link)


# ------------------------------------------------------------------ 1. Schema, exact tables, cutover 7a


def test_schema_exact_nine_tables_indexes_constraints_and_exact_ownership(tmp_path: Path) -> None:
    assert SCHEMA_NAME == "operations"
    assert len(OPERATIONS_SCHEMA) == 3
    assert store_mod._EXACT_MODULE_TABLES["operations"] == frozenset(_EXPECTED_TABLES.keys())
    assert store_mod.SCHEMA_CODE_VERSIONS["operations"] == (3, "kept")

    store = Store.memory()
    try:
        state_schema.ensure(store)
        v1 = operations_ensure(store)
        v2 = operations_ensure(store)
        assert v1 == 3 and v2 == 3

        # Exact 11 tables, exact 60 columns, zero SQL defaults.
        for tbl, want_cols in _EXPECTED_TABLES.items():
            info = store.read(f"PRAGMA table_info({tbl})")
            assert [r["name"] for r in info] == want_cols, f"{tbl} column mismatch"
            assert [r["name"] for r in info if r["dflt_value"] is not None] == []
            tsql = store.table_sql(tbl)
            assert tsql is not None
            assert "DEFAULT" not in tsql.upper()
            assert "WITHOUT ROWID" not in tsql.upper()

        # Exact 3 declared secondary indexes; zero triggers.
        ops_indexes = {
            r["name"]
            for r in store.read(
                "SELECT name FROM sqlite_schema WHERE type = 'index' AND tbl_name IN ("
                + ", ".join(f"'{t}'" for t in _EXPECTED_TABLES)
                + ") AND name NOT LIKE 'sqlite_autoindex_%'"
            )
        }
        assert ops_indexes == {
            "opencode_restart_runs_state",
            "opencode_restart_requests_state_id",
            "idx_flood_holds_state_target",
        }
        assert store.read("SELECT name FROM sqlite_schema WHERE type = 'trigger'") == []

        # Exact-table Store.write("operations") refuses removed tables and core tables.
        removed_tables = (
            "archive_" + "operations",
            "archive_" + "receipts",
            "backup_watch_" + "health",
        )
        for bad_tbl in removed_tables:
            with pytest.raises(WriteRefused):
                with store.write("operations") as tx:
                    tx.execute(f"CREATE TABLE {bad_tbl} (id INTEGER PRIMARY KEY)")
        with pytest.raises(WriteRefused):
            with store.write("operations") as tx:
                tx.execute("INSERT INTO programs (id, kind, lifecycle) VALUES ('[ap:BAD001]', 'full', 'open')")

        # Seed valid session & program to verify CHECK constraints loudly raise IntegrityError.
        with store.write("state") as tx:
            _seed_program(tx, "[ap:CHK001]")
            _seed_session(tx, "ses-chk", seat="role:primary", holds_seat=1)
            mid = tx.execute(
                "INSERT INTO messages (key, kind, sender, \"to\", body, wake, delivery, created_at, state, claims) "
                "VALUES ('chk:1', 'ring', 'ses-chk', 'role:primary', 'b', 'at:999', 'steer', 10.0, 'waiting', 0)"
            ).lastrowid

        bad_inserts = [
            ("INSERT INTO opencode_restart_runs VALUES ('r1', 'b1', 'bad', 1.0, NULL, NULL)", ()),
            (
                "INSERT INTO opencode_restart_requests VALUES ('k1', 'ses-chk', 1.0, 'bad', NULL, NULL, NULL, NULL, NULL, NULL)",
                (),
            ),
            ("INSERT INTO standing_stand_downs VALUES ('role:primary', 1, 1.0, 'ses-chk')", ()),
            ("INSERT INTO standing_stand_downs VALUES ('role:inbox', 0, 1.0, 'ses-chk')", ()),
            ("INSERT INTO delete_guard_mode VALUES (2, 'enforce', 1, 1.0, 'ses-chk')", ()),
            ("INSERT INTO delete_guard_mode VALUES (1, 'bad', 1, 1.0, 'ses-chk')", ()),
            ("INSERT INTO delete_guard_mode VALUES (1, 'enforce', 0, 1.0, 'ses-chk')", ()),
            ("INSERT INTO backup_deadlines VALUES ('15m', 0, ?)", (mid,)),
            ("INSERT INTO program_archives VALUES ('[ap:CHK001]', '/a', '" + "a" * 64 + "', 'ses-chk', 1.0, 'bad')", ()),
            # flood_holds CHECK constraints: state, episode, trigger_count, released_through, held/clear invariants.
            ("INSERT INTO flood_holds VALUES ('role:desk', 'bad', 1, 10.0, 50, ?, 0, NULL, NULL)", (mid,)),
            ("INSERT INTO flood_holds VALUES ('role:desk', 'held', 0, 10.0, 50, ?, 0, NULL, NULL)", (mid,)),
            ("INSERT INTO flood_holds VALUES ('role:desk', 'held', 1, 10.0, 0, ?, 0, NULL, NULL)", (mid,)),
            ("INSERT INTO flood_holds VALUES ('role:desk', 'held', 1, 10.0, 50, ?, -1, NULL, NULL)", (mid,)),
            ("INSERT INTO flood_holds VALUES ('role:desk', 'held', 1, NULL, 50, ?, 0, NULL, NULL)", (mid,)),
            ("INSERT INTO flood_holds VALUES ('role:desk', 'held', 1, 10.0, NULL, ?, 0, NULL, NULL)", (mid,)),
            ("INSERT INTO flood_holds VALUES ('role:desk', 'held', 1, 10.0, 50, NULL, 0, NULL, NULL)", ()),
            ("INSERT INTO flood_holds VALUES ('role:desk', 'clear', 1, 10.0, 50, ?, 0, NULL, 'ses-chk')", (mid,)),
            ("INSERT INTO flood_holds VALUES ('role:desk', 'clear', 1, 10.0, 50, ?, 0, 20.0, NULL)", (mid,)),
        ]
        for sql, params in bad_inserts:
            with pytest.raises(sqlite3.IntegrityError):
                with store.write("operations") as tx:
                    tx.execute(sql, params)
        # Valid held and clear rows succeed and keep floors (3, 1, 1).
        with store.write("operations") as tx:
            tx.execute(
                "INSERT INTO flood_holds VALUES ('role:desk', 'held', 1, 10.0, 50, ?, 0, NULL, NULL)",
                (mid,),
            )
            tx.execute(
                "INSERT INTO flood_holds VALUES ('global:*', 'clear', 1, 10.0, 5, ?, 12, 20.0, 'ses-chk')",
                (mid,),
            )
        sch_row = store.read(
            "SELECT version, min_writer_version, min_reader_version FROM engine_schema WHERE name = 'operations'"
        )[0]
        assert (int(sch_row["version"]), int(sch_row["min_writer_version"]), int(sch_row["min_reader_version"])) == (
            3,
            1,
            1,
        )
    finally:
        store.close()

    # cutover.apply_7a installs operations v3 idempotently on a file store.
    db_path = tmp_path / "cutover_7a.sqlite3"
    r1 = cutover.apply_7a(db_path)
    r2 = cutover.apply_7a(db_path)
    assert "operations" in r1["kept_schemas"] and r1["versions"]["operations"] == 3
    assert "operations" in r2["kept_schemas"] and r2["versions"]["operations"] == 3
    s = Store.open(db_path)
    try:
        for tbl in _EXPECTED_TABLES:
            assert s.table_exists(tbl)
    finally:
        s.close()


# ------------------------------------------------------------------ 2. OpenCode restarts lifecycle


def test_opencode_restart_requests_and_runs_full_lifecycle() -> None:
    store = _make_full_store()
    room = Room.over(store)
    try:
        mgr_env = {"CC_CONTEXT_GENERATION": "3", "CC_CONTEXT_BINDING": "bind-mgr"}
        other_env = {"CC_CONTEXT_GENERATION": "2", "CC_CONTEXT_BINDING": "bind-other"}
        with store.write("state") as tx:
            _seed_session(
                tx, "mgr-cc", engine="claude", role="manager", seat="role:primary", holds_seat=1,
                generation=3, binding="bind-mgr",
            )
            _seed_session(tx, "mgr-oc", engine="opencode", role="manager")
            _seed_session(tx, "other-1", engine="claude", role="worker", generation=2, binding="bind-other")
            # [ap:40QKKD] rev 5 §2.1/§5.3: cancel_unrunnable checks ended_by_act (stop_act_generation == generation).
            _seed_session(tx, "closed-cc", engine="claude", role="worker", generation=4, live_state="stopped", stop_act_generation=4)
            _seed_session(tx, "gone-cc", engine="claude", role="worker", generation=5)
            _seed_session(tx, "moved-cc", engine="claude", role="worker", generation=6)
            m_mgr = tx.execute(
                "INSERT INTO messages (key, kind, sender, \"to\", body, wake, delivery, created_at, state, claims, passed_to, passed_seq) "
                "VALUES ('rs-m1', 'steer', 'other-1', 'mgr-cc', 'go', 'now', 'steer', 100.0, 'passed', 1, 'mgr-cc', 1)"
            ).lastrowid
            m_other = tx.execute(
                "INSERT INTO messages (key, kind, sender, \"to\", body, wake, delivery, created_at, state, claims, passed_to, passed_seq) "
                "VALUES ('rs-m2', 'steer', 'mgr-cc', 'other-1', 'go', 'now', 'steer', 100.0, 'passed', 1, 'other-1', 1)"
            ).lastrowid

        # Non-primary refused on create.
        with pytest.raises(StateRefused) as exc_na:
            create_opencode_restart_request(store, request_id="req-bad", caller="other-1", env=other_env, now=110.0)
        assert exc_na.value.code == "no_authority"

        # Primary creates waiting request idempotently.
        r_a, created_a = create_opencode_restart_request(store, request_id="req-a", caller="mgr-cc", env=mgr_env, now=110.0)
        assert created_a is True and r_a["admission_state"] == "waiting" and r_a["requested_by"] == "mgr-cc"
        r_a_dup, created_dup = create_opencode_restart_request(store, request_id="req-a", caller="mgr-cc", env=mgr_env, now=999.0)
        assert created_dup is False and r_a_dup["requested_at"] == 110.0

        create_opencode_restart_request(store, request_id="req-b", caller="mgr-cc", env=mgr_env, now=111.0)
        create_opencode_restart_request(store, request_id="req-cancel", caller="mgr-cc", env=mgr_env, now=112.0)

        # Third party refused cancel; requester/primary allowed; repeat cancel changed=False.
        with pytest.raises(StateRefused) as exc_cn:
            cancel_opencode_restart_request(store, request_id="req-cancel", reason="nope", caller="other-1", env=other_env, now=113.0)
        assert exc_cn.value.code == "no_authority"
        with pytest.raises(StateRefused) as exc_nf:
            cancel_opencode_restart_request(store, request_id="req-missing", reason="nope", caller="mgr-cc", env=mgr_env, now=113.0)
        assert exc_nf.value.code == "not_found"

        c1 = cancel_opencode_restart_request(store, request_id="req-cancel", reason="changed mind", caller="mgr-cc", env=mgr_env, now=114.0)
        assert c1["changed"] is True and c1["admission_state"] == "cancelled" and c1["cancel_reason"] == "changed mind"
        c2 = cancel_opencode_restart_request(store, request_id="req-cancel", reason="again", caller="mgr-cc", env=mgr_env, now=115.0)
        assert c2["changed"] is False and c2["cancel_reason"] == "changed mind"

        # Non-requester stop leaves req-a/req-b waiting.
        sessions.stop(store, caller="other-1", covers=m_other, kind="waiting", env=other_env, now=120.0)
        assert room.opencode_restart_request("req-a")["data"]["effective_state"] == "waiting"

        # Requester's own X5 stop moves req-a and req-b to 'ready' with stop_generation=3.
        sessions.stop(store, caller="mgr-cc", covers=m_mgr, kind="waiting", env=mgr_env, now=125.0)
        ra = room.opencode_restart_request("req-a")["data"]
        assert ra["admission_state"] == "ready" and ra["effective_state"] == "ready"
        assert ra["ready_at"] == 125.0 and ra["stop_generation"] == 3 and ra["run"] is None

        # Seed extra waiting rows to prove cancel_unrunnable_waiting_restart_requests rules:
        # closed -> requester_closed, gone matching gen -> requester_gone,
        # moved gen -> untouched, OpenCode -> untouched, ready -> untouched.
        with store.write("operations") as tx:
            tx.execute(
                "INSERT INTO opencode_restart_requests VALUES "
                "('req-u-closed', 'closed-cc', 120.0, 'waiting', NULL, NULL, NULL, NULL, NULL, NULL), "
                "('req-u-gone', 'gone-cc', 120.0, 'waiting', NULL, NULL, NULL, NULL, NULL, NULL), "
                "('req-u-moved', 'moved-cc', 120.0, 'waiting', NULL, NULL, NULL, NULL, NULL, NULL), "
                "('req-u-oc', 'mgr-oc', 120.0, 'waiting', NULL, NULL, NULL, NULL, NULL, NULL)"
            )
        cancelled = cancel_unrunnable_waiting_restart_requests(
            store,
            cancelled_by="job:oc-opencode-restart",
            preflight_gone={"gone-cc": 5, "moved-cc": 5, "mgr-oc": 1},
            now=130.0,
        )
        assert {r["id"]: r["cancel_reason"] for r in cancelled} == {
            "req-u-closed": "requester_closed",
            "req-u-gone": "requester_gone",
        }
        assert room.opencode_restart_request("req-u-moved")["data"]["admission_state"] == "waiting"
        assert room.opencode_restart_request("req-u-oc")["data"]["admission_state"] == "waiting"
        assert room.opencode_restart_request("req-a")["data"]["admission_state"] == "ready"

        # Claim cohort assigns req-a and req-b atomically; later ready waits; cancel assigned refused.
        claimed = claim_ready_opencode_restart_cohort(store, run_id="inv-1", boot_id="boot-1", now=140.0)
        assert claimed is not None and claimed["request_ids"] == ["req-a", "req-b"]
        assert claimed["run"]["state"] == "started"
        assert claim_ready_opencode_restart_cohort(store, run_id="inv-empty", boot_id="boot-1", now=141.0) is None

        assert room.opencode_restart_request("req-a")["data"]["effective_state"] == "started"
        with pytest.raises(StateRefused) as exc_asg:
            cancel_opencode_restart_request(store, request_id="req-a", reason="too late", caller="mgr-cc", env=mgr_env, now=142.0)
        assert exc_asg.value.code == "already_assigned"

        # Finish run -> effective_state projects 'completed'; repeat finish refused invalid_state.
        fin = finish_opencode_restart_run(store, run_id="inv-1", state="completed", answer={"restarted": True}, now=150.0)
        assert fin["state"] == "completed" and fin["finished_at"] == 150.0
        assert room.opencode_restart_request("req-a")["data"]["effective_state"] == "completed"
        assert room.opencode_restart_request("req-a")["data"]["run"]["id"] == "inv-1"
        with pytest.raises(StateRefused) as exc_st:
            finish_opencode_restart_run(store, run_id="inv-1", state="refused", now=151.0)
        assert exc_st.value.code == "invalid_state"

        # Interrupted run recovery: mark_interrupted_opencode_restart_runs & recover_opencode_restart_run.
        create_opencode_restart_request(store, request_id="req-c", caller="mgr-cc", env=mgr_env, now=160.0)
        with store.write("operations") as tx:
            tx.execute("UPDATE opencode_restart_requests SET admission_state = 'ready', ready_at = 161.0 WHERE id = 'req-c'")
        claim_ready_opencode_restart_cohort(store, run_id="inv-2", boot_id="boot-1", now=162.0)

        # Marking interrupted with current_run_id='inv-2' skips inv-2; new invocation 'inv-3' marks inv-2 'not known'.
        assert mark_interrupted_opencode_restart_runs(store, current_run_id="inv-2", current_boot_id="boot-1", now=165.0) == []
        interrupted = mark_interrupted_opencode_restart_runs(store, current_run_id="inv-3", current_boot_id="boot-2", now=170.0)
        assert len(interrupted) == 1 and interrupted[0]["id"] == "inv-2" and interrupted[0]["state"] == "not known"
        assert room.opencode_restart_request("req-c")["data"]["admission_state"] == "assigned"
        assert room.opencode_restart_request("req-c")["data"]["effective_state"] == "not known"

        # Explicit primary --recover: refuses active invocation, refuses non-primary, marks 'not known' (never 'completed').
        create_opencode_restart_request(store, request_id="req-d", caller="mgr-cc", env=mgr_env, now=180.0)
        with store.write("operations") as tx:
            tx.execute("UPDATE opencode_restart_requests SET admission_state = 'ready', ready_at = 181.0 WHERE id = 'req-d'")
        claim_ready_opencode_restart_cohort(store, run_id="inv-4", boot_id="boot-2", now=182.0)

        with pytest.raises(StateRefused) as exc_act:
            recover_opencode_restart_run(
                store, run_id="inv-4", current_boot_id="boot-2", active_invocation_id="inv-4", caller="mgr-cc", env=mgr_env, now=185.0
            )
        assert exc_act.value.code == "run_still_active"
        with pytest.raises(StateRefused) as exc_np:
            recover_opencode_restart_run(store, run_id="inv-4", current_boot_id="boot-2", caller="other-1", env=other_env, now=185.0)
        assert exc_np.value.code == "no_authority"

        rec = recover_opencode_restart_run(
            store, run_id="inv-4", current_boot_id="boot-3", native_result=None, caller="mgr-cc", env=mgr_env, now=186.0
        )
        assert rec["state"] == "not known"
        ans_payload = json.loads(rec["answer_json"])
        assert ans_payload["native_history"] == "unavailable"
        assert ans_payload["original_boot_id"] == "boot-2" and ans_payload["current_boot_id"] == "boot-3"

        # Keyset paging on opencode_restart_requests and opencode_restart_runs (state=... omits _rid).
        p1 = room.opencode_restart_requests(limit=2)
        assert p1["ok"] is True and p1["has_more"] is True and len(p1["items"]) == 2
        p2 = room.opencode_restart_requests(limit=2, cursor=p1["next_cursor"])
        assert p2["ok"] is True and len(p2["items"]) == 2
        assert p1["items"][-1]["id"] < p2["items"][0]["id"]

        r_nk1 = room.opencode_restart_runs(state="not known", limit=1)
        assert r_nk1["ok"] is True and r_nk1["has_more"] is True and "_rid" not in r_nk1["items"][0]
        r_nk2 = room.opencode_restart_runs(state="not known", limit=1, cursor=r_nk1["next_cursor"])
        assert r_nk2["ok"] is True and r_nk2["has_more"] is False and len(r_nk2["items"]) == 1
        assert {r_nk1["items"][0]["id"], r_nk2["items"][0]["id"]} == {"inv-2", "inv-4"}
    finally:
        store.close()


# ------------------------------------------------------------------ 3. Standing stand-down (N-1)


def test_standing_stand_down_atomic_close_x6_and_seat_number_scope() -> None:
    assert STANDING_STAND_DOWN_SEATS == frozenset({"role:inbox", "role:desk", "role:allocator"})
    assert "operations" in stand_down_write_modules() and "state" in stand_down_write_modules()

    store = _make_full_store()
    room = Room.over(store)
    try:
        with store.write("state") as tx:
            _seed_session(tx, "mgr-1", role="manager", seat="role:primary", holds_seat=1, seat_number=1)
            _seed_session(tx, "inbox-7", role="standing", seat="role:inbox", holds_seat=1, seat_number=7)
            _seed_session(tx, "desk-3", role="standing", seat="role:desk", holds_seat=1, seat_number=3)
            _seed_session(tx, "alloc-nonum", role="standing", seat="role:allocator", holds_seat=1, seat_number=None)
            _seed_session(tx, "worker-1", role="worker")

        # Non-primary/non-holder refused; seat_number_not_recorded refused; holder_changed refused.
        with pytest.raises(StateRefused) as exc_na:
            stand_down_standing_seat(store, seat="role:inbox", expected_holder="inbox-7", caller="worker-1", env={}, now=200.0)
        assert exc_na.value.code == "no_authority"
        with pytest.raises(StateRefused) as exc_hc:
            stand_down_standing_seat(store, seat="role:inbox", expected_holder="desk-3", caller="mgr-1", env={}, now=200.0)
        assert exc_hc.value.code == "holder_changed"
        with pytest.raises(StateRefused) as exc_sn:
            stand_down_standing_seat(store, seat="role:allocator", expected_holder="alloc-nonum", caller="mgr-1", env={}, now=200.0)
        assert exc_sn.value.code == "seat_number_not_recorded"

        # Primary stands down role:inbox (seat_number=7): marks holder stopped by act + writes standing_stand_downs ([ap:40QKKD] rev 5 §2.1/§2.2/§4.3/§5.5).
        res = stand_down_standing_seat(store, seat="role:inbox", expected_holder="inbox-7", caller="mgr-1", env={}, now=210.0)
        assert res["seat_number"] == 7 and res["close"]["changed"] is True
        assert res["stand_down"]["stood_down_by"] == "mgr-1"

        s_closed = room.session("inbox-7", live=False)["data"]
        assert s_closed["live_state"] == "stopped"  # [ap:40QKKD] rev 5 §2.1/§2.2/§4.3
        assert s_closed["ended_by_act"] is True  # [ap:40QKKD] rev 5 §2.2/§4.3
        assert s_closed["purge_state"] is None  # [ap:40QKKD] rev 5 §5.5: F2 X6 deleted
        assert room.purge("inbox-7")["code"] == "not_found"  # [ap:40QKKD] rev 5 §5.5: stand-down does not schedule purge
        assert room.stood_down(s_closed) is True  # [ap:40QKKD] rev 5 §2.2/§4.3
        sd = room.standing_stand_down("role:inbox")["data"]
        assert sd == {"seat": "role:inbox", "seat_number": 7, "stood_down_at": 210.0, "stood_down_by": "mgr-1"}

        # Seat holder itself may stand down its own seat (desk-3 -> seat_number 3).
        res_self = stand_down_standing_seat(store, seat="role:desk", expected_holder="desk-3", caller="desk-3", env={}, now=220.0)
        assert res_self["seat_number"] == 3 and res_self["stand_down"]["stood_down_by"] == "desk-3"

        # Validation on Room.standing_stand_down rejects non-canonical names.
        assert room.standing_stand_down("inbox")["code"] == "invalid_argument"
        assert room.standing_stand_down("role:primary")["code"] == "invalid_argument"
        assert room.standing_stand_down("role:allocator")["code"] == "not_found"
    finally:
        store.close()


# ------------------------------------------------------------------ 4. Program waits (N-2) & CH-W


def test_program_waits_writers_x7_seal_and_x5_lead_done_rules() -> None:
    store = _make_full_store()
    room = Room.over(store)
    try:
        with store.write("state") as tx:
            _seed_program(tx, "[ap:PW0001]", kind="full", lifecycle="open")
            _seed_program(tx, "[ap:PW0002]", kind="quick", lifecycle="open")
            _seed_program(tx, "[ap:PW0003]", kind="full", lifecycle="open")
            _seed_session(tx, "mgr-1", role="manager", seat="role:primary", holds_seat=1)
            _seed_session(tx, "lead-f1", role="conductor", program="[ap:PW0001]", seat="program:[ap:PW0001]", holds_seat=1, seat_number=1)
            _seed_session(tx, "wkr-f1", role="worker", program="[ap:PW0001]")
            _seed_session(tx, "lead-q2", role="worker", program="[ap:PW0002]", seat="program:[ap:PW0002]", holds_seat=1, seat_number=1)
            _seed_session(tx, "lead-f3", role="conductor", program="[ap:PW0003]", seat="program:[ap:PW0003]", holds_seat=1, seat_number=1)

            def _seed_passed(key: str, to_s: str, seq: int) -> int:
                return tx.execute(
                    "INSERT INTO messages (key, kind, sender, \"to\", body, wake, delivery, created_at, state, claims, passed_to, passed_seq) "
                    "VALUES (?, 'steer', 'mgr-1', ?, 'go', 'now', 'steer', 100.0, 'passed', 1, ?, ?)",
                    (key, to_s, to_s, seq),
                ).lastrowid

            m_wkr = _seed_passed("pw-m1", "wkr-f1", 1)
            m_f1_fail = _seed_passed("pw-m2", "lead-f1", 1)
            m_f1_done = _seed_passed("pw-m3", "lead-f1", 2)
            m_q2_done = _seed_passed("pw-m4", "lead-q2", 1)

        # Primary-only enforcement & missing program refusal.
        with pytest.raises(StateRefused) as exc_na:
            set_program_wait(store, program="[ap:PW0001]", caller="wkr-f1", env={}, now=200.0)
        assert exc_na.value.code == "no_authority"
        with pytest.raises(StateRefused) as exc_nf:
            set_program_wait(store, program="[ap:NOPE99]", caller="mgr-1", env={}, now=200.0)
        assert exc_nf.value.code == "not_found"

        for pid in ("[ap:PW0001]", "[ap:PW0002]", "[ap:PW0003]"):
            set_program_wait(store, program=pid, caller="mgr-1", env={}, now=200.0)

        # Paged Room.program_waits returns all 3 in ascending program order.
        pw1 = room.program_waits(limit=2)
        assert pw1["ok"] is True and pw1["has_more"] is True
        pw2 = room.program_waits(limit=2, cursor=pw1["next_cursor"])
        assert [i["program"] for i in pw1["items"] + pw2["items"]] == ["[ap:PW0001]", "[ap:PW0002]", "[ap:PW0003]"]

        # Non-holder done stop & lead failed stop leave program_waits intact.
        sessions.stop(store, caller="wkr-f1", covers=m_wkr, kind="done", env={}, now=210.0)
        assert room.program_wait("[ap:PW0001]")["ok"] is True
        sessions.stop(store, caller="lead-f1", covers=m_f1_fail, kind="failed", env={}, now=211.0)
        assert room.program_wait("[ap:PW0001]")["ok"] is True

        # Non-sealing full-program lead done stop preserves program_waits (F8 X5 does not clear it).
        sessions.stop(store, caller="lead-f1", covers=m_f1_done, kind="done", env={}, now=212.0)
        assert room.program_wait("[ap:PW0001]")["ok"] is True

        # Quick-lead done stop auto-seals while preserving program_waits (F8 X7 ignores non-primary/non-app caller).
        stop_q = sessions.stop(store, caller="lead-q2", covers=m_q2_done, kind="done", env={}, now=213.0)
        assert stop_q["seal"]["sealed"] is True
        assert room.program_wait("[ap:PW0002]")["ok"] is True

        # Non-primary program lead explicit programs.seal preserves program_waits via F8 X7.
        with store.write(seal_write_modules()) as tx:
            sres_lead = programs.seal(tx, id="[ap:PW0001]", caller="lead-f1", env={}, now=213.5)
            assert sres_lead["sealed"] is True
        assert room.program_wait("[ap:PW0001]")["ok"] is True

        # Primary (role:primary) explicit programs.seal clears program_waits via F8 X7.
        assert "operations" in seal_write_modules()
        with store.write(seal_write_modules()) as tx:
            sres = programs.seal(tx, id="[ap:PW0003]", caller="mgr-1", env={}, now=214.0)
            assert sres["sealed"] is True
        assert room.program_wait("[ap:PW0003]")["code"] == "not_found"

        # Explicit clear_program_wait clears preserved [ap:PW0001] (cleared=True then cleared=False).
        assert clear_program_wait(store, program="[ap:PW0001]", caller="mgr-1", env={}) == {
            "program": "[ap:PW0001]",
            "cleared": True,
        }
        assert clear_program_wait(store, program="[ap:PW0001]", caller="mgr-1", env={}) == {
            "program": "[ap:PW0001]",
            "cleared": False,
        }
    finally:
        store.close()


# ------------------------------------------------------------------ 5. Delete guard mode (N-3)


def test_delete_guard_mode_cas_and_room_absence() -> None:
    assert VALID_DELETE_GUARD_MODES == frozenset({"enforce", "shadow", "off"})

    # Absent table fails closed unknown_coverage.
    bare = Store.memory()
    state_schema.ensure(bare)
    try:
        assert Room.over(bare).delete_guard_mode()["code"] == "unknown_coverage"
    finally:
        bare.close()

    store = _make_full_store()
    room = Room.over(store)
    try:
        with store.write("state") as tx:
            _seed_session(tx, "mgr-1", role="manager", seat="role:primary", holds_seat=1)
            _seed_session(tx, "wkr-1", role="worker")

        assert room.delete_guard_mode()["code"] == "not_found"
        with pytest.raises(StateRefused) as exc_na:
            set_delete_guard_mode(store, mode="shadow", expected_version=0, caller="wkr-1", env={}, now=300.0)
        assert exc_na.value.code == "no_authority"
        with pytest.raises(StateRefused) as exc_bad:
            set_delete_guard_mode(store, mode="invalid", expected_version=0, caller="mgr-1", env={}, now=300.0)
        assert exc_bad.value.code == "invalid_argument"
        with pytest.raises(StateRefused) as exc_vc0:
            set_delete_guard_mode(store, mode="shadow", expected_version=1, caller="mgr-1", env={}, now=300.0)
        assert exc_vc0.value.code == "version_conflict"

        v1 = set_delete_guard_mode(store, mode="shadow", expected_version=0, caller="mgr-1", env={}, now=301.0)
        assert v1 == {"mode": "shadow", "version": 1, "set_at": 301.0, "set_by": "mgr-1"}
        assert room.delete_guard_mode()["data"] == v1

        # Duplicate expected_version=0 and stale version refuse version_conflict.
        with pytest.raises(StateRefused) as exc_dup:
            set_delete_guard_mode(store, mode="off", expected_version=0, caller="mgr-1", env={}, now=302.0)
        assert exc_dup.value.code == "version_conflict"

        v2 = set_delete_guard_mode(store, mode="enforce", expected_version=1, caller="mgr-1", env={}, now=303.0)
        assert v2["version"] == 2 and v2["mode"] == "enforce"
        with pytest.raises(StateRefused) as exc_stale:
            set_delete_guard_mode(store, mode="off", expected_version=1, caller="mgr-1", env={}, now=304.0)
        assert exc_stale.value.code == "version_conflict"
    finally:
        store.close()


# ------------------------------------------------------------------ 6. Backup deadlines (N-10)


def test_backup_deadlines_first_and_attested_renewal(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    store = _make_full_store()
    room = Room.over(store)
    try:
        with store.write("state") as tx:
            _seed_session(tx, "mgr-1", role="manager", seat="role:primary", holds_seat=1)
            _seed_session(tx, "wkr-1", role="worker")

        with pytest.raises(StateRefused) as exc_na:
            issue_first_backup_deadline(store, key="15m", due_s=2700, caller="wkr-1", env={}, now=1000.0)
        assert exc_na.value.code == "no_authority"

        first = issue_first_backup_deadline(store, key="15m", due_s=2700, caller="mgr-1", env={}, now=1000.0)
        assert first["key"] == "15m" and first["n"] == 1
        assert first["message"]["key"] == "backup-due:15m:1"
        assert first["message"]["wake"] == "at:3700.0"

        # Duplicate --first refuses already_exists.
        with pytest.raises(StateRefused) as exc_dup:
            issue_first_backup_deadline(store, key="15m", due_s=2700, caller="mgr-1", env={}, now=1010.0)
        assert exc_dup.value.code == "already_exists"

        # Attested unit renewal with test-named fixture TOML + fake cgroup/ns in tmp_path.
        _setup_attested_unit(
            tmp_path,
            monkeypatch,
            unit_name="wsl-backup-15m.service",
            actor_id="job:wsl-backup-15m",
            acts=["own_failure", "backup_deadline"],
        )
        with pytest.raises(StateRefused) as exc_act:
            renew_backup_deadline(
                store, key="15m", due_s=2700, body="renewed", act="unlisted_act", env={}, now=2000.0
            )
        assert exc_act.value.code == "act_not_listed"

        r2 = renew_backup_deadline(
            store,
            key="15m",
            due_s=2700,
            body="job:wsl-backup-15m invocation inv-b2 receipt ok",
            act="backup_deadline",
            env={},
            now=2000.0,
        )
        assert r2["n"] == 2 and r2["supersedes"] == first["message_id"]
        assert r2["message"]["key"] == "backup-due:15m:2"
        assert r2["message"]["sender"] == "job:wsl-backup-15m"
        assert r2["message"]["supersedes"] == first["message_id"]

        bd = room.backup_deadline("15m")["data"]
        assert bd["key"] == "15m" and bd["n"] == 2 and bd["message_id"] == r2["message_id"]
        assert bd["message"]["id"] == r2["message_id"] and bd["message"]["key"] == "backup-due:15m:2"
        assert room.backup_deadline("missing-key")["code"] == "not_found"
    finally:
        store.close()


# ------------------------------------------------------------------ 7. Archive targets & program archives (§11.5)


def test_archive_targets_and_program_archives_open_refusal_and_bases(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    store = _make_full_store()
    room = Room.over(store)
    sha_ok = "a" * 64
    sha_other = "b" * 64
    try:
        with store.write("state") as tx:
            _seed_program(tx, "[ap:ARC001]", lifecycle="open")
            _seed_program(tx, "[ap:ARC002]", lifecycle="sealed")
            _seed_program(tx, "[ap:ARC003]", lifecycle="sealed")
            _seed_program(tx, "[ap:ARC004]", lifecycle="sealed")
            _seed_session(tx, "mgr-1", role="manager", seat="role:primary", holds_seat=1)
            _seed_session(tx, "lead-1", role="conductor", program="[ap:ARC001]", seat="program:[ap:ARC001]", holds_seat=1)
            # [ap:40QKKD] rev 5 §2.1/§2.2: record_program_archive checks Room.running_sessions (live_state = 'running').
            _seed_session(tx, "stray-open", role="worker", program="[ap:ARC002]", live_state="running")
            _seed_session(tx, "closed-3", role="worker", program="[ap:ARC003]", live_state="stopped")
            _seed_session(tx, "other-w", role="worker")

        # set_archive_target: program holder and primary admitted; third party refused.
        with pytest.raises(StateRefused) as exc_na:
            set_archive_target(store, program="[ap:ARC001]", dock="[ap:DCK001]", caller="other-w", env={}, now=200.0)
        assert exc_na.value.code == "no_authority"

        t1 = set_archive_target(store, program="[ap:ARC001]", dock="[ap:DCK001]", caller="lead-1", env={}, now=201.0)
        assert t1["dock"] == "[ap:DCK001]" and t1["set_by"] == "lead-1"
        t2 = set_archive_target(store, program="[ap:ARC001]", dock="[ap:DCK002]", caller="mgr-1", env={}, now=202.0)
        assert t2["dock"] == "[ap:DCK002]" and t2["set_by"] == "mgr-1"
        assert room.archive_target("[ap:ARC001]")["data"] == t2

        # record_program_archive refuses open lifecycle AND refuses sealed program with open session.
        with pytest.raises(StateRefused) as exc_open1:
            record_program_archive(
                store, program="[ap:ARC001]", archive_path="/arch/1.json", archive_sha256=sha_ok,
                basis="confirmed_delete", caller="mgr-1", env={}, now=210.0,
            )
        assert exc_open1.value.code == "program_still_open"
        with pytest.raises(StateRefused) as exc_open2:
            record_program_archive(
                store, program="[ap:ARC002]", archive_path="/arch/2.json", archive_sha256=sha_ok,
                basis="confirmed_delete", caller="mgr-1", env={}, now=210.0,
            )
        assert exc_open2.value.code == "program_still_open"

        # Invalid SHA refused.
        with pytest.raises(StateRefused) as exc_sha:
            record_program_archive(
                store, program="[ap:ARC003]", archive_path="/arch/3.json", archive_sha256="NOT-HEX",
                basis="operator_observed", caller="mgr-1", env={}, now=210.0,
            )
        assert exc_sha.value.code == "invalid_argument"

        # Sealed + 0 open sessions succeeds for primary operator_observed, idempotent repeat, conflict refused.
        pa1 = record_program_archive(
            store, program="[ap:ARC003]", archive_path="/arch/3.json", archive_sha256=sha_ok,
            basis="operator_observed", caller="mgr-1", env={}, now=215.0,
        )
        assert pa1["changed"] is True and pa1["basis"] == "operator_observed"
        pa1_dup = record_program_archive(
            store, program="[ap:ARC003]", archive_path="/arch/3.json", archive_sha256=sha_ok,
            basis="operator_observed", caller="mgr-1", env={}, now=216.0,
        )
        assert pa1_dup["changed"] is False and pa1_dup["observed_at"] == 215.0
        with pytest.raises(StateRefused) as exc_conf:
            record_program_archive(
                store, program="[ap:ARC003]", archive_path="/arch/3.json", archive_sha256=sha_other,
                basis="operator_observed", caller="mgr-1", env={}, now=217.0,
            )
        assert exc_conf.value.code == "already_archived"
        assert room.program_archive("[ap:ARC003]")["data"]["archive_sha256"] == sha_ok

        # Attested job:oc-archive-daily admitted for confirmed_delete, refused for operator_observed.
        _setup_attested_unit(
            tmp_path,
            monkeypatch,
            unit_name="oc-archive-daily.service",
            actor_id="job:oc-archive-daily",
            acts=["own_failure", "notice", "archive_program"],
        )
        with pytest.raises(StateRefused) as exc_obs:
            record_program_archive(
                store, program="[ap:ARC004]", archive_path="/arch/4.json", archive_sha256=sha_ok,
                basis="operator_observed", attested_actor=True, act="archive_program", env={}, now=220.0,
            )
        assert exc_obs.value.code == "no_authority"

        pa4 = record_program_archive(
            store, program="[ap:ARC004]", archive_path="/arch/4.json", archive_sha256=sha_ok,
            basis="confirmed_delete", attested_actor=True, act="archive_program", env={}, now=221.0,
        )
        assert pa4["changed"] is True and pa4["observed_by"] == "job:oc-archive-daily"
    finally:
        store.close()


# ------------------------------------------------------------------ 8. Halt recovery & X-13 (X1 + X21)


def test_halt_recovery_x1_preflight_inheritance_and_x21_both_mail_step_and_pass_one(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Preflight reads halt.lock cleanly outside SQLite.
    lock_path = tmp_path / "halt.lock"
    assert read_halt_recovery_preflight(lock_path) == {"state": "absent", "incident_id": None}
    lock_path.write_text("{corrupt", encoding="utf-8")
    assert read_halt_recovery_preflight(lock_path) == {"state": "unreadable", "incident_id": None}
    lock_path.write_text(json.dumps({"incident": "inc-2026-01"}), encoding="utf-8")
    pf_active = read_halt_recovery_preflight(lock_path)
    assert pf_active == {"state": "active", "incident_id": "inc-2026-01"}

    # Private F1 config in tmp_path so real production F1 X1 executes with zero live-file coupling.
    oc_cfg = tmp_path / "oc_config.json"
    oc_cfg.write_text(
        json.dumps({"max_live_manager_forks": 12, "fork_context_limit": 0.65}),
        encoding="utf-8",
    )
    monkeypatch.setattr(login_fillers, "DEFAULT_OC_CONFIG_PATH", oc_cfg)

    store = _make_full_store()
    room = Room.over(store)
    try:
        with store.write("state") as tx:
            _seed_program(tx, "[ap:REC001]", kind="quick", lifecycle="open")
            _seed_session(tx, "mgr-pri", engine="opencode", role="manager", seat="role:primary", holds_seat=1)
            m_pri_init = tx.execute(
                "INSERT INTO messages (key, kind, sender, \"to\", body, wake, delivery, created_at, state, claims, passed_to, passed_seq) "
                "VALUES ('pri-init', 'steer', 'mgr-pri', 'role:primary', 'init', 'now', 'steer', 90.0, 'passed', 1, 'mgr-pri', 1)"
            ).lastrowid
            tx.execute("UPDATE sessions SET seat_input = ?, covered_seq = 1 WHERE id = 'mgr-pri'", (m_pri_init,))
            _seed_session(tx, "mgr-nonpri", engine="opencode", role="manager")
            _seed_session(tx, "ord-wkr", engine="opencode", role="worker")

        assert "operations" in start_write_modules()

        def _try_start(
            sid: str,
            *,
            role: str,
            parent: str,
            caller: str,
            program: str | None = None,
            start_args: dict[str, Any] | None = None,
            preflight: dict[str, Any] | None = None,
        ) -> dict[str, Any]:
            with store.write(start_write_modules()) as tx:
                return sessions.start(
                    tx,
                    core_row={
                        "id": sid,
                        "engine": "opencode",
                        "role": role,
                        "parent": parent,
                        "program": program,
                        "program_kind": "program" if program else "freestanding",
                        "close_on_done": 0,
                        "requested_model": "openai/gpt-6-sol",
                    },
                    caller_check={"caller": caller, "env": {}},
                    start_args=start_args,
                    preflight=preflight,
                    now=500.0,
                )

        # Gate refusals for halt_recovery=True.
        with pytest.raises(StateRefused) as e1:
            _try_start(
                "fk-nopf", role="manager_fork", parent="mgr-pri", caller="mgr-pri",
                start_args={"halt_recovery": True, "override_context": True}, preflight=None,
            )
        assert e1.value.code == "halt_lock_not_preflighted"

        with pytest.raises(StateRefused) as e2:
            _try_start(
                "fk-abs", role="manager_fork", parent="mgr-pri", caller="mgr-pri",
                start_args={"halt_recovery": True, "override_context": True},
                preflight={"halt_lock": {"state": "absent", "incident_id": None}},
            )
        assert e2.value.code == "no_active_halt"

        with pytest.raises(StateRefused) as e3:
            _try_start(
                "fk-unr", role="manager_fork", parent="mgr-pri", caller="mgr-pri",
                start_args={"halt_recovery": True, "override_context": True},
                preflight={"halt_lock": {"state": "unreadable", "incident_id": None}},
            )
        assert e3.value.code == "halt_lock_unreadable"

        with pytest.raises(StateRefused) as e4:
            _try_start(
                "wkr-hr", role="worker", parent="mgr-pri", caller="mgr-pri",
                start_args={"halt_recovery": True},
                preflight={"halt_lock": pf_active},
            )
        assert e4.value.code == "halt_recovery_requires_manager_fork"

        with pytest.raises(StateRefused) as e5:
            _try_start(
                "fk-nonpri", role="manager_fork", parent="mgr-nonpri", caller="mgr-nonpri",
                start_args={"halt_recovery": True, "override_context": True},
                preflight={"halt_lock": pf_active},
            )
        assert e5.value.code == "no_authority"

        # Admitted primary manager_fork --halt-recovery registers (inc-2026-01, fk-rec).
        _try_start(
            "fk-rec", role="manager_fork", parent="mgr-pri", caller="mgr-pri",
            start_args={"halt_recovery": True, "override_context": True},
            preflight={"halt_lock": pf_active},
        )
        hr_fk = room.halt_recovery_session("inc-2026-01", "fk-rec")
        assert hr_fk["ok"] is True and hr_fk["data"]["granted_by"] == "mgr-pri"

        # Child started by fk-rec inherits (inc-2026-01, wkr-rec) automatically.
        _try_start(
            "wkr-rec", role="worker", parent="fk-rec", caller="fk-rec",
            program="[ap:REC001]",
            start_args={},
            preflight={"halt_lock": pf_active},
        )
        hr_w = room.halt_recovery_session("inc-2026-01", "wkr-rec")
        assert hr_w["ok"] is True and hr_w["data"]["granted_by"] == "fk-rec"

        # Child started by non-recovery session does NOT inherit.
        _try_start(
            "wkr-plain", role="worker", parent="ord-wkr", caller="ord-wkr",
            start_args={},
            preflight={"halt_lock": pf_active},
        )
        assert room.halt_recovery_session("inc-2026-01", "wkr-plain")["code"] == "not_found"

        # Bind wkr-rec to program:[ap:REC001] and queue 3 messages: primary, program:[ap:REC001], and ord-wkr.
        with store.write("state") as tx:
            tx.execute(
                "UPDATE sessions SET seat = 'program:[ap:REC001]', seat_number = 1, holds_seat = 1 WHERE id = 'wkr-rec'"
            )
            m_pri = tx.execute(
                "INSERT INTO messages (key, kind, sender, \"to\", body, wake, delivery, created_at, state, claims) "
                "VALUES ('tripwire:inc-2026-01', 'notice', 'job:oc-tripwire', 'role:primary', 'halted', 'now', 'steer', 510.0, 'waiting', 0)"
            ).lastrowid
            m_rec = tx.execute(
                "INSERT INTO messages (key, kind, sender, \"to\", body, wake, delivery, created_at, state, claims) "
                "VALUES ('rec-m1', 'steer', 'fk-rec', 'program:[ap:REC001]', 'fix it', 'now', 'steer', 511.0, 'waiting', 0)"
            ).lastrowid
            tx.execute("UPDATE sessions SET seat_input = ? WHERE id = 'wkr-rec'", (m_rec,))
            m_ord = tx.execute(
                "INSERT INTO messages (key, kind, sender, \"to\", body, wake, delivery, created_at, state, claims) "
                "VALUES ('ord-m1', 'steer', 'mgr-pri', 'ord-wkr', 'hold me', 'now', 'steer', 512.0, 'waiting', 0)"
            ).lastrowid

        # Live X21 through Mail.step (_ReadOnlyTxView(snap))!
        launched: list[list[str]] = []
        mail = Mail(store, clock=lambda: 520.0)
        step_res = mail.step(
            now=520.0,
            halt_lock_path=lock_path,
            launch_unit=lambda cmd: launched.append(list(cmd)),
            catalog=_CATALOG,
        )
        assert step_res["errors"] == []
        picked_ids = {item["id"] for item in step_res["picked"]}
        assert picked_ids == {m_pri, m_rec}
        assert m_ord not in picked_ids
        assert len(launched) == 2
        assert all("--halt-incident" in cmd and "inc-2026-01" in cmd for cmd in launched)

        # Live X21 through pass_one (Store.write('state') Tx)!
        delivered: list[str] = []

        def _fake_prompt(sid: str, text: str, *, delivery: str, id: str) -> tuple[int, dict[str, Any]]:
            delivered.append(sid)
            return (200, {"ok": True})

        res_ord = pass_one(
            store, m_ord,
            halt_incident="inc-2026-01",
            halt_lock_path=lock_path,
            opencode_prompt=_fake_prompt,
            capture_self_witness=lambda _pid: dict(_WITNESS),
            catalog=_CATALOG,
            clock=lambda: 525.0,
        )
        assert res_ord["claimed"] is False and res_ord["reason"] == "halt_in_force"
        assert room.message(m_ord)["data"]["state"] == "waiting"

        res_rec = pass_one(
            store, m_rec,
            halt_incident="inc-2026-01",
            halt_lock_path=lock_path,
            opencode_prompt=_fake_prompt,
            capture_self_witness=lambda _pid: dict(_WITNESS),
            catalog=_CATALOG,
            clock=lambda: 526.0,
        )
        assert res_rec["outcome"] == "passed"
        assert "wkr-rec" in delivered

        res_pri = pass_one(
            store, m_pri,
            halt_incident="inc-2026-01",
            halt_lock_path=lock_path,
            opencode_prompt=_fake_prompt,
            capture_self_witness=lambda _pid: dict(_WITNESS),
            catalog=_CATALOG,
            clock=lambda: 527.0,
        )
        assert res_pri["outcome"] == "passed"
        assert "mgr-pri" in delivered
    finally:
        store.close()

    # X21 fails closed unknown_coverage when halt_recovery_sessions table is absent!
    bare = Store.memory()
    state_schema.ensure(bare)
    try:
        with bare.write("state") as tx:
            _seed_session(tx, "ord-bare", role="worker")
        x21 = identity.load_extension_fillers().get_hook("F8", "X21")
        assert x21 is not None
        with bare.write("state") as tx:
            with pytest.raises(StateRefused) as exc_uc:
                x21(tx, resolved_to="ord-bare", incident_id="inc-missing-tbl")
            assert exc_uc.value.code == "unknown_coverage"
    finally:
        bare.close()


# ------------------------------------------------------------------ 9. Production TOML + 12 Room index plans


def test_production_toml_f8_filler_and_45_fields_one_to_one() -> None:
    exts = identity.load_extension_fillers()
    for iface in ("X1", "X5", "X7", "X21"):
        assert exts.get_hook("F8", iface) is not None
        assert exts.store_modules_for("F8", iface) == frozenset({"operations"})

    raw = tomllib.loads(identity.DEFAULT_OWNERSHIP_CONFIG.read_text(encoding="utf-8"))
    ops_fields = [r for r in raw["fields"] if r["block"].startswith("engine.operations.")]
    assert len(ops_fields) == 60

    required_keys = ("block", "field", "plane", "table", "column", "owner_script", "moment")
    seen_pairs: list[tuple[str, str]] = []
    for row in ops_fields:
        assert set(required_keys).issubset(row.keys()), f"missing required keys in {row!r}"
        for k in required_keys:
            assert isinstance(row[k], str) and row[k].strip(), f"empty {k} in {row!r}"
        assert row["plane"] == "managed"
        assert row["block"] == f"engine.operations.{row['table']}"
        assert row["field"] == row["column"]
        seen_pairs.append((row["table"], row["column"]))

    assert len(seen_pairs) == len(set(seen_pairs)), "duplicate (table, column) in engine.operations.* fields"

    store = Store.memory()
    try:
        state_schema.ensure(store)
        operations_ensure(store)
        created_pairs: set[tuple[str, str]] = set()
        for tbl in _EXPECTED_TABLES:
            for col in store.read(f"PRAGMA table_info({tbl})"):
                created_pairs.add((tbl, col["name"]))
        assert set(seen_pairs) == created_pairs
    finally:
        store.close()


def test_all_twelve_operations_room_readers_use_index_never_table_scan_and_fail_closed_when_absent() -> None:
    # 1. All 12 operations Room readers return unknown_coverage when operations tables are absent.
    bare = Store.memory()
    state_schema.ensure(bare)
    try:
        broom = Room.over(bare)
        absent_calls = [
            broom.opencode_restart_request("req-1"),
            broom.opencode_restart_requests(),
            broom.opencode_restart_requests(admission_state="ready"),
            broom.opencode_restart_run("run-1"),
            broom.opencode_restart_runs(),
            broom.opencode_restart_runs(state="started"),
            broom.standing_stand_down("role:inbox"),
            broom.program_wait("[ap:IDX001]"),
            broom.program_waits(),
            broom.delete_guard_mode(),
            broom.backup_deadline("15m"),
            broom.archive_target("[ap:IDX001]"),
            broom.program_archive("[ap:IDX001]"),
            broom.halt_recovery_session("inc-1", "ses-1"),
            broom.lifecycle_disposition("ses-1"),
            broom.lifecycle_dispositions(),
            broom.flood_status(),
        ]
        for ans in absent_calls:
            assert ans["ok"] is False and ans["code"] == "unknown_coverage", ans
    finally:
        bare.close()

    # 2. Un-hinted EXPLAIN QUERY PLAN across all 12 readers (every filter & cursor variant): ZERO SCAN, ZERO TEMP B-TREE.
    store = _make_full_store()
    try:
        with store.write("state") as tx:
            _seed_program(tx, "[ap:IDX001]", lifecycle="sealed")
            _seed_program(tx, "[ap:IDX002]", lifecycle="open")
            _seed_session(tx, "mgr-1", role="manager", seat="role:primary", holds_seat=1)
            _seed_session(tx, "cc-ld-1", engine="claude", role="worker", generation=1)
            _seed_session(tx, "cc-ld-2", engine="claude", role="worker", generation=1)
            mid = tx.execute(
                "INSERT INTO messages (key, kind, sender, \"to\", body, wake, delivery, created_at, state, claims) "
                "VALUES ('backup-due:15m:1', 'ring', 'mgr-1', 'role:primary', 'due', 'at:999', 'steer', 100.0, 'waiting', 0)"
            ).lastrowid

        with store.write("operations") as tx:
            tx.execute(
                "INSERT INTO opencode_restart_runs VALUES "
                "('run-1', 'b1', 'started', 10.0, NULL, NULL), "
                "('run-2', 'b1', 'started', 11.0, NULL, NULL), "
                "('run-3', 'b1', 'completed', 12.0, 13.0, '{}')"
            )
            tx.execute(
                "INSERT INTO opencode_restart_requests VALUES "
                "('req-1', 'mgr-1', 10.0, 'assigned', 10.5, NULL, 'run-1', NULL, NULL, NULL), "
                "('req-2', 'mgr-1', 11.0, 'ready', 11.5, NULL, NULL, NULL, NULL, NULL), "
                "('req-3', 'mgr-1', 12.0, 'ready', 12.5, NULL, NULL, NULL, NULL, NULL)"
            )
            record_standing_stand_down(tx, seat="role:inbox", seat_number=2, stood_down_by="mgr-1", now=20.0)
            tx.execute(
                "INSERT INTO program_waits VALUES ('[ap:IDX001]', 30.0, 'mgr-1'), ('[ap:IDX002]', 31.0, 'mgr-1')"
            )
            tx.execute("INSERT INTO delete_guard_mode VALUES (1, 'enforce', 1, 40.0, 'mgr-1')")
            tx.execute("INSERT INTO backup_deadlines VALUES ('15m', 1, ?)", (mid,))
            tx.execute("INSERT INTO archive_targets VALUES ('[ap:IDX001]', '[ap:DCK001]', 'mgr-1', 50.0)")
            tx.execute(
                "INSERT INTO program_archives VALUES ('[ap:IDX001]', '/a.json', ?, 'mgr-1', 60.0, 'operator_observed')",
                ("c" * 64,),
            )
            record_halt_recovery_session(tx, incident_id="inc-1", session_id="mgr-1", granted_by="mgr-1", now=70.0)
            tx.execute(
                "INSERT INTO lifecycle_dispositions VALUES "
                "('cc-ld-1', 1, 'settled', 'gone', 'mgr-1', 80.0), "
                "('cc-ld-2', 1, 'kept', 'investigating', 'mgr-1', 81.0)"
            )
            tx.execute(
                "INSERT INTO flood_holds VALUES "
                "('role:desk', 'held', 1, 82.0, 50, ?, 0, NULL, NULL)",
                (mid,),
            )

        room = Room.over(store)
        traced: list[str] = []
        store.db.set_trace_callback(traced.append)
        try:
            assert room.opencode_restart_request("req-1")["ok"] is True
            rq_all_1 = room.opencode_restart_requests(limit=1)
            assert rq_all_1["ok"] is True and rq_all_1["has_more"] is True
            assert room.opencode_restart_requests(limit=1, cursor=rq_all_1["next_cursor"])["ok"] is True
            rq_rdy_1 = room.opencode_restart_requests(admission_state="ready", limit=1)
            assert rq_rdy_1["ok"] is True and rq_rdy_1["has_more"] is True
            assert room.opencode_restart_requests(
                admission_state="ready", limit=1, cursor=rq_rdy_1["next_cursor"]
            )["ok"] is True

            assert room.opencode_restart_run("run-1")["ok"] is True
            rn_all_1 = room.opencode_restart_runs(limit=1)
            assert rn_all_1["ok"] is True and rn_all_1["has_more"] is True
            assert room.opencode_restart_runs(limit=1, cursor=rn_all_1["next_cursor"])["ok"] is True
            rn_st_1 = room.opencode_restart_runs(state="started", limit=1)
            assert rn_st_1["ok"] is True and rn_st_1["has_more"] is True
            assert room.opencode_restart_runs(state="started", limit=1, cursor=rn_st_1["next_cursor"])["ok"] is True

            assert room.standing_stand_down("role:inbox")["ok"] is True
            assert room.program_wait("[ap:IDX001]")["ok"] is True
            pw_1 = room.program_waits(limit=1)
            assert pw_1["ok"] is True and pw_1["has_more"] is True
            assert room.program_waits(limit=1, cursor=pw_1["next_cursor"])["ok"] is True
            assert room.delete_guard_mode()["ok"] is True
            assert room.backup_deadline("15m")["ok"] is True
            assert room.archive_target("[ap:IDX001]")["ok"] is True
            assert room.program_archive("[ap:IDX001]")["ok"] is True
            assert room.halt_recovery_session("inc-1", "mgr-1")["ok"] is True
            assert room.lifecycle_disposition("cc-ld-1")["ok"] is True
            ld_1 = room.lifecycle_dispositions(limit=1)
            assert ld_1["ok"] is True and ld_1["has_more"] is True
            assert room.lifecycle_dispositions(limit=1, cursor=ld_1["next_cursor"])["ok"] is True
            assert room.lifecycle_dispositions(disposition="kept")["ok"] is True
            assert room.lifecycle_dispositions(active_only=False)["ok"] is True
            assert room.flood_status()["ok"] is True
            assert room.recipient_disposition("role:primary", live=False)["ok"] is True
        finally:
            store.db.set_trace_callback(None)

        ops_selects = [
            s
            for s in traced
            if s.lstrip().upper().startswith("SELECT")
            and any(tbl in s for tbl in _EXPECTED_TABLES)
            and "engine_schema" not in s
        ]
        assert len(ops_selects) >= 19
        for sql in ops_selects:
            # Strip INDEXED BY hints to verify SQLite natively chooses SEARCH over PK/declared index.
            unhinted = sql
            for idx_name in (
                "opencode_restart_requests_state_id",
                "opencode_restart_runs_state",
                "idx_flood_holds_state_target",
            ):
                unhinted = unhinted.replace(f" INDEXED BY {idx_name}", "")
            plans = [r[3] for r in store.read("EXPLAIN QUERY PLAN " + unhinted)]
            assert plans, f"no query plan for: {unhinted}"
            for plan in plans:
                assert "SCAN " not in plan, f"table/index SCAN detected for: {unhinted} -> {plans}"
                assert "TEMP B-TREE" not in plan, f"TEMP B-TREE detected for: {unhinted} -> {plans}"
                assert "SEARCH " in plan, f"expected SEARCH plan for: {unhinted} -> {plans}"
    finally:
        store.close()
