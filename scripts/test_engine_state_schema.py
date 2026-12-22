"""P2/B3 tests for locked packet-d33 core state DDL, constraints, indexes, Store ownership, B1 floors, and 95 ownership rows."""
from __future__ import annotations

import os
from pathlib import Path
import sqlite3
import tomllib

import pytest

from engine.desk.schema import DESK_SCHEMA
from engine.identity import DEFAULT_OWNERSHIP_CONFIG, load_non_session_actors
from engine.mark.schema import SCHEMA as MARK_SCHEMA
from engine.state.schema import SCHEMA_NAME, STATE_SCHEMA, ensure
import engine.store as engine_store
from engine.store import MODULES, StaleBuildError, Store, StoreError, WriteRefused


def _open_under(folder: Path) -> list[str]:
    held = []
    for fd in os.listdir("/proc/self/fd"):
        try:
            target = os.readlink(f"/proc/self/fd/{fd}")
        except OSError:
            continue
        if target.startswith(f"{folder}/"):
            held.append(target)
    return held


def _insert_session(tx, session_id: str, **overrides) -> None:
    row = {
        "id": session_id,
        "engine": "claude",
        "role": "worker",
        "holds_seat": 0,
        "covered_seq": 0,
        "close_on_done": 0,
    }
    row.update(overrides)
    if tx.store._versions["state"] >= 16:
        row.setdefault("live_state", "running")
    cols = ", ".join(row.keys())
    placeholders = ", ".join("?" for _ in row)
    tx.execute(f"INSERT INTO sessions({cols}) VALUES ({placeholders})", tuple(row.values()))


def _insert_message(tx, key: str, **overrides) -> None:
    row = {
        "key": key,
        "kind": "steer",
        "to": "cc-1",
        "wake": "now",
        "delivery": "steer",
        "created_at": 1.0,
        "state": "waiting",
        "claims": 0,
    }
    row.update(overrides)
    cols = ", ".join(f'"{c}"' if c == "to" else c for c in row.keys())
    placeholders = ", ".join("?" for _ in row)
    tx.execute(f"INSERT INTO messages({cols}) VALUES ({placeholders})", tuple(row.values()))


def test_app_act_migration_keeps_old_rows_null():
    """An additive migration records no invented act or stop_note for sessions born before the facts existed."""
    with Store.memory() as store:
        store.schema("state", STATE_SCHEMA[:9], min_writer_version=9, min_reader_version=9)
        with store.write("state") as tx:
            _insert_session(tx, "old-writer", role="worker")
        assert ensure(store) == 20
        row = store.read("SELECT app_act, stop_note FROM sessions WHERE id = 'old-writer'")[0]
        assert row["app_act"] is None
        assert row["stop_note"] is None


def test_stop_note_migration_from_step_10_preserves_app_act_and_keeps_old_rows_null():
    """Step 11 adds nullable sessions.stop_note without disturbing Step 10 app_act or backfilling old rows."""
    with Store.memory() as store:
        store.schema("state", STATE_SCHEMA[:10], min_writer_version=9, min_reader_version=9)
        with store.write("state") as tx:
            _insert_session(tx, "prior-act", role="worker", app_act="note_writer")
            _insert_session(tx, "prior-plain", role="worker")
        assert ensure(store) == 20
        rows = store.read("SELECT id, app_act, stop_note FROM sessions ORDER BY id")
        assert [(r["id"], r["app_act"], r["stop_note"]) for r in rows] == [
            ("prior-act", "note_writer", None),
            ("prior-plain", None, None),
        ]


def test_state_12_floors_refuse_every_floor_9_to_11_reader_and_writer_before_any_query(tmp_path, monkeypatch):
    """Step 12 narrows partial indexes, so floors 12/12 stop v9-v11 code at the compatibility check (spec [ap:8A9S5O])."""
    path = tmp_path / "floors.sqlite3"
    with Store.open(path, create=True) as store:
        ensure(store)
        with store.write("state") as tx:
            _insert_session(tx, "ordinary")
    for prior_version in (9, 10, 11):
        monkeypatch.setitem(engine_store.SCHEMA_CODE_VERSIONS, "state", (prior_version, "kept"))
        with pytest.raises(StaleBuildError) as reader_exc:
            with Store.reader(path, raise_on_stale=True) as reader:
                reader.check_reader_floors()
        assert reader_exc.value.floor_kind == "reader"
        with pytest.raises(StaleBuildError):
            with Store.open(path) as old_writer:
                old_writer.schema("state", STATE_SCHEMA[:prior_version], min_writer_version=9, min_reader_version=9)


def test_ensure_raises_both_floors_to_12_in_the_step_12_transaction():
    with Store.memory() as store:
        store.schema("state", STATE_SCHEMA[:11], min_writer_version=9, min_reader_version=9)
        assert store.schema("state", STATE_SCHEMA[:12], min_writer_version=12, min_reader_version=12) == 12
        row = store.read("SELECT version, min_writer_version, min_reader_version FROM engine_schema WHERE name = 'state'")[0]
        assert (row["version"], row["min_writer_version"], row["min_reader_version"]) == (12, 12, 12)


def test_core_tables_and_their_indexes():
    store = Store.memory()
    try:
        assert SCHEMA_NAME == "state"
        assert len(STATE_SCHEMA) == 20
        assert ensure(store) == 20
        assert ensure(store) == 20  # idempotent

        schema_row = store.read(
            "SELECT name, version, updated_at, min_writer_version, min_reader_version "
            "FROM engine_schema WHERE name = 'state'"
        )
        assert len(schema_row) == 1
        assert (
            schema_row[0]["name"],
            schema_row[0]["version"],
            schema_row[0]["min_writer_version"],
            schema_row[0]["min_reader_version"],
        ) == ("state", 20, 20, 19)
        assert schema_row[0]["updated_at"] > 0

        created_tables = set(store.tables()) - {"engine_schema"}
        assert created_tables == {"programs", "sessions", "messages", "cutover", "session_stop_receipts"}
        for piece_table in (
            "records", "warm_bases", "login_selection", "purges", "dev_roots", "snapshots",
            "neon_gate", "opencode_restart_requests",
        ):
            assert piece_table not in created_tables

        expected_columns = {
            "programs": [
                "id", "kind", "title", "started_at", "started_by", "excluded_families",
                "paused_until", "stance", "stance_note", "stance_until", "stance_at",
                "stance_by", "lifecycle", "sealed_at", "sealed_by", "pause_why",
                "pause_ref", "notes_ap", "skyview", "brief", "project_map", "export_opt_out",
                "folder_name",
            ],
            "sessions": [
                "id", "engine", "program", "socket", "parent", "role", "model",
                "requested_model", "requested_ladder", "requested_rung", "generation",
                "pid", "pid_start", "boot_id", "binding_sha256", "spool", "read_offset",
                "seat", "seat_number", "holds_seat", "seat_input", "covered_seq",
                "stop_kind", "stopped_at", "context_tokens", "context_window",
                "context_at", "started_at", "started_by_job", "close_requested_at",
                "close_requested_by", "engine_session_id", "program_kind",
                "transcript_path", "run_dir", "run_scope", "drained_generation",
                "close_on_done", "label", "excluded_families", "prompt_source",
                "row", "context_target", "login", "login_dir", "login_scope", "pool", "pool_read",
                "cwd", "effort", "app_act", "stop_note",
                "parked_reason", "parked_generation", "parked_at", "idle_at",
                "live_state", "last_activity_at", "stop_act_generation", "explicit_closed",
            ],
            "messages": [
                "id", "key", "kind", "sender", "to", "body", "record", "reply_to",
                "supersedes", "carry_of", "wake", "delivery", "created_at", "state",
                "passed_to", "native_id", "generation", "claim_pid", "claim_start",
                "claim_boot", "claims", "rang_on", "marked_at", "passed_at",
                "passed_seq", "replied_at", "reply_error", "refused_at", "refused_why",
                "returned_why", "body_dropped_at",
                "door", "original_text", "reply_segments_json", "author_kind",
                "ref",
            ],
            "cutover": ["id", "boot_id", "recorded_at"],
            "session_stop_receipts": [
                "stop_id", "session_id", "engine", "generation", "target_witness_json",
                "intent_kind", "actor", "entry_point", "door", "recorded_at", "source_commit",
                "requester_json", "finish_mode", "boundary_json", "completion_json",
                "actuation_json", "result_json",
            ],
        }
        assert (len(expected_columns["programs"]), len(expected_columns["sessions"]),
                 len(expected_columns["messages"]), len(expected_columns["cutover"])) == (23, 60, 36, 3)

        for table, want_cols in expected_columns.items():
            info = store.read(f"PRAGMA table_info({table})")
            got_cols = [r["name"] for r in info]
            assert got_cols == want_cols, f"{table} columns mismatch"
            assert [r["name"] for r in info if r["pk"] > 0] == [
                "stop_id" if table == "session_stop_receipts" else "id"
            ]
            assert [r["name"] for r in info if r["dflt_value"] is not None] == [], f"{table} has defaults"
            assert store.read(f"PRAGMA foreign_key_list({table})") == [], f"{table} has foreign keys"
            table_sql = store.table_sql(table)
            assert table_sql is not None
            assert "DEFAULT" not in table_sql.upper(), f"{table} SQL contains DEFAULT"
            assert "FOREIGN KEY" not in table_sql.upper(), f"{table} SQL contains FOREIGN KEY"
            assert "REFERENCES" not in table_sql.upper(), f"{table} SQL contains REFERENCES"

        # Zero triggers in core DDL (immutability of started_by_job is a writer rule).
        assert store.read("SELECT name FROM sqlite_master WHERE type = 'trigger'") == []

        prog_info = {r["name"]: r for r in store.read("PRAGMA table_info(programs)")}
        assert [name for name, r in prog_info.items() if r["notnull"]] == ["id"]

        sess_info = {r["name"]: r for r in store.read("PRAGMA table_info(sessions)")}
        sbj = sess_info["started_by_job"]
        assert sbj["type"] == "TEXT" and sbj["notnull"] == 0 and sbj["dflt_value"] is None and sbj["pk"] == 0
        sn = sess_info["stop_note"]
        assert sn["type"] == "TEXT" and sn["notnull"] == 0 and sn["dflt_value"] is None and sn["pk"] == 0

        msg_info = {r["name"]: r for r in store.read("PRAGMA table_info(messages)")}
        dlv = msg_info["delivery"]
        assert dlv["type"] == "TEXT" and dlv["notnull"] == 1 and dlv["dflt_value"] is None and dlv["pk"] == 0
        messages_sql = store.table_sql("messages")
        assert messages_sql is not None
        assert "CHECK (delivery IN ('steer', 'queue'))" in messages_sql
        assert "DEFAULT" not in messages_sql.upper()

        for forbidden_col in (
            "close_door", "fork_call", "requested_variant",
            "model_switch_pid", "model_switch_start", "model_switch_boot",
        ):
            assert forbidden_col not in expected_columns["sessions"]
        assert "sealed_door" not in expected_columns["programs"]
        for f4_col in ("door", "original_text", "reply_segments_json", "author_kind"):
            assert f4_col in expected_columns["messages"]

        # Exact named indexes on messages (12, zero sqlite_autoindex_*) and sessions (16).
        msg_idx_rows = store.read("PRAGMA index_list(messages)")
        assert not any(r["name"].startswith("sqlite_autoindex_") for r in msg_idx_rows)
        assert all(r["origin"] == "c" for r in msg_idx_rows)
        msg_indexes = {
            r["name"]: (
                r["unique"],
                r["partial"],
                [c["name"] for c in store.read(f"PRAGMA index_info({r['name']})")],
            )
            for r in msg_idx_rows
        }
        assert len(msg_indexes) == 12
        assert msg_indexes == {
            "idx_messages_key": (1, 0, ["key"]),
            "idx_messages_passing_passed_to": (1, 1, ["passed_to"]),
            "idx_messages_supersedes": (0, 0, ["supersedes"]),
            "idx_messages_state": (0, 0, ["state"]),
            "idx_messages_carry_of": (0, 0, ["carry_of"]),
            "idx_messages_passed_to_state": (0, 0, ["passed_to", "state"]),
            "idx_messages_owes_work": (0, 1, ["passed_to", "passed_seq"]),
            "idx_messages_to_state_id": (0, 0, ["to", "state", "id"]),
            "idx_messages_drop_body": (0, 1, ["id"]),
            "idx_messages_to_wake_id": (0, 1, ["to", "wake", "id"]),
            "idx_messages_ref": (0, 1, ["ref"]),
            "idx_messages_sender_id": (0, 0, ["sender", "id"]),
        }

        sess_idx_rows = [r for r in store.read("PRAGMA index_list(sessions)") if r["origin"] == "c"]
        sess_indexes = {
            r["name"]: (
                r["unique"],
                r["partial"],
                [c["name"] for c in store.read(f"PRAGMA index_info({r['name']})")],
            )
            for r in sess_idx_rows
        }
        assert len(sess_indexes) == 17
        assert sess_indexes == {
            "idx_sessions_seat_held": (1, 1, ["seat"]),
            "idx_sessions_seat_seat_number": (0, 1, ["seat", "seat_number"]),
            "idx_sessions_engine_session_id": (0, 0, ["engine_session_id"]),
            "idx_sessions_open_engine_role": (0, 1, ["engine", "role"]),
            "idx_sessions_open_parent_role": (0, 1, ["parent", "role"]),
            "idx_sessions_socket": (0, 0, ["socket"]),
            "idx_sessions_program": (0, 0, ["program"]),
            "idx_sessions_started_at": (0, 0, ["started_at"]),
            "idx_sessions_open_label": (1, 1, ["label"]),
            "sessions_open_login_idx": (0, 1, ["login"]),
            "sessions_open_pool_idx": (0, 1, ["engine", "pool"]),
            "idx_sessions_program_live_state": (0, 1, ["program", "live_state"]),
            "idx_sessions_open_started_at": (0, 1, ["started_at"]),
            "idx_sessions_stopped_activity": (0, 1, ["last_activity_at", "id"]),
            "idx_sessions_stopped_undrained": (0, 1, ["engine", "id"]),
            "idx_sessions_parent_id": (0, 1, ["parent", "id"]),
            "idx_sessions_daily_counted": (0, 1, ["started_by_job", "id"]),
        }
        prog_indexes = {
            r["name"]: (
                r["unique"],
                r["partial"],
                [c["name"] for c in store.read(f"PRAGMA index_info({r['name']})")],
            )
            for r in store.read("PRAGMA index_list(programs)") if r["origin"] == "c"
        }
        assert prog_indexes == {
            "idx_programs_folder_name": (1, 1, ["folder_name"]),
        }
        assert store.read("PRAGMA index_list(cutover)") == []

        master_indexes = {
            r["name"]: (r["tbl_name"], r["sql"])
            for r in store.read("SELECT name, tbl_name, sql FROM sqlite_master WHERE type = 'index' AND sql IS NOT NULL")
        }
        receipt_indexes = {
            r["name"]: (
                r["unique"], r["partial"],
                [c["name"] for c in store.read(f"PRAGMA index_info({r['name']})")],
            )
            for r in store.read("PRAGMA index_list(session_stop_receipts)") if r["origin"] == "c"
        }
        assert receipt_indexes == {
            "idx_session_stop_receipts_history": (0, 0, ["session_id", "recorded_at", "stop_id"]),
            "idx_session_stop_receipts_pending": (0, 1, ["session_id", "generation", "stop_id"]),
        }
        assert set(master_indexes) == set(msg_indexes) | set(sess_indexes) | set(prog_indexes) | set(receipt_indexes)

        # Valid and invalid CHECKs on programs.
        with store.write("state") as tx:
            tx.execute("INSERT INTO programs(id) VALUES ('[ap:P00001]')")
            for idx, kind in enumerate((None, "full", "quick")):
                tx.execute("INSERT INTO programs(id, kind) VALUES (?, ?)", (f"[ap:PK000{idx}]", kind))
            for idx, stance in enumerate((None, "done", "halted", "waiting")):
                tx.execute("INSERT INTO programs(id, stance) VALUES (?, ?)", (f"[ap:PS000{idx}]", stance))
            for idx, lc in enumerate((None, "open", "sealed")):
                tx.execute("INSERT INTO programs(id, lifecycle) VALUES (?, ?)", (f"[ap:PL000{idx}]", lc))
            for idx, opt in enumerate((None, 0, 1)):
                tx.execute("INSERT INTO programs(id, export_opt_out) VALUES (?, ?)", (f"[ap:PO000{idx}]", opt))
        for sql, args in (
            ("INSERT INTO programs(id, kind) VALUES ('[ap:BADK01]', 'other')", ()),
            ("INSERT INTO programs(id, stance) VALUES ('[ap:BADS01]', 'running')", ()),
            ("INSERT INTO programs(id, lifecycle) VALUES ('[ap:BADL01]', 'closed')", ()),
            ("INSERT INTO programs(id, export_opt_out) VALUES ('[ap:BADO01]', 2)", ()),
        ):
            with pytest.raises(sqlite3.IntegrityError):
                with store.write("state") as tx:
                    tx.execute(sql, args)

        # Valid and invalid CHECKs on sessions (all 3 engines admitted; open-text role; seat/stop_kind/program_kind/bools).
        with store.write("state") as tx:
            for eng in ("claude", "opencode", "antigravity"):
                _insert_session(tx, f"s-eng-{eng}", engine=eng, role="custom_future_role")
            for idx, seat in enumerate((
                None, "role:primary", "role:inbox", "role:desk", "role:allocator", "program:[ap:T9Z3NQ]",
            )):
                _insert_session(tx, f"s-seat-{idx}", seat=seat, holds_seat=0)
            for idx, sk in enumerate((None, "done", "partial", "failed", "halted", "waiting", "handoff")):
                _insert_session(tx, f"s-sk-{idx}", stop_kind=sk)
            for idx, pk in enumerate((None, "program", "freestanding")):
                _insert_session(tx, f"s-pk-{idx}", program_kind=pk)
            _insert_session(tx, "s-flags-1", holds_seat=1, seat="role:primary", close_on_done=1)
            # CH-F1-1 context_target CHECK: NULL, 0.65, and 1.0 pass; 0.0, -0.1, 1.01 fail below.
            _insert_session(tx, "s-ct-null", context_target=None)
            _insert_session(tx, "s-ct-mid", context_target=0.65, login="max-1", pool="ds-go")
            _insert_session(tx, "s-ct-one", context_target=1.0)
            # started_by_job: nullable (omitted -> NULL), accepts listed job:‹unit› values and explicit None.
            _insert_session(tx, "s-sbj-omitted")
            _insert_session(tx, "s-sbj-none", started_by_job=None)
            for idx, job in enumerate((
                "job:oc-engine-daily",
                "job:oc-mem-claims",
                "job:oc-optimizer",
                "job:oc-standing-recover",
            )):
                _insert_session(tx, f"s-sbj-{idx}", started_by_job=job)

        assert store.read("SELECT started_by_job FROM sessions WHERE id = 's-sbj-omitted'")[0]["started_by_job"] is None
        assert store.read("SELECT started_by_job FROM sessions WHERE id = 's-sbj-none'")[0]["started_by_job"] is None
        assert [
            store.read(f"SELECT started_by_job FROM sessions WHERE id = 's-sbj-{idx}'")[0]["started_by_job"]
            for idx in range(4)
        ] == [
            "job:oc-engine-daily",
            "job:oc-mem-claims",
            "job:oc-optimizer",
            "job:oc-standing-recover",
        ]

        for bad_overrides in (
            {"engine": "gpt"},
            {"engine": None},
            {"role": None},
            {"seat": "role:watch"},
            {"seat": "program:[ap:]"},
            {"seat": "program:[ap:A]B]"},
            {"seat": "program:[ap:A B]"},
            {"seat": "program:T9Z3NQ"},
            {"holds_seat": 2},
            {"holds_seat": -1},
            {"stop_kind": "stopped"},
            {"program_kind": "other"},
            {"close_on_done": 2},
            {"close_on_done": -1},
            {"context_target": 0.0},
            {"context_target": -0.1},
            {"context_target": 1.01},
        ):
            with pytest.raises(sqlite3.IntegrityError):
                with store.write("state") as tx:
                    _insert_session(tx, "s-bad", **bad_overrides)

        # Valid and invalid CHECKs on messages (nullable sender/body; delivery NOT NULL CHECK; no 'excluded' in returned_why).
        with store.write("state") as tx:
            _insert_message(tx, "m-nulls", sender=None, body=None)
            for dlv_val in ("steer", "queue"):
                _insert_message(tx, f"m-dlv-{dlv_val}", delivery=dlv_val)
            for kind in ("steer", "ask", "answer", "ring", "notice", "carry"):
                _insert_message(tx, f"m-kind-{kind}", kind=kind)
            for idx, wake in enumerate(("now", "at:1700000000", "covered:42", "gone:cc-1")):
                _insert_message(tx, f"m-wake-{idx}", wake=wake)
            for st in ("waiting", "passing", "passed", "not known", "returned"):
                _insert_message(tx, f"m-state-{st}", state=st, passed_to=f"cc-{st}")
            for idx, ro in enumerate((
                None, "gone", "closed", "returned", "time",
                "covered:done", "covered:partial", "covered:failed",
                "covered:halted", "covered:waiting", "covered:handoff",
            )):
                _insert_message(tx, f"m-ro-{idx}", rang_on=ro)
            for idx, rw in enumerate((None, "sealed", "session_closed", "superseded", "dropped", "covered", "retired")):
                _insert_message(tx, f"m-rw-{idx}", returned_why=rw)

        assert store.read("SELECT delivery FROM messages WHERE key = 'm-dlv-steer'")[0]["delivery"] == "steer"
        assert store.read("SELECT delivery FROM messages WHERE key = 'm-dlv-queue'")[0]["delivery"] == "queue"

        for bad_overrides in (
            {"kind": "other"},
            {"wake": "batch"},
            {"wake": "at:"},
            {"wake": "at:   "},
            {"wake": "covered:"},
            {"wake": "gone:"},
            {"delivery": None},
            {"delivery": ""},
            {"delivery": "later"},
            {"delivery": "STEER"},
            {"delivery": "queue "},
            {"state": "pending"},
            {"rang_on": "covered:bogus"},
            {"rang_on": "covered:"},
            {"rang_on": "timeout"},
            {"returned_why": "excluded"},
            {"returned_why": "other"},
        ):
            with pytest.raises(sqlite3.IntegrityError):
                with store.write("state") as tx:
                    _insert_message(tx, "m-bad", **bad_overrides)

        # Omitting delivery altogether must fail (NOT NULL with zero SQL DEFAULT).
        with pytest.raises(sqlite3.IntegrityError):
            with store.write("state") as tx:
                tx.execute(
                    'INSERT INTO messages(key, kind, "to", wake, created_at, state, claims) '
                    "VALUES ('m-no-delivery', 'steer', 'cc-1', 'now', 1.0, 'waiting', 0)"
                )
    finally:
        store.close()


def test_cutover_record_holds_one_row():
    store = Store.memory()
    try:
        ensure(store)
        cutover_sql = store.table_sql("cutover")
        assert cutover_sql is not None
        assert "WITHOUT ROWID" not in cutover_sql.upper()

        # On an empty cutover table, id = 2, 0, -1 each refuse with IntegrityError.
        for bad_id in (2, 0, -1):
            with pytest.raises(sqlite3.IntegrityError):
                with store.write("state") as tx:
                    tx.execute("INSERT INTO cutover(id, boot_id, recorded_at) VALUES (?, 'b0', 1.0)", (bad_id,))
        assert store.read("SELECT * FROM cutover") == []

        # Insert id = 1 explicitly (succeeds).
        with store.write("state") as tx:
            tx.execute("INSERT INTO cutover(id, boot_id, recorded_at) VALUES (1, 'boot-1', 100.0)")

        # Any second row (1, 2, 0, -1, or NULL auto-allocating rowid 2) refuses with IntegrityError.
        for bad_id in (1, 2, 0, -1, None):
            with pytest.raises(sqlite3.IntegrityError):
                with store.write("state") as tx:
                    tx.execute("INSERT INTO cutover(id, boot_id, recorded_at) VALUES (?, 'boot-2', 200.0)", (bad_id,))

        rows = store.read("SELECT id, boot_id, recorded_at FROM cutover")
        assert [(r["id"], r["boot_id"], r["recorded_at"]) for r in rows] == [(1, "boot-1", 100.0)]
    finally:
        store.close()


def test_only_state_writes_the_three_tables():
    store = Store.memory()
    try:
        ensure(store)
        store.schema("mark", MARK_SCHEMA)

        with store.write("state") as tx:
            tx.execute("INSERT INTO programs(id) VALUES ('[ap:P10001]')")
            _insert_session(tx, "cc-1")
            _insert_message(tx, "k-1")
            tx.execute("INSERT INTO cutover(id, boot_id, recorded_at) VALUES (1, 'boot-1', 1.0)")

        with pytest.raises(WriteRefused):
            with store.write("state") as tx:
                tx.execute("INSERT INTO programs(id) VALUES ('[ap:P10002]')")
                tx.execute("INSERT INTO mark_meta(key, value, updated_at) VALUES ('k', 'v', 1.0)")
        assert store.read("SELECT * FROM mark_meta") == []
        assert [r["id"] for r in store.read("SELECT id FROM programs")] == ["[ap:P10001]"]

        other_modules = [m for m in MODULES if m != "state"]
        assert other_modules == [
            "engine", "seats", "desk", "alloc", "mark", "prog", "relay", "warm",
            "optimizer", "purge", "supervision", "operations", "dev_roots", "snapshots",
            "login", "app", "refusals", "neon_gate", "proxy",
        ]
        refused_writes = (
            "INSERT INTO programs(id) VALUES ('[ap:P99999]')",
            "UPDATE programs SET title = 'x'",
            "DELETE FROM programs",
            "INSERT INTO sessions(id, engine, role, holds_seat, covered_seq, close_on_done) "
            "VALUES ('cc-bad', 'claude', 'worker', 0, 0, 0)",
            "UPDATE sessions SET label = 'x'",
            "DELETE FROM sessions",
            'INSERT INTO messages(key, kind, "to", wake, delivery, created_at, state, claims) '
            "VALUES ('k-bad', 'steer', 'cc-1', 'now', 'steer', 1.0, 'waiting', 0)",
            "UPDATE messages SET state = 'returned'",
            "DELETE FROM messages",
            "UPDATE cutover SET boot_id = 'bad'",
            "DELETE FROM cutover",
        )
        for mod in other_modules:
            for sql in refused_writes:
                with pytest.raises(WriteRefused):
                    with store.write(mod) as tx:
                        tx.execute(sql)
            # SELECT stays open inside every other module's write transaction.
            with store.write(mod) as tx:
                assert tx.execute("SELECT COUNT(*) FROM programs").fetchone()[0] == 1
                assert tx.execute("SELECT COUNT(*) FROM sessions").fetchone()[0] == 1
                assert tx.execute("SELECT COUNT(*) FROM messages").fetchone()[0] == 1
                assert tx.execute("SELECT COUNT(*) FROM cutover").fetchone()[0] == 1

        assert store.read("SELECT COUNT(*) FROM programs")[0][0] == 1
        assert store.read("SELECT COUNT(*) FROM sessions")[0][0] == 1
        assert store.read("SELECT COUNT(*) FROM messages")[0][0] == 1
        assert store.read("SELECT COUNT(*) FROM cutover")[0][0] == 1
    finally:
        store.close()


def test_old_build_refused_by_floors(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    # Fresh Store.open runs only ENGINE_SCHEMA and never creates state tables.
    path_a = (tmp_path / "case_a" / "engine.sqlite3").resolve()
    with Store.open(path_a, create=True) as fresh:
        for table in ("programs", "sessions", "messages", "cutover"):
            assert table not in fresh.tables()
        assert [r["name"] for r in fresh.read("SELECT name FROM engine_schema")] == ["engine"]
        ensure(fresh)
        fresh.schema("desk", DESK_SCHEMA)

    # Case (a): admitted schema whose floor exceeds this build -> StaleBuildError.
    live_a = Store.open(path_a)
    try:
        raw = sqlite3.connect(path_a)
        raw.execute(
            "UPDATE engine_schema SET version=21, min_writer_version=21, min_reader_version=21 WHERE name='state'"
        )
        raw.commit()
        raw.close()

        with pytest.raises(StaleBuildError) as open_exc:
            Store.open(path_a)
        assert open_exc.value.schema_name == "state"
        assert open_exc.value.disk_floor == 21 and open_exc.value.code_version == 20

        with pytest.raises(StaleBuildError) as reader_exc:
            Store.reader(path_a, raise_on_stale=True)
        assert reader_exc.value.schema_name == "state" and reader_exc.value.floor_kind == "reader"

        with Store.reader(path_a, raise_on_stale=False) as reader_a:
            assert isinstance(reader_a.reader_stale_error, StaleBuildError)
            with pytest.raises(StaleBuildError):
                reader_a.check_reader_floors()

        with pytest.raises(StaleBuildError) as write_state_exc:
            with live_a.write("state") as tx:
                tx.execute("INSERT INTO programs(id) VALUES ('[ap:STALE1]')")
        assert write_state_exc.value.schema_name == "state"
        assert not live_a.db.in_transaction
        assert live_a.read("SELECT * FROM programs") == []

        with pytest.raises(StaleBuildError) as write_pair_exc:
            with live_a.write(("desk", "state")) as tx:
                tx.execute("INSERT INTO desk_counters(key, value, updated_at_ms) VALUES ('c1', 1, 1000)")
                _insert_message(tx, "k-stale")
        assert write_pair_exc.value.schema_name == "state"
        assert not live_a.db.in_transaction
        assert live_a.read("SELECT * FROM desk_counters") == []
        assert live_a.read("SELECT * FROM messages") == []
    finally:
        live_a.close()

    # Case (b): B1 distinct error kind — unlisted schema name in SCHEMA_CODE_VERSIONS -> StoreError (not StaleBuildError).
    folder_b = (tmp_path / "case_b").resolve()
    folder_b.mkdir()
    path_b = folder_b / "engine.sqlite3"
    live_b = Store.open(path_b, create=True)
    try:
        with Store.open(path_b) as other:
            ensure(other)
            other.schema("desk", DESK_SCHEMA)

        monkeypatch.delitem(engine_store.SCHEMA_CODE_VERSIONS, "state")

        with pytest.raises(StoreError) as open_b_exc:
            Store.open(path_b)
        assert not isinstance(open_b_exc.value, StaleBuildError)
        assert "state" in str(open_b_exc.value)

        with pytest.raises(StoreError) as ws_exc:
            with live_b.write("state") as tx:
                tx.execute("INSERT INTO programs(id) VALUES ('[ap:UNLIST1]')")
        assert not isinstance(ws_exc.value, StaleBuildError)
        assert "state" in str(ws_exc.value)
        assert not live_b.db.in_transaction
        assert live_b.read("SELECT * FROM programs") == []

        with pytest.raises(StoreError) as wd_exc:
            with live_b.write("desk") as tx:
                tx.execute("INSERT INTO desk_counters(key, value, updated_at_ms) VALUES ('c1', 1, 1000)")
        assert not isinstance(wd_exc.value, StaleBuildError)
        assert "state" in str(wd_exc.value)
        assert not live_b.db.in_transaction
        assert live_b.read("SELECT * FROM desk_counters") == []
    finally:
        live_b.close()

    assert _open_under(folder_b) == []
    with pytest.raises(StoreError) as reader_b_exc:
        Store.reader(path_b, raise_on_stale=False)
    assert not isinstance(reader_b_exc.value, StaleBuildError)
    assert "state" in str(reader_b_exc.value)
    assert _open_under(folder_b) == []


def test_partial_indexes_on_open_rows():
    store = Store.memory()
    try:
        ensure(store)

        # 1. sessions(seat) UNIQUE WHERE holds_seat = 1
        with store.write("state") as tx:
            _insert_session(tx, "s-seat-a", seat="role:primary", holds_seat=0)
            _insert_session(tx, "s-seat-b", seat="role:primary", holds_seat=0)
            _insert_session(tx, "s-seat-c", seat="role:primary", holds_seat=1)
            _insert_session(tx, "s-seat-null-1", seat=None, holds_seat=1)
            _insert_session(tx, "s-seat-null-2", seat=None, holds_seat=1)
        with pytest.raises(sqlite3.IntegrityError):
            with store.write("state") as tx:
                _insert_session(tx, "s-seat-dup", seat="role:primary", holds_seat=1)

        # 2. sessions(label) UNIQUE WHERE close_requested_at IS NULL
        with store.write("state") as tx:
            _insert_session(tx, "s-lbl-c1", label="base-a", live_state="stopped")
            _insert_session(tx, "s-lbl-c2", label="base-a", live_state="stopped")
            _insert_session(tx, "s-lbl-o1", label="base-a", close_requested_at=None)
            _insert_session(tx, "s-lbl-n1", label=None, close_requested_at=None)
            _insert_session(tx, "s-lbl-n2", label=None, close_requested_at=None)
        with pytest.raises(sqlite3.IntegrityError):
            with store.write("state") as tx:
                _insert_session(tx, "s-lbl-o2", label="base-a", close_requested_at=None)

        # 3. messages(passed_to) UNIQUE WHERE state = 'passing'
        with store.write("state") as tx:
            _insert_message(tx, "m-p-1", state="waiting", passed_to="cc-1")
            _insert_message(tx, "m-p-2", state="passed", passed_to="cc-1")
            _insert_message(tx, "m-p-3", state="returned", passed_to="cc-1")
            _insert_message(tx, "m-p-4", state="passing", passed_to="cc-1")
        with pytest.raises(sqlite3.IntegrityError):
            with store.write("state") as tx:
                _insert_message(tx, "m-p-5", state="passing", passed_to="cc-1")

        # 4. messages(key) UNIQUE
        with pytest.raises(sqlite3.IntegrityError):
            with store.write("state") as tx:
                _insert_message(tx, "m-p-1")

        # 5. Un-hinted EXPLAIN QUERY PLAN via store.read(...) for the three planner-selected indexes.
        eqp_engine_role = " ".join(
            r["detail"]
            for r in store.read(
                "EXPLAIN QUERY PLAN SELECT id FROM sessions "
                "WHERE engine = 'claude' AND role = 'worker' AND live_state = 'running'"
            )
        )
        assert "idx_sessions_open_engine_role" in eqp_engine_role

        eqp_parent_role = " ".join(
            r["detail"]
            for r in store.read(
                "EXPLAIN QUERY PLAN SELECT id FROM sessions "
                "WHERE parent = 'cc-1' AND role = 'helper' AND live_state = 'running'"
            )
        )
        assert "idx_sessions_open_parent_role" in eqp_parent_role

        eqp_to_state_id = " ".join(
            r["detail"]
            for r in store.read(
                'EXPLAIN QUERY PLAN SELECT id FROM messages WHERE "to" = \'cc-1\' AND state = \'waiting\' ORDER BY id'
            )
        )
        assert "idx_messages_to_state_id" in eqp_to_state_id

        # 6. idx_messages_drop_body exact metadata & SQL definition (no INDEXED BY, no ANALYZE).
        drop_rows = [r for r in store.read("PRAGMA index_list(messages)") if r["name"] == "idx_messages_drop_body"]
        assert len(drop_rows) == 1
        assert drop_rows[0]["unique"] == 0 and drop_rows[0]["partial"] == 1
        assert [r["name"] for r in store.read("PRAGMA index_info(idx_messages_drop_body)")] == ["id"]
        master = store.read(
            "SELECT type, tbl_name, sql FROM sqlite_master WHERE type = 'index' AND name = 'idx_messages_drop_body'"
        )
        assert len(master) == 1
        assert master[0]["tbl_name"] == "messages"
        assert "ON messages(id) WHERE body IS NOT NULL AND state IN ('passed', 'returned')" in master[0]["sql"]

        # 7. B3 new partial index idx_sessions_seat_seat_number: metadata, exact SQL, non-unique + predicate sanity, EQP.
        seat_num_rows = [
            r for r in store.read("PRAGMA index_list(sessions)") if r["name"] == "idx_sessions_seat_seat_number"
        ]
        assert len(seat_num_rows) == 1
        assert seat_num_rows[0]["unique"] == 0 and seat_num_rows[0]["partial"] == 1 and seat_num_rows[0]["origin"] == "c"
        assert [r["name"] for r in store.read("PRAGMA index_info(idx_sessions_seat_seat_number)")] == [
            "seat", "seat_number",
        ]
        seat_num_master = store.read(
            "SELECT type, tbl_name, sql FROM sqlite_master "
            "WHERE type = 'index' AND name = 'idx_sessions_seat_seat_number'"
        )
        assert len(seat_num_master) == 1
        assert seat_num_master[0]["tbl_name"] == "sessions"
        assert (
            seat_num_master[0]["sql"]
            == "CREATE INDEX idx_sessions_seat_seat_number ON sessions(seat, seat_number) WHERE seat IS NOT NULL"
        )
        with store.write("state") as tx:
            # Non-unique duplicate (seat, seat_number) allowed; seat=None excluded by partial predicate.
            _insert_session(tx, "s-sn-1", seat="program:[ap:T9Z3NQ]", seat_number=1, holds_seat=0)
            _insert_session(tx, "s-sn-2", seat="program:[ap:T9Z3NQ]", seat_number=1, holds_seat=0)
            _insert_session(tx, "s-sn-3", seat="program:[ap:T9Z3NQ]", seat_number=3, holds_seat=0)
            _insert_session(tx, "s-sn-null", seat=None, seat_number=999, holds_seat=0)
        assert (
            store.read("SELECT MAX(seat_number) AS m FROM sessions WHERE seat = ?", ("program:[ap:T9Z3NQ]",))[0]["m"]
            == 3
        )
        assert (
            store.read(
                "SELECT seat_number FROM sessions WHERE seat = ? ORDER BY seat_number DESC LIMIT 1",
                ("program:[ap:T9Z3NQ]",),
            )[0]["seat_number"]
            == 3
        )
        eqp_seat_max = " ".join(
            r["detail"]
            for r in store.read(
                "EXPLAIN QUERY PLAN SELECT MAX(seat_number) FROM sessions WHERE seat = ?",
                ("program:[ap:T9Z3NQ]",),
            )
        )
        assert "idx_sessions_seat_seat_number" in eqp_seat_max
        eqp_seat_order = " ".join(
            r["detail"]
            for r in store.read(
                "EXPLAIN QUERY PLAN SELECT seat_number FROM sessions WHERE seat = ? ORDER BY seat_number DESC LIMIT 1",
                ("program:[ap:T9Z3NQ]",),
            )
        )
        assert "idx_sessions_seat_seat_number" in eqp_seat_order

        # 8. B3 new partial index idx_messages_owes_work: metadata, exact SQL, non-unique + predicate sanity, EQP.
        owes_rows = [r for r in store.read("PRAGMA index_list(messages)") if r["name"] == "idx_messages_owes_work"]
        assert len(owes_rows) == 1
        assert owes_rows[0]["unique"] == 0 and owes_rows[0]["partial"] == 1 and owes_rows[0]["origin"] == "c"
        assert [r["name"] for r in store.read("PRAGMA index_info(idx_messages_owes_work)")] == [
            "passed_to", "passed_seq",
        ]
        owes_master = store.read(
            "SELECT type, tbl_name, sql FROM sqlite_master "
            "WHERE type = 'index' AND name = 'idx_messages_owes_work'"
        )
        assert len(owes_master) == 1
        assert owes_master[0]["tbl_name"] == "messages"
        assert (
            owes_master[0]["sql"]
            == "CREATE INDEX idx_messages_owes_work ON messages(passed_to, passed_seq) "
            "WHERE state = 'passed' AND (sender IS NULL OR sender != 'job:oc-base-warm')"
        )
        with store.write("state") as tx:
            # Warm prompt excluded from owes_work; carried (sender IS NULL) and ordinary rows included; non-unique.
            _insert_message(
                tx, "m-owes-warm", sender="job:oc-base-warm", delivery="queue",
                state="passed", passed_to="cc-warm-only", passed_seq=10,
            )
            _insert_message(
                tx, "m-owes-null-1", sender=None, state="passed", passed_to="cc-owed", passed_seq=5,
            )
            _insert_message(
                tx, "m-owes-user-dup", sender="cc-mgr", state="passed", passed_to="cc-owed", passed_seq=5,
            )
            _insert_message(
                tx, "m-owes-warm-owed", sender="job:oc-base-warm", delivery="queue",
                state="passed", passed_to="cc-owed", passed_seq=99,
            )
        owes_sql = (
            "SELECT 1 FROM messages WHERE passed_to = ? AND state = 'passed' "
            "AND (sender IS NULL OR sender != 'job:oc-base-warm') AND passed_seq > ? LIMIT 1"
        )
        assert store.read(owes_sql, ("cc-warm-only", 0)) == []
        assert len(store.read(owes_sql, ("cc-owed", 4))) == 1
        assert store.read(owes_sql, ("cc-owed", 5)) == []
        eqp_owes = " ".join(
            r["detail"]
            for r in store.read(f"EXPLAIN QUERY PLAN {owes_sql}", ("cc-owed", 4))
        )
        assert "idx_messages_owes_work" in eqp_owes
    finally:
        store.close()


def test_field_rows_name_each_column_once():
    raw_text = DEFAULT_OWNERSHIP_CONFIG.read_text(encoding="utf-8")
    assert "MOVING" not in raw_text
    with DEFAULT_OWNERSHIP_CONFIG.open("rb") as fh:
        data = tomllib.load(fh)

    # P1's 9 B4 jobs + F4's optimizer + Unit 4 4b+4c's engine-alert & infra-watch + Unit 7 7i-a's 4 F2 jobs
    # + Unit 4 4c-f5's phone-links + Unit 3 3l's login-watch + Unit 3 3k's session-recover
    # + Unit 2 F4's mem-ingest & mem-claims notice act + Unit 2 owed-2's usage-db-sample & usage-db-backup
    # + Unit 3 H3's oc-payload-proxy + Unit 7 chunk 2's oc-archive-daily archive_target + G1's archive_program act
    # + Unit 8 O1's oc-standing-recover & oc-check-in
    # + Unit 4 M3's oc-seat-cutoff, oc-access-heal, oc-workflowy-tab & oc-windows-watch
    # + C0's app:oc-manager-app + Unit 3 H4's job:oc-opencode-restart
    # + Unit 8 O7's 6 wsl-backup-{15m,1h,6h,daily,library,weekly} jobs (backup_deadline act)
    # + K1's 4 Unit 9 system jobs (oc-census, oc-export, oc-vitals, oc-wfsize)
    # + lifecycle's replacement job and [ap:BIVE2U] rev 8's on-demand catch-up job.
    # (43 actors; oc-tripwire retains interrupt_all and the App adds away_control).
    expected_actors = {
        "oc-boom.service": ("job:oc-boom", ["own_failure", "notice", "scheduled_start", "close"]),
        "oc-allocator-loop.service": ("job:oc-allocator-loop", ["own_failure"]),
        "oc-memory-cap-watch.service": ("job:oc-memory-cap-watch", ["own_failure", "notice"]),
        "oc-tripwire.service": ("job:oc-tripwire", ["own_failure", "notice", "interrupt_all"]),
        "usage-db-build.service": ("job:usage-db-build", ["own_failure", "notice"]),
        "oc-upgrade-watch.service": ("job:oc-upgrade-watch", ["own_failure", "notice"]),
        "oc-base-warm.service": ("job:oc-base-warm", ["own_failure", "warm_prompt"]),
        "oc-engine-daily.service": ("job:oc-engine-daily", ["own_failure", "scheduled_start", "close", "desk_escalate"]),
        "oc-mem-claims.service": ("job:oc-mem-claims", ["own_failure", "notice", "scheduled_start", "close", "desk_escalate"]),
        "oc-optimizer.service": ("job:oc-optimizer", ["own_failure", "notice", "scheduled_start", "close", "desk_escalate"]),
        "oc-engine-alert.service": ("job:oc-engine-alert", ["own_failure", "notice"]),
        "oc-infra-watch.service": ("job:oc-infra-watch", ["own_failure", "notice"]),
        "oc-history-sweep.service": ("job:oc-history-sweep", ["own_failure", "notice", "purge_sweep"]),
        "oc-history-capture.service": ("job:oc-history-capture", ["own_failure", "history_capture"]),
        "oc-engine-retention.service": ("job:oc-engine-retention", ["own_failure", "drop_body"]),
        "oc-archive-daily.service": ("job:oc-archive-daily", ["own_failure", "notice", "dev_artifacts_clean", "archive_target", "archive_program"]),
        "oc-phone-links.service": ("job:oc-phone-links", ["own_failure"]),
        "oc-login-watch.service": ("job:oc-login-watch", ["own_failure", "notice", "login_resume", "use_account"]),
        "oc-session-recover.service": ("job:oc-session-recover", ["own_failure", "notice", "session_recover", "desk_escalate"]),
        "oc-mem-ingest.service": ("job:oc-mem-ingest", ["own_failure"]),
        "usage-db-sample.service": ("job:usage-db-sample", ["own_failure"]),
        "usage-db-backup.service": ("job:usage-db-backup", ["own_failure"]),
        "oc-payload-proxy.service": ("job:oc-payload-proxy", []),
        "oc-standing-recover.service": ("job:oc-standing-recover", ["own_failure", "notice", "standing_recover", "close"]),
        "oc-check-in.service": ("job:oc-check-in", ["own_failure", "notice"]),
        "oc-allocator-check-in.service": ("job:oc-allocator-check-in", ["own_failure", "notice"]),
        "oc-access-heal.service": ("job:oc-access-heal", ["own_failure", "notice", "access_heal"]),
        "oc-workflowy-tab.service": ("job:oc-workflowy-tab", ["own_failure", "notice", "workflowy_tab"]),
        "oc-windows-watch.service": ("job:oc-windows-watch", ["own_failure", "notice"]),
        "oc-manager-app.service": (
            "app:oc-manager-app",
            [
                "own_failure", "mail", "close", "seal", "reopen", "pause", "pairing",
                "new_manager", "interrupt", "account_default", "account_switch",
                "login_renewal", "chatgpt_switch", "effort", "resume", "note_writer", "open_neon_gate", "desk_escalate", "away_control",
            ],
        ),
        "oc-opencode-restart.service": ("job:oc-opencode-restart", ["own_failure", "notice", "opencode_restart"]),
        "wsl-backup-15m.service": ("job:wsl-backup-15m", ["own_failure", "notice", "backup_deadline"]),
        "wsl-backup-1h.service": ("job:wsl-backup-1h", ["own_failure", "notice", "backup_deadline"]),
        "wsl-backup-6h.service": ("job:wsl-backup-6h", ["own_failure", "notice", "backup_deadline"]),
        "wsl-backup-daily.service": ("job:wsl-backup-daily", ["own_failure", "notice", "backup_deadline"]),
        "wsl-backup-library.service": ("job:wsl-backup-library", ["own_failure", "notice", "backup_deadline"]),
        "wsl-backup-weekly.service": ("job:wsl-backup-weekly", ["own_failure", "notice", "backup_deadline"]),
        "oc-census.service": ("job:oc-census", ["own_failure", "notice"]),
        "oc-export.service": ("job:oc-export", ["own_failure", "notice"]),
        "oc-vitals.service": ("job:oc-vitals", ["own_failure"]),
        "oc-wfsize.service": ("job:oc-wfsize", ["own_failure", "notice"]),
        "oc-lifecycle.service": ("job:oc-lifecycle", ["own_failure", "notice", "lifecycle_reconcile", "lifecycle_stop", "seat_cutoff_replace", "desk_escalate"]),
        "oc-catch-up.service": ("job:oc-catch-up", ["own_failure", "scheduled_start", "mail", "away_control"]),
    }
    raw_actors = data.get("non_session_actors")
    assert isinstance(raw_actors, list) and len(raw_actors) == 43
    loaded_actors = load_non_session_actors(DEFAULT_OWNERSHIP_CONFIG)
    assert len(loaded_actors) == 43
    assert {u: (row["id"], row["acts"]) for u, row in loaded_actors.items()} == expected_actors
    assert {u for u, row in loaded_actors.items() if "close" in row["acts"]} == {
        "oc-boom.service",
        "oc-engine-daily.service", "oc-mem-claims.service", "oc-optimizer.service",
        "oc-standing-recover.service", "oc-manager-app.service",
    }

    fields = data.get("fields")
    assert isinstance(fields, list), "config/field_ownership.toml must define [[fields]] rows"
    fields = [row for row in fields if row["block"].startswith("engine.state.")]
    assert len(fields) == 138

    required_keys = ("block", "field", "plane", "table", "column", "owner_script", "moment")
    seen: list[tuple[str, str]] = []
    by_table: dict[str, int] = {}
    by_pair: dict[tuple[str, str], dict[str, str]] = {}
    for row in fields:
        assert set(required_keys).issubset(row.keys()), f"missing required keys in {row!r}"
        for key in required_keys:
            val = row[key]
            assert isinstance(val, str) and val.strip(), f"{key!r} must be a non-empty string in {row!r}"
        assert row["plane"] == "managed"
        assert row["field"] == row["column"]
        assert row["block"] == f"engine.state.{row['table']}"
        pair = (row["table"], row["column"])
        seen.append(pair)
        by_table[row["table"]] = by_table.get(row["table"], 0) + 1
        by_pair[pair] = row

    assert by_table == {
        "programs": 23, "sessions": 60, "messages": 36, "cutover": 2, "session_stop_receipts": 17,
    }
    assert len(seen) == len(set(seen)), "duplicate (table, column) entries in [[fields]]"
    seen_set = set(seen)
    assert ("cutover", "id") not in seen_set
    assert ("sessions", "started_by_job") in seen_set
    assert ("messages", "delivery") in seen_set
    for f4_col in ("door", "original_text", "reply_segments_json", "author_kind"):
        assert ("messages", f4_col) in seen_set

    run_scope_row = by_pair[("sessions", "run_scope")]
    assert "MOVING" not in run_scope_row["moment"] and "MOVING" not in run_scope_row["owner_script"]
    assert "prior-drain proof" in run_scope_row["moment"]  # Locked §4.3 preserves the real drain invariant.

    close_by_row = by_pair[("sessions", "close_requested_by")]
    assert close_by_row["owner_script"] == "retired"  # Locked §2.1, lifecycle clearing.
    assert "No later reader or writer" in close_by_row["moment"]
    assert by_pair[("sessions", "live_state")]["owner_script"].endswith("mark_stopped")

    store = Store.memory()
    try:
        ensure(store)
        created_columns: set[tuple[str, str]] = set()
        for table in ("programs", "sessions", "messages", "cutover", "session_stop_receipts"):
            for col in store.read(f"PRAGMA table_info({table})"):
                created_columns.add((table, col["name"]))
        assert ("cutover", "id") in created_columns
        assert seen_set == created_columns - {("cutover", "id")}
    finally:
        store.close()
