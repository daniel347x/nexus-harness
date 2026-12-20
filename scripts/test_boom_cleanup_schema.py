"""U01 v4 preservation proof, always on private stores and private retained content."""
from __future__ import annotations

import hashlib
import os
from pathlib import Path
import re
import sqlite3

import pytest

from engine.prog.boom import BOOM_SCHEMA, Boom, FAILED_STAGES, read_question_record
from engine.room import Room
from engine.store import SCHEMA_CODE_VERSIONS, StaleBuildError, Store, WriteRefused


CUT = {
    "programs": {"gathering_sha256", "gathering_at"},
    "accounts": {"last_full_at", "delta_count", "purpose_fingerprint", "cut_path", "cut_sha256"},
    "runs": {
        "full_owed", "gatherer_session", "gatherer_socket", "gatherer_state",
        "gatherer_completed_at", "manifest_path", "manifest_sha256", "manifest_bytes",
    },
}
TABLES = ("programs", "aliases", "runs", "accounts", "operations", "waiters")
PROGRAM = "11111111-2222-4333-8444-555555555555"


def _columns(store, name):
    return [row["name"] for row in store.read(f"PRAGMA table_info(prog_boom_{name})")]


def _snapshot(store):
    result = {}
    for name in TABLES:
        columns = [c for c in _columns(store, name) if c not in CUT.get(name, set())]
        result[name] = sorted(
            (tuple(row[c] for c in columns) for row in store.read(f"SELECT * FROM prog_boom_{name}")),
            key=repr,
        )
    return result


def _retained_definitions(store, *, before=False):
    result = {}
    for name in TABLES:
        sql = store.read("SELECT sql FROM sqlite_master WHERE name=?", (f"prog_boom_{name}",))[0][0]
        if before:
            for column in CUT.get(name, ()):
                sql = re.sub(rf"(?m)^\s*{column}\s[^\n]*\n", "", sql)
            if name == "runs":
                sql = sql.replace("kind TEXT NOT NULL CHECK(kind IN ('probe', 'focus', 'delta', 'full'))", "kind TEXT NOT NULL")
                sql = sql.replace("route TEXT NULL CHECK(route IS NULL OR route IN ('direct', 'gathered'))", "route TEXT NULL")
                sql = sql.replace("'probing', ", "").replace("'gathered', ", "")
            for column in ("failed_stage", "last_attempt_failed_stage"):
                sql = sql.replace(
                    f"{column} TEXT NULL CHECK({column} IS NULL OR {column} IN "
                    "('launch', 'probe', 'gatherer', 'render', 'writer', 'publication', 'owner'))",
                    f"{column} TEXT NULL",
                )
        result[name] = re.sub(r"\s+", "", sql).replace("IFNOTEXISTS", "")
    return result


def _v3(store):
    assert store.schema("prog.boom", BOOM_SCHEMA[:3], min_writer_version=3, min_reader_version=3) == 3
    with store.write("prog") as tx:
        tx.execute(
            "INSERT INTO prog_boom_programs(program_uuid, program, gathering_sha256, gathering_at, "
            "last_used_at, updated_at) VALUES (?, '[ap:SCHEMA]', 'discarded fingerprint', 4, 5, 6)",
            (PROGRAM,),
        )
        tx.execute(
            "INSERT INTO prog_boom_aliases(alias_norm, program_uuid, alias_raw, registered_at) "
            "VALUES ('[ap:schema]', ?, '[ap:SCHEMA]', 7)", (PROGRAM,),
        )
        for index, stage in enumerate(("probe", "gatherer"), 1):
            rid = f"historical-{index}"
            tx.execute(
                "INSERT INTO prog_boom_runs(run_id, program_uuid, program, account_key, is_standing, "
                "record_id, request_sha256, mode, kind, route, state, no_generation, publish_retries, "
                "config_model, config_effort, config_policy, refresh, owner_pid, owner_start, owner_boot_id, "
                "attempt_key, writer_kind, writer_model, writer_effort, writer_seconds, actual_tokens, "
                "writer_state, writer_completed_at, generation_path, generation_sha256, publication_state, "
                "published_at, failed_stage, error_code, error_detail, coverage_status, is_partial, "
                "coverage_detail_json, detail_json, detail_dropped_at, quota_refused, retry_eligible_at, "
                "caller_session, caller_runtime, started_at, updated_at, finished_at, version) "
                "VALUES (?, ?, '[ap:SCHEMA]', ?, 0, ?, 'request checksum', 'tools', 'delta', 'gathered', "
                "'failed', 0, 1, 'test/model', 'high', 'historical policy', 1, 123, 'start', 'boot', "
                "'attempt', 'tool_answerer', 'actual/model', 'medium', 9.5, 47, 'completed', 11, "
                "'private draft', 'draft checksum', 'pending', 12, ?, 'historical failure', 'detail', "
                "'partial', 1, '{\"gaps\":[\"retained\"]}', '{\"history\":\"retained\"}', 13, 1, 15, "
                "'ses_schema', 'opencode', ?, 17, 18, 4)",
                (rid, PROGRAM, f"key-{index}", f"record-{index}", stage, float(index)),
            )
            tx.execute(
                "INSERT INTO prog_boom_accounts(program_uuid, program, account_key, is_standing, hint, "
                "record_id, published_run_id, published_started_at, published_at, last_full_at, delta_count, "
                "published_model, published_effort, published_policy, published_seconds, purpose_fingerprint, "
                "coverage_status, is_partial, coverage_detail_json, cut_path, cut_sha256, body_path, "
                "body_sha256, last_attempt_run_id, last_attempt_started_at, last_attempt_state, "
                "last_attempt_at, last_attempt_failed_stage, last_attempt_error_code, last_attempt_error, "
                "retry_eligible_at, last_used_at, detail_json, version) "
                "VALUES (?, '[ap:SCHEMA]', ?, 0, 'Same question', ?, ?, 1, 2, 3, 2, 'actual/model', "
                "'medium', 'policy', 9.5, 'discarded fingerprint', 'partial', 1, '{\"gap\":\"retained\"}', "
                "'obsolete cut', 'obsolete checksum', 'private body', 'body checksum', ?, 5, 'failed', "
                "6, ?, 'historical code', 'historical detail', 8, 9, '{\"nodes\":[\"[ap:NODE]\"]}', 10)",
                (PROGRAM, f"key-{index}", f"record-{index}", rid, rid, stage),
            )
            tx.execute(
                "INSERT INTO prog_boom_operations(operation_id, run_id, program, request_sha256, created_at) "
                "VALUES (?, ?, '[ap:SCHEMA]', 'request checksum', 20)", (f"operation-{index}", rid),
            )
            tx.execute(
                "INSERT INTO prog_boom_waiters(run_id, pid, start_token, boot_id, registered_at) "
                "VALUES (?, 123, 'start', 'boot', 21)", (rid,),
            )


def _assert_v4(store):
    assert tuple(store.read(
        "SELECT version, min_writer_version, min_reader_version FROM engine_schema WHERE name='prog.boom'",
    )[0]) == (4, 4, 4)
    assert store._run("PRAGMA foreign_key_check").fetchall() == []
    assert store.read("PRAGMA foreign_keys")[0][0] == 1
    assert not store.read("SELECT name FROM sqlite_master WHERE name LIKE 'prog_boom_%v4%'")
    for name, removed in CUT.items():
        assert removed.isdisjoint(_columns(store, name))
    run_sql = store.read("SELECT sql FROM sqlite_master WHERE name='prog_boom_runs'")[0][0]
    account_sql = store.read("SELECT sql FROM sqlite_master WHERE name='prog_boom_accounts'")[0][0]
    assert "'probing'" not in run_sql and "'gathered'" not in run_sql
    assert "'probe'" not in run_sql and "'gatherer'" not in run_sql
    assert "'probe'" not in account_sql and "'gatherer'" not in account_sql
    assert FAILED_STAGES == {"launch", "render", "writer", "publication", "owner"}
    expected_indexes = {
        "prog_boom_accounts_standing", "prog_boom_accounts_program_standing",
        "prog_boom_accounts_record_id", "prog_boom_accounts_published_run",
        "prog_boom_runs_program_started", "prog_boom_runs_account_state",
        "prog_boom_runs_one_active", "prog_boom_runs_account_started",
        "prog_boom_runs_account_published", "prog_boom_runs_detail_retention",
        "prog_boom_aliases_program", "prog_boom_operations_run",
    }
    actual = {row[0] for row in store.read("SELECT name FROM sqlite_master WHERE type='index'")}
    assert expected_indexes <= actual


def test_fresh_store_and_historical_failure_labels():
    store = Store.memory()
    try:
        assert Boom.ensure(store) == 4
        _assert_v4(store)
    finally:
        store.close()
    store = Store.memory()
    try:
        _v3(store)
        before = _snapshot(store)
        definitions = _retained_definitions(store, before=True)
        assert Boom.ensure(store) == 4
        _assert_v4(store)
        assert _snapshot(store) == before
        assert _retained_definitions(store) == definitions
        assert [r[0] for r in store.read(
            "SELECT last_attempt_failed_stage FROM prog_boom_accounts ORDER BY account_key",
        )] == ["probe", "gatherer"]
        # Historical descriptive labels remain data, not operational failure values.
        with store.write("prog") as tx:
            tx.execute("UPDATE prog_boom_runs SET kind='probe', route='gathered', failed_stage='gatherer'")
            with pytest.raises(sqlite3.IntegrityError):
                tx.execute("UPDATE prog_boom_runs SET state='probing'")
            with pytest.raises(sqlite3.IntegrityError):
                tx.execute("UPDATE prog_boom_runs SET state='launching', owner_pid=NULL")
    finally:
        store.close()


def test_v4_dependency_order_and_rollback():
    store = Store.memory()
    try:
        _v3(store)
        before = _snapshot(store)
        schema_before = [tuple(r) for r in store.read(
            "SELECT name, sql FROM sqlite_master WHERE name LIKE 'prog_boom_%' ORDER BY name",
        )]
        assert len(BOOM_SCHEMA) == 4
        # Fail after the actual rebuild and row restoration, before its schema commit.
        broken = [*BOOM_SCHEMA[:3], (*BOOM_SCHEMA[3], "INSERT INTO prog_boom_missing VALUES (1)")]
        with pytest.raises(sqlite3.OperationalError):
            store.schema("prog.boom", broken, min_writer_version=4, min_reader_version=4)
        assert not store.db.in_transaction
        assert _snapshot(store) == before
        assert [tuple(r) for r in store.read(
            "SELECT name, sql FROM sqlite_master WHERE name LIKE 'prog_boom_%' ORDER BY name",
        )] == schema_before
        assert store.read("SELECT version FROM engine_schema WHERE name='prog.boom'")[0][0] == 3
        assert Boom.ensure(store) == 4
        assert _snapshot(store) == before
        _assert_v4(store)
    finally:
        store.close()


def test_reader_floor_and_read_only(tmp_path, monkeypatch):
    path = tmp_path / "private-engine.sqlite3"
    store = Store.open(path, create=True)
    assert Boom.ensure(store) == 4
    store.close()
    before = path.read_bytes()
    reader = Store.reader(path)
    try:
        room = Room(reader)
        assert room.resolve_boom_program("[ap:ABSENT]")["error"]["code"] == "not_found"
        with pytest.raises(WriteRefused):
            with reader.write("prog"):
                pass
    finally:
        reader.close()
    assert path.read_bytes() == before
    monkeypatch.setitem(SCHEMA_CODE_VERSIONS, "prog.boom", (3, "kept"))
    with pytest.raises(StaleBuildError):
        Store.reader(path, raise_on_stale=True)
    reader = Store.reader(path)
    try:
        assert reader.reader_stale_error is not None
        reply = Room(reader).resolve_boom_program("[ap:ABSENT]")
        assert reply["error"]["code"] == "unknown_coverage"
        assert "reader" in reply["error"]["message"]
    finally:
        reader.close()
    with pytest.raises(StaleBuildError):
        Store.open(path)


def test_existing_store_cleanup_preserves_retained_records():
    """G4 supplies its already relocated private real v3 copy; never read a live data path."""
    supplied = os.environ.get("FT4PUG_PRIVATE_V3_COPY")
    if not supplied:
        pytest.skip("G4 must supply the settled candidate's private real v3 copy")
    path = Path(supplied).resolve()
    evidence_root = Path(__file__).resolve().parents[2] / "test-evidence"
    assert path.is_relative_to(evidence_root.resolve()), "The copy must be inside this program's evidence root"
    reader = Store.reader(path)
    try:
        assert reader.read("SELECT version FROM engine_schema WHERE name='prog.boom'")[0][0] == 3
        before = _snapshot(reader)
        definitions = _retained_definitions(reader, before=True)
        dependent_sql = [tuple(r) for r in reader.read(
            "SELECT name, sql FROM sqlite_master WHERE name IN "
            "('prog_boom_aliases','prog_boom_operations','prog_boom_waiters') ORDER BY name",
        )]
        bodies = [Path(r["body_path"]) for r in reader.read(
            "SELECT body_path FROM prog_boom_accounts WHERE body_path IS NOT NULL",
        )]
    finally:
        reader.close()
    # The integrator copies retained content beneath the same private evidence root
    # and records path relocation before this comparison baseline.
    contents = bodies + list(path.parent.rglob("questions/*.json"))
    assert contents, "Real-copy proof must include retained answer content"
    assert all(p.resolve().is_relative_to(evidence_root.resolve()) for p in contents)
    bytes_before = {p: p.read_bytes() for p in contents}
    records_before = {p: read_question_record(p) for p in contents if p.parent.name == "questions"}
    store = Store.open(path)
    try:
        assert Boom.ensure(store) == 4
        _assert_v4(store)
        assert _snapshot(store) == before
        assert _retained_definitions(store) == definitions
        assert [tuple(r) for r in store.read(
            "SELECT name, sql FROM sqlite_master WHERE name IN "
            "('prog_boom_aliases','prog_boom_operations','prog_boom_waiters') ORDER BY name",
        )] == dependent_sql
    finally:
        store.close()
    assert {p: p.read_bytes() for p in contents} == bytes_before
    assert {p: read_question_record(p) for p in records_before} == records_before
    for p, data in bytes_before.items():
        assert hashlib.sha256(p.read_bytes()).digest() == hashlib.sha256(data).digest()
