"""Carrier rev 3 [ap:AZQ9CC]: private stores, Store-owned rebuild, and Floor-13 readback receipts."""
from __future__ import annotations

from dataclasses import FrozenInstanceError
import json
import os
from pathlib import Path
import sqlite3
import tomllib

import pytest

import oc_engine
from engine import store as store_module
from engine.msg.vocab import SENDABLE_KINDS
from engine.operations.schema import ensure as operations_ensure
from engine.room import Room
from engine.state import messages, schema as state_schema
from engine.store import StaleBuildError, StateWakeSignalError, Store, StoreError, WriteRefused
from engine.supervision.schema import ensure as supervision_ensure


SMALL_CREATE = "CREATE TABLE messages(id INTEGER PRIMARY KEY, value TEXT NOT NULL CHECK(value IN ('old', 'new')))"
SMALL_INDEX = "CREATE INDEX idx_messages_value ON messages(value) WHERE value = 'old'"
SMALL_STEPS = ((SMALL_CREATE, SMALL_INDEX),)
SCHEMA_READBACK = (
    "SELECT version, min_writer_version, min_reader_version FROM engine_schema WHERE name='state'"
)


def _step(create_sql=SMALL_CREATE, index_sql=(SMALL_INDEX,), table="messages"):
    return store_module.RebuildTable(table, create_sql, index_sql)


def _apply_small(store, step=None):
    return store.schema(
        "state", (*SMALL_STEPS, _step() if step is None else step),
        min_writer_version=2, min_reader_version=2,
    )


def _inventory(store, *, except_messages=False):
    return [
        tuple(row) for row in store.read(
            "SELECT type, name, tbl_name, sql FROM sqlite_master "
            + ("WHERE NOT (type='table' AND name='messages') " if except_messages else "")
            + "ORDER BY type, name"
        )
    ]


def _row(store):
    return tuple(store.read(SCHEMA_READBACK)[0])


def _seed_v12(store):
    store.schema("state", state_schema.STATE_SCHEMA[:12], min_writer_version=12, min_reader_version=12)
    supervision_ensure(store)
    operations_ensure(store)
    with store.write("state") as tx:
        tx.execute(
            "INSERT INTO sessions(id, engine, role, holds_seat, covered_seq, close_on_done) "
            "VALUES ('ses-carrier', 'opencode', 'worker', 0, 0, 0)"
        )
        for mid, kind in enumerate(("steer", "ask", "answer", "ring", "notice", "carry"), start=11):
            tx.execute(
                'INSERT INTO messages(id, key, kind, "to", wake, delivery, created_at, state, claims, body, '
                "door, original_text, reply_segments_json, author_kind, ref) "
                "VALUES (?, ?, ?, 'ses-carrier', 'now', 'steer', 1.25, 'waiting', 0, ?, "
                "'loopback', 'Original text', '[]', 'agent', '[ap:CARR01]')",
                (mid, f"carrier:{mid}", kind, b"\x00\xff" if mid == 11 else f"Body {mid}"),
            )
    with store.write("supervision") as tx:
        tx.execute(
            "INSERT INTO session_supervision(session, deadline_n, deadline_id, base_gone_id) "
            "VALUES ('ses-carrier', 1, 11, 12)"
        )
        tx.execute(
            "INSERT INTO unit_notices(manager, unit, message_id, meaning, reason, source, observed_at) "
            "VALUES ('system', 'test.service', 13, 'fault', 'Test fault', 'watch', 2)"
        )
    with store.write("operations") as tx:
        tx.execute("INSERT INTO backup_deadlines(key, n, message_id) VALUES ('backup:test', 1, 14)")


def test_rebuild_step_is_frozen_and_replaces_the_retired_implementation():
    step = _step()
    with pytest.raises(FrozenInstanceError):
        step.table = "sessions"
    assert not hasattr(Store, "rebuild_table_drop_fk")
    assert not hasattr(store_module, "FK_CLEANUP_TABLES")


def test_v13_preserves_all_messages_columns_indexes_rows_ids_and_four_child_keys():
    with Store.memory() as store:
        _seed_v12(store)
        before_columns = [tuple(row) for row in store.read("PRAGMA table_xinfo(messages)")]
        before_rows = [tuple(row) for row in store.read("SELECT * FROM messages ORDER BY id")]
        # [ap:40QKKD] rev 5 §2.1: lifecycle steps 14-16 run in the same Store.schema transaction after
        # carrier step 13, adding three sessions columns and replacing sessions partial indexes while
        # preserving all messages columns, messages indexes, rows, ids, and four inbound child FKs.
        before_non_session_inventory = [
            row for row in _inventory(store, except_messages=True) if row[2] != "sessions"
        ]
        before_programs_cols = [tuple(row) for row in store.read("PRAGMA table_xinfo(programs)")]
        before_programs_sql = next(r[3] for r in before_non_session_inventory if r[0] == "table" and r[1] == "programs")
        children = {
            table: [tuple(row) for row in store.read(f"SELECT * FROM {table}")]
            for table in ("session_supervision", "unit_notices", "backup_deadlines")
        }
        assert state_schema.ensure(store) == 20
        assert store_module.SCHEMA_CODE_VERSIONS["state"] == (20, "kept")
        assert _row(store) == (20, 20, 19)
        assert [tuple(row) for row in store.read("PRAGMA table_xinfo(messages)")] == before_columns
        assert [tuple(row) for row in store.read("SELECT * FROM messages ORDER BY id")] == before_rows
        after_programs_cols = [tuple(row) for row in store.read("PRAGMA table_xinfo(programs)")]
        assert len(after_programs_cols) == 23
        assert after_programs_cols[:-1] == before_programs_cols
        assert after_programs_cols[-1] == (22, "folder_name", "TEXT", 0, None, 0, 0)
        after_non_session_inventory = [
            row for row in _inventory(store, except_messages=True) if row[2] != "sessions"
        ]
        after_programs_sql = next(r[3] for r in after_non_session_inventory if r[0] == "table" and r[1] == "programs")
        assert after_programs_sql.startswith(before_programs_sql[:-1] + ", folder_name TEXT CHECK (")
        assert [
            row for row in after_non_session_inventory if not (row[0] == "table" and row[1] == "programs")
        ] == sorted(
            [row for row in before_non_session_inventory if not (row[0] == "table" and row[1] == "programs")]
            + [
                ("table", "session_stop_receipts", "session_stop_receipts", state_schema.STATE_SCHEMA[17][0]),
                ("index", "sqlite_autoindex_session_stop_receipts_1", "session_stop_receipts", None),
                ("index", "idx_session_stop_receipts_history", "session_stop_receipts", state_schema.STATE_SCHEMA[17][1]),
                ("index", "idx_session_stop_receipts_pending", "session_stop_receipts", state_schema.STATE_SCHEMA[17][2]),
                (
                    "index",
                    "idx_programs_folder_name",
                    "programs",
                    "CREATE UNIQUE INDEX idx_programs_folder_name ON programs(folder_name) WHERE folder_name IS NOT NULL",
                ),
            ]
        )
        assert len(before_columns) == 36
        assert len(store.read("PRAGMA index_list(messages)")) == 12
        assert sum(
            row["table"] == "messages"
            for table in children for row in store.read(f"PRAGMA foreign_key_list({table})")
        ) == 4
        for table, rows in children.items():
            assert [tuple(row) for row in store.read(f"SELECT * FROM {table}")] == rows
        assert store._run("PRAGMA foreign_key_check").fetchall() == []
        assert store._run("PRAGMA integrity_check(messages)").fetchone()[0] == "ok"
        assert store.read("PRAGMA foreign_keys")[0][0] == 1
        trace = []
        store.db.set_trace_callback(trace.append)
        assert state_schema.ensure(store) == 20
        store.db.set_trace_callback(None)
        assert trace == []


def test_fresh_store_accepts_internal_away_but_mail_sendable_kinds_do_not_change():
    assert "away" in messages.VALID_MESSAGE_KINDS
    with Store.memory() as store:
        # Preserve lifecycle, close, receipt, step 19 backfill, and step 20 folder_name.
        assert state_schema.ensure(store) == 20
        with store.write("state") as tx:
            row, inserted = messages.insert_message(
                tx, key="carrier-kind-test", kind="away", sender="engine", to="role:primary",
                body=None, delivery="steer", wake="at:2000", now=1000,
                _mint=messages._AWAY_MINT,
            )
        assert inserted and row["kind"] == "away"
        assert Room.over(store).messages(to="role:primary", state="waiting", kind="away")["items"] == []
        assert Room.over(store).message_by_key("carrier-kind-test")["data"]["kind"] == "away"
    assert SENDABLE_KINDS == frozenset({"steer", "ask", "answer", "ring", "notice"})
    config = tomllib.loads(
        (Path(__file__).resolve().parents[1] / "config/field_ownership.toml").read_text(encoding="utf-8")
    )
    entry = next(row for row in config["fields"] if row.get("table") == "messages" and row["column"] == "kind")
    assert "away" in entry["moment"] and "internal" in entry["moment"] and "ManagerAway" in entry["moment"]


# State writer 20 / reader 19 floors retain the carrier's prior-version refusal proof.
@pytest.mark.parametrize("old_version", [9, 10, 11, 12, 13, 14, 15])
def test_v13_fences_every_pre13_reader_and_writer(tmp_path, monkeypatch, old_version):
    path = tmp_path / "private.sqlite3"
    with Store.open(path, create=True) as store:
        assert state_schema.ensure(store) == 20
    monkeypatch.setitem(store_module.SCHEMA_CODE_VERSIONS, "state", (old_version, "kept"))
    with pytest.raises(StaleBuildError):
        Store.reader(path, raise_on_stale=True)
    with pytest.raises(StaleBuildError):
        Store.open(path)


@pytest.mark.parametrize("failure", ["check", "columns", "index", "foreign_ddl", "extra_index"])
def test_rebuild_refuses_and_rolls_back_without_changing_schema_rows_or_floors(failure):
    step = _step(
        create_sql=SMALL_CREATE.replace("('old', 'new')", "('new')") if failure == "check"
        else SMALL_CREATE.replace("value TEXT", "value BLOB") if failure == "columns"
        else "CREATE TABLE backup_deadlines(id INTEGER PRIMARY KEY)" if failure == "foreign_ddl"
        else SMALL_CREATE,
        index_sql=(SMALL_INDEX.replace("value = 'old'", "value = 'new'"),) if failure == "index"
        else (SMALL_INDEX, "CREATE INDEX idx_messages_extra ON messages(id)") if failure == "extra_index"
        else (SMALL_INDEX,),
    )
    with Store.memory() as store:
        store.schema("state", SMALL_STEPS, min_writer_version=1, min_reader_version=1)
        with store.write("state") as tx:
            tx.execute("INSERT INTO messages VALUES (7, 'old')")
        before_inventory = _inventory(store)
        before_version = _row(store)
        with pytest.raises((StoreError, sqlite3.IntegrityError)):
            _apply_small(store, step)
        assert _inventory(store) == before_inventory
        assert [tuple(row) for row in store.read("SELECT * FROM messages")] == [(7, "old")]
        assert _row(store) == before_version == (1, 1, 1)
        assert store.read("PRAGMA foreign_keys")[0][0] == 1
        assert not store.db.in_transaction


@pytest.mark.parametrize("definition", [
    "id INTEGER PRIMARY KEY, value TEXT CHECK(value IN ('old', 'new'))",
    "id INTEGER PRIMARY KEY, value TEXT NOT NULL DEFAULT 'old' CHECK(value IN ('old', 'new'))",
    "id INTEGER, value TEXT NOT NULL CHECK(value IN ('old', 'new'))",
    "value TEXT NOT NULL CHECK(value IN ('old', 'new')), id INTEGER PRIMARY KEY",
])
def test_rebuild_checks_full_column_definitions_before_copying(definition):
    step = _step(create_sql=f"CREATE TABLE messages({definition})")
    with Store.memory() as store:
        store.schema("state", SMALL_STEPS)
        before = _inventory(store)
        with pytest.raises(StoreError, match="column"):
            _apply_small(store, step)
        assert _inventory(store) == before
        assert store.read("PRAGMA foreign_keys")[0][0] == 1


def test_rebuild_target_must_belong_to_schema_owner_before_begin_or_pragma():
    step = _step(table="backup_deadlines")
    with Store.memory() as store:
        store.schema("state", SMALL_STEPS)
        trace = []
        store.db.set_trace_callback(trace.append)
        with pytest.raises(WriteRefused, match="backup_deadlines"):
            _apply_small(store, step)
        store.db.set_trace_callback(None)
        assert trace == []


@pytest.mark.parametrize("context", ["write", "read_snapshot"])
def test_rebuild_refuses_inside_existing_transaction_or_snapshot(context):
    step = _step()
    with Store.memory() as store:
        store.schema("state", SMALL_STEPS)
        block = store.write("state") if context == "write" else store.read_snapshot()
        with block:
            with pytest.raises(StoreError, match="transaction|snapshot"):
                _apply_small(store, step)
            assert store.read("PRAGMA foreign_keys")[0][0] == 1
        assert _row(store)[0] == 1


def test_rebuild_checks_whole_store_foreign_keys_before_copying():
    step = _step()
    with Store.memory() as store:
        _seed_v12(store)
        store._run("PRAGMA foreign_keys=OFF")
        with store.write("operations") as tx:
            tx.execute("UPDATE backup_deadlines SET message_id=999999")
        store._run("PRAGMA foreign_keys=ON")
        before = _inventory(store)
        with pytest.raises(StoreError, match="foreign_key_check.*backup_deadlines"):
            store.schema("state", (*state_schema.STATE_SCHEMA[:12], step))
        assert _inventory(store) == before
        assert _row(store) == (12, 12, 12)
        assert store.read("PRAGMA foreign_keys")[0][0] == 1


def test_foreign_keys_restore_after_post_commit_wake_error(tmp_path, monkeypatch):
    step = _step()
    with Store.open(tmp_path / "private.sqlite3", create=True) as store:
        store.schema("state", SMALL_STEPS)
        def failed_utime(*args, **kwargs):
            raise OSError("Injected wake failure")
        monkeypatch.setattr(os, "utime", failed_utime)
        with pytest.raises(StateWakeSignalError):
            _apply_small(store, step)
        assert _row(store) == (2, 2, 2)
        assert store.read("PRAGMA foreign_keys")[0][0] == 1
        assert not store.db.in_transaction


def test_failed_foreign_key_restore_closes_connection(tmp_path, monkeypatch):
    step = _step()
    store = Store.open(tmp_path / "private.sqlite3", create=True)
    store.schema("state", SMALL_STEPS)
    original = store._run
    def skip_restore(sql, args=()):
        if sql == "PRAGMA foreign_keys=ON":
            return original("SELECT 1")
        return original(sql, args)
    monkeypatch.setattr(store, "_run", skip_restore)
    with pytest.raises(StoreError, match="foreign_keys"):
        _apply_small(store, step)
    with pytest.raises(sqlite3.ProgrammingError, match="closed"):
        store.db.execute("SELECT 1")
    with Store.open(store.path) as reopened:
        assert _row(reopened) == (2, 2, 2)
        assert reopened.read("PRAGMA foreign_keys")[0][0] == 1


@pytest.mark.parametrize("holder", ["reader", "writer"])
def test_exclusive_open_refuses_existing_shared_holder_and_then_succeeds(tmp_path, holder):
    path = tmp_path / "private.sqlite3"
    with Store.open(path, create=True):
        pass
    with (Store.reader(path) if holder == "reader" else Store.open(path)):
        with pytest.raises(StoreError, match="store_in_use"):
            Store.open(path, exclusive=True)
    with Store.open(path, exclusive=True) as store:
        assert store.read("PRAGMA foreign_keys")[0][0] == 1
        for opener in (Store.open, Store.reader):
            with pytest.raises(StoreError, match="store_maintenance"):
                opener(path)
        with pytest.raises(StoreError, match="store_in_use"):
            Store.open(path, exclusive=True)
    with Store.open(path), Store.reader(path):
        pass


@pytest.mark.parametrize("mode", ["normal", "rollback", "rollback_v13", "wake", "unreadable"])
def test_schema_apply_receipt_uses_durable_readback_not_ensure_return(tmp_path, monkeypatch, capsys, mode):
    path = tmp_path / "engine.sqlite3"
    monkeypatch.setenv("OC_ENGINE_DIR", str(tmp_path))
    target_version, target_status = store_module.SCHEMA_CODE_VERSIONS["state"]
    assert target_status == "kept" and target_version == len(state_schema.STATE_SCHEMA)
    target_outcome = f"v{target_version}"
    with Store.open(path, create=True) as store:
        _seed_v12(store)
        if mode == "rollback_v13":
            store.schema("state", state_schema.STATE_SCHEMA[:13], min_writer_version=13, min_reader_version=13)
    real_ensure = state_schema.ensure
    real_open = Store.open
    opened = []
    def observed_open(path=None, **kwargs):
        opened.append((path, kwargs))
        return real_open(path, **kwargs)
    monkeypatch.setattr(Store, "open", observed_open)
    def apply(store):
        if mode in ("rollback", "rollback_v13"):
            raise StoreError("Injected pre-commit failure")
        real_ensure(store)
        if mode == "wake":
            raise StateWakeSignalError("Injected post-commit wake failure")
    monkeypatch.setattr(state_schema, "ensure", apply)
    if mode == "unreadable":
        real_read = Store.read
        def read(store, sql, args=()):
            if "SELECT version, min_writer_version, min_reader_version" in sql:
                raise sqlite3.OperationalError("Injected readback failure")
            return real_read(store, sql, args)
        monkeypatch.setattr(Store, "read", read)
    expected = (
        "unchanged" if mode in ("rollback", "rollback_v13")
        else "not_known" if mode == "unreadable"
        else target_outcome
    )
    assert oc_engine.main(["schema-apply", "state", "--json"]) == (0 if expected == target_outcome else 1)
    receipt = json.loads(capsys.readouterr().out)
    assert receipt["outcome"] == expected
    expected_row = (
        None if mode == "unreadable"
        else [12, 12, 12] if mode == "rollback"
        else [13, 13, 13] if mode == "rollback_v13"
        else [target_version, state_schema.MIN_WRITER_VERSION, state_schema.MIN_READER_VERSION]
    )
    assert receipt["row"] == expected_row
    assert receipt["foreign_keys"] == (None if mode == "unreadable" else 1)
    assert len(opened) == 1 and opened[0][0] == path and opened[0][1] == {"exclusive": True}
    if mode in ("rollback", "rollback_v13", "wake"):
        assert "Injected" in receipt["error"]
    if mode == "unreadable":
        assert "Injected readback failure" in receipt["error"]
    if mode == "normal":
        monkeypatch.setattr(state_schema, "ensure", real_ensure)
        assert oc_engine.main(["schema-apply", "state", "--json"]) == 0
        assert json.loads(capsys.readouterr().out)["outcome"] == target_outcome


def test_schema_apply_store_in_use_receipt_is_no_effect_and_text_is_one_receipt(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("OC_ENGINE_DIR", str(tmp_path))
    with Store.open(tmp_path / "engine.sqlite3", create=True) as store:
        _seed_v12(store)
        assert oc_engine.main(["schema-apply", "state"]) == 1
        output = capsys.readouterr().out
        assert len(output.splitlines()) == 1 and "store_in_use" in output
        assert _row(store) == (12, 12, 12)
