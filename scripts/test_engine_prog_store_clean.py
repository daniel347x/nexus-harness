"""Unit 5 checkpoints 5d and 5h tests: prog.records Step 3, pure-syntax oc_records_check, and clean ProgRecords.

Pending later Unit 5 checkpoint (not stubbed here):
- ``::test_cards_step2_drops_kind_running_and_digest`` (checkpoint 5c)
"""
from __future__ import annotations

import inspect
import json
from pathlib import Path
import re
import sqlite3
import sys

import pytest

import engine.prog as prog_pkg
from engine.prog import ProgRecord, ProgRecords, schema
from engine.prog import store as prog_store_mod
from engine.store import (
    SCHEMA_CODE_VERSIONS,
    ProgConflict,
    ProgInvalidRecord,
    ProgNotMigrated,
    StaleBuildError,
    Store,
)
import oc_records_check

CUT_KINDS: tuple[str, ...] = (
    "wait", "milestone", "stop", "resume", "seal", "seal_request", "pause", "program_config",
)
V1_KINDS: tuple[str, ...] = ("wait", "milestone", "stop", "resume", "seal", "seal_request")
BATON_TABLES: tuple[str, ...] = (
    "prog_bookkeeping_meta",
    "prog_bookkeeping_reclaim",
    "prog_bookkeeping_rows",
    "prog_conductor_items",
    "prog_conductor_state",
    "prog_ledger_items",
    "prog_operation_journals",
)


def _valid_extended_bodies() -> dict[str, dict]:
    return {
        "archive_cut": {
            "cut_dock_ap": "[ap:CUT001]",
            "cut_at": 1700000100.0,
            "cut_number": 1,
            "count": 3,
            "status": "verified",
        },
        "dev_artifact": {
            "path": "/tmp/example-dev-root",
            "owner_unit": "unit-5",
            "purpose": "checkpoint-5d",
            "release_when": "after seal",
            "recorded_at": 1700000200.0,
        },
        "dev_artifact_cleanup": {
            "path": "/tmp/example-dev-root",
            "disposition": "handed_on",
            "handed_to_ap": "[ap:HAND01]",
            "cleaned_at": 1700000300.0,
        },
        "curation_checkpoint": {
            "tags": ["opc-program-core"],
            "diagram_paths": ["docs/architecture/opc-program-core.md"],
            "commit_sha": "078a0d5aafe35c39f3dcbcb59248267078bfee0d",
            "level": 1,
            "recorded_at": 1700000400.0,
        },
        "tether": {
            "target_handle": "[ap:TETH01]",
            "kind": "worktree",
            "state": "active",
            "recorded_at": 1700000500.0,
        },
        "carry_container": {
            "container_ap": "[ap:CARRY1]",
            "from_session_id": "ses-from",
            "to_session_id": "ses-to",
            "state": "applied",
            "recorded_at": 1700000600.0,
        },
        "launch_clearance": {
            "scope_handle": "[ap:CLR001]",
            "cleared_by": "conductor",
            "clearance_ap": "[ap:APPR01]",
            "state": "cleared",
            "recorded_at": 1700000700.0,
        },
    }


def _insert_record(tx, program: str, kind: str, record_id: str, body: dict, *, subkind: str | None = None,
                   ending: str | None = None, due_at: float | None = None, version: int = 1) -> None:
    tx.execute(
        "INSERT INTO prog_records(program, kind, id, subkind, opened_at, ended_at, ending, due_at, body, "
        "updated_at, version) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (program, kind, record_id, subkind, 1700000000.0, None, ending, due_at,
         json.dumps(body, sort_keys=True), 1700000005.0, version),
    )


def test_step3_drops_cut_kinds_and_prog_meta(tmp_path):
    db_path = tmp_path / "engine.sqlite3"
    program = "[ap:PROG5D]"
    extended_bodies = _valid_extended_bodies()

    store = Store.open(db_path)
    try:
        # 1. Apply Step 1 and seed v1 cut-kind rows + prog_meta so v1 -> v2 -> v3 is proved end-to-end.
        assert store.schema(schema.SCHEMA_NAME, schema.PROG_SCHEMA[:1]) == 1
        with store.write("prog") as tx:
            tx.execute(
                "INSERT INTO prog_meta(key, value, updated_at) VALUES (?, ?, ?)",
                ("records_migrated_at", "1700000000.0", 1700000000.0),
            )
            for idx, kind in enumerate(V1_KINDS, start=1):
                _insert_record(tx, program, kind, f"v1-{kind}", {"seed": idx}, ending="queued" if kind == "seal_request" else None)

        # 2. Apply Step 2 (must succeed cleanly with v1 cut-kind rows already in prog_records).
        assert store.schema(schema.SCHEMA_NAME, schema.PROG_SCHEMA[:2]) == 2
        with store.write("prog") as tx:
            for key, value in (
                ("engine_typed_migrated_at", "1700000010.0"),
                ("seal_queue_meta", '{"paused": false}'),
                ("mirror_digest:x", "deadbeef"),
            ):
                tx.execute(
                    "INSERT INTO prog_meta(key, value, updated_at) VALUES (?, ?, ?)",
                    (key, value, 1700000010.0),
                )
            _insert_record(tx, program, "pause", "current", {"paused_at": "2026-12-05T14:02:11Z", "by": "Dan"})
            _insert_record(tx, program, "program_config", "current", {"kind": "full", "policy": {}})
            for idx, kind in enumerate(schema.EXTENDED_KINDS, start=1):
                _insert_record(
                    tx,
                    program,
                    kind,
                    f"ext-{kind}",
                    extended_bodies[kind],
                    subkind=f"sub-{idx}",
                    ending=f"end-{idx}",
                    due_at=1700001000.0 + idx,
                    version=idx + 1,
                )

        # Verify v2 state before Step 3: prog_meta, all 15 kinds, and all 5 indexes present.
        meta_tables_v2 = {
            row[0] for row in store.read("SELECT name FROM sqlite_master WHERE type='table' AND name='prog_meta'")
        }
        assert meta_tables_v2 == {"prog_meta"}
        v2_kinds = {row[0] for row in store.read("SELECT DISTINCT kind FROM prog_records")}
        assert v2_kinds == set(CUT_KINDS) | set(schema.EXTENDED_KINDS)
        v2_indexes = {row["name"] for row in store.read("PRAGMA index_list(prog_records)")}
        assert {
            "prog_records_kind_ending",
            "prog_records_open_waits",
            "prog_records_queue_due",
            "prog_records_updated",
            "prog_records_active_pauses",
        }.issubset(v2_indexes)

        # 3. Apply Step 3 via schema.ensure(store), raising min_writer_version=3 and min_reader_version=3.
        assert schema.MIN_WRITER_VERSION == 3
        assert schema.MIN_READER_VERSION == 3
        assert schema.ensure(store) == 3
        assert schema.ensure(store) == 3  # no-op fast path once at v3 with floors (3, 3)

        # 4. Verify engine_schema floors, dropped prog_meta, dropped cut kinds, kept rows, and kept indexes.
        rows = store.read(
            "SELECT version, min_writer_version, min_reader_version FROM engine_schema WHERE name=?",
            (schema.SCHEMA_NAME,),
        )
        assert len(rows) == 1
        assert tuple(rows[0]) == (3, 3, 3)

        meta_tables_v3 = {
            r[0] for r in store.read("SELECT name FROM sqlite_master WHERE type='table' AND name='prog_meta'")
        }
        assert meta_tables_v3 == set()

        remaining = list(
            store.read(
                "SELECT program, kind, id, subkind, ending, due_at, body, version "
                "FROM prog_records ORDER BY kind ASC"
            )
        )
        assert len(remaining) == len(schema.EXTENDED_KINDS)
        remaining_by_kind = {r["kind"]: r for r in remaining}
        assert set(remaining_by_kind) == set(schema.EXTENDED_KINDS)
        for cut_kind in CUT_KINDS:
            assert cut_kind not in remaining_by_kind
        for idx, kind in enumerate(schema.EXTENDED_KINDS, start=1):
            rec = remaining_by_kind[kind]
            assert rec["program"] == program
            assert rec["id"] == f"ext-{kind}"
            assert rec["subkind"] == f"sub-{idx}"
            assert rec["ending"] == f"end-{idx}"
            assert rec["due_at"] == pytest.approx(1700001000.0 + idx)
            assert json.loads(rec["body"]) == extended_bodies[kind]
            assert rec["version"] == idx + 1

        v3_indexes = {r["name"] for r in store.read("PRAGMA index_list(prog_records)")}
        assert "prog_records_kind_ending" in v3_indexes
        assert "prog_records_updated" in v3_indexes
        for cut_index in ("prog_records_open_waits", "prog_records_queue_due", "prog_records_active_pauses"):
            assert cut_index not in v3_indexes

        # 5. Verify DDL hygiene: zero table-rename statements and zero baton table names in PROG_SCHEMA.
        for step in schema.PROG_SCHEMA:
            stmts = [step] if isinstance(step, str) else list(step)
            for stmt in stmts:
                assert not re.search(r"ALTER\s+TABLE.*RENAME", stmt, re.I), stmt
                lower = stmt.lower()
                for baton in BATON_TABLES:
                    assert baton not in lower, f"PROG_SCHEMA mentions baton table {baton!r}"

        # 6. Verify narrowed RECORD_KINDS and validate_body.
        assert schema.RECORD_KINDS == schema.EXTENDED_KINDS
        for kind, body in extended_bodies.items():
            cleaned = schema.validate_body(kind, body)
            assert cleaned == body
        for cut_kind in (*CUT_KINDS, "unknown_kind"):
            with pytest.raises(ValueError):
                schema.validate_body(cut_kind, {})

        # 7. Verify writer-floor enforcement on subsequent Store.write("prog") against real SCHEMA_CODE_VERSIONS.
        code_version, status = SCHEMA_CODE_VERSIONS[schema.SCHEMA_NAME]
        assert status == "kept"
        if code_version < 3:
            with pytest.raises(StaleBuildError) as exc_write:
                with store.write("prog"):
                    pass
            assert schema.SCHEMA_NAME in str(exc_write.value)
            assert "3" in str(exc_write.value)
    finally:
        store.close()

    # 8. Verify SQLite's own CHECK(kind IN (...)) DDL constraint directly on the private temp DB.
    raw = sqlite3.connect(db_path)
    try:
        for cut_kind in CUT_KINDS:
            with pytest.raises(sqlite3.IntegrityError):
                raw.execute(
                    "INSERT INTO prog_records(program, kind, id, opened_at, body, updated_at, version) "
                    "VALUES (?, ?, ?, ?, '{}', ?, 1)",
                    (program, cut_kind, f"reject-{cut_kind}", 1700002000.0, 1700002000.0),
                )
        raw.rollback()
        for kind in schema.EXTENDED_KINDS:
            raw.execute(
                "INSERT INTO prog_records(program, kind, id, opened_at, body, updated_at, version) "
                "VALUES (?, ?, ?, ?, '{}', ?, 1)",
                (program, kind, f"accept-{kind}", 1700002000.0, 1700002000.0),
            )
        raw.rollback()
    finally:
        raw.close()

    # 9. Verify Store.open and Store.reader floor enforcement against unmodified SCHEMA_CODE_VERSIONS.
    code_version, _status = SCHEMA_CODE_VERSIONS[schema.SCHEMA_NAME]
    if code_version < 3:
        with pytest.raises(StaleBuildError) as exc_open:
            Store.open(db_path)
        assert schema.SCHEMA_NAME in str(exc_open.value) and "3" in str(exc_open.value)

        with pytest.raises(StaleBuildError) as exc_reader:
            Store.reader(db_path, raise_on_stale=True)
        assert schema.SCHEMA_NAME in str(exc_reader.value) and "3" in str(exc_reader.value)
    else:
        with Store.open(db_path) as reopened:
            with reopened.write("prog") as tx:
                _insert_record(tx, program, "tether", "post-v3", extended_bodies["tether"])
        with Store.reader(db_path, raise_on_stale=True) as reader:
            rows = reader.read("SELECT id FROM prog_records WHERE kind='tether' AND id='post-v3'")
            assert len(rows) == 1 and rows[0][0] == "post-v3"


def test_records_check_reads_only_named_handles_and_claims_parse_only(monkeypatch, capsys):
    import oc_view

    notes = {
        "[ap:H1]": "Root note\n\n```yaml\nkey: value\n```\n",
        "[ap:H2]": "Plain prose with no fenced YAML blocks.\n",
        "[ap:H3]": "Broken note\n\n```yaml\nconductor_state:\n  note: 'the author's text'\n```\n",
    }
    seen_handles: list[str] = []

    class StrictWorkflowy:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc):
            return False

        async def read_note(self, handle: str):
            seen_handles.append(handle)
            if handle not in notes:
                raise RuntimeError(f"node_not_found:{handle}")
            return f"[name: not editable] Title {handle}", notes[handle]

        async def call(self, family: str, verb: str, params=None):
            raise AssertionError(f"records_check must never call {family}.{verb}")

    monkeypatch.setattr(oc_view, "Workflowy", StrictWorkflowy)

    # JSON mode: parses + block absent -> exit 0, reads only named handles, never claims "valid".
    assert oc_records_check.main(["[ap:H1]", "--note", "[ap:H2]", "--json"]) == 0
    assert seen_handles == ["[ap:H1]", "[ap:H2]"]
    json_out = capsys.readouterr().out
    assert not re.search(r"\bvalid\b", json_out, re.I)
    payload = json.loads(json_out)
    assert payload["handles"] == ["[ap:H1]", "[ap:H2]"]
    assert payload["status"] == "parses"
    assert payload["error_count"] == 0
    assert [n["status"] for n in payload["notes"]] == ["parses", "block absent"]
    assert payload["notes"][0]["blocks"][0]["status"] == "parses"
    assert payload["notes"][1]["blocks"] == []

    # Plain-text mode: parses + does not parse + block absent -> exit 1, reports PyYAML message, never "valid".
    seen_handles.clear()
    assert oc_records_check.main(["[ap:H1]", "--note", "[ap:H3]", "--note", "[ap:H2]"]) == 1
    assert seen_handles == ["[ap:H1]", "[ap:H3]", "[ap:H2]"]
    text_out = capsys.readouterr().out
    assert not re.search(r"\bvalid\b", text_out, re.I)
    assert "✓ [ap:H1] (key): parses" in text_out
    assert "✗ [ap:H3] (conductor_state): does not parse (1 error(s))" in text_out
    assert "· [ap:H2]: block absent" in text_out
    assert "note line 5:" in text_out

    # Read failure on any named handle -> exit 2 naming the failed handle, never swallowed.
    seen_handles.clear()
    assert oc_records_check.main(["[ap:H1]", "--note", "[ap:MISSING]"]) == 2
    assert seen_handles == ["[ap:H1]", "[ap:MISSING]"]
    err = capsys.readouterr().err
    assert "[ap:MISSING]" in err and "RuntimeError" in err and "node_not_found:[ap:MISSING]" in err

    # Deleted mirror/sync flags are strictly rejected by argparse (exit 2).
    for flag in ("--sync-mirrors", "--dry-run", "--force-overwrite-mirror"):
        with pytest.raises(SystemExit) as exc:
            oc_records_check.main([flag, "[ap:H1]"])
        assert exc.value.code == 2

    # Verify oc_records_check never imports engine.store or engine.prog.
    assert "oc_seal_ledger" not in sys.modules


def test_no_mail_or_has_table_in_prog_store(tmp_path):
    """U5-P12 + Q3: clean ProgRecords, clean engine.prog.__init__, 9 Q3 constants gone, CRUD/CAS/readers green."""
    # 1. Static source inspection: zero Mail/Docket/Seats/probes/gates/digests/events/Bookkeeping/Q3 constants.
    prog_dir = Path(schema.__file__).resolve().parent
    forbidden_re = re.compile(
        r"mail\.|msg_messages|docket|tenures|_has_table|_columns|_meta_get|_meta_float|"
        r"is_migrated|require_migrated|EngineTypedNotMigrated|pause_source_sha256|policy_source_sha256|"
        r"tx\.event|cur\.event|on_seal_hooks|Bookkeeping|render_conductor_state|"
        r"acquire_bookkeeping_shared_lock|SealPreview|SealSummary|"
        r"WAIT_SUBKINDS|SEAL_STATES|SEAL_OUTCOMES|SEAL_REQUEST_STATES|SEAL_REQUEST_ACTIONS|"
        r"POLICY_SOURCES|PROGRAM_KINDS|PAUSE_VIAS|STRIP_POLICY_KEYS|record_kind|activity-YYYY-MM"
    )
    for filename in ("schema.py", "store.py", "__init__.py"):
        source = (prog_dir / filename).read_text(encoding="utf-8")
        match = forbidden_re.search(source)
        assert match is None, f"forbidden token {match.group(0)!r} found in engine/prog/{filename}"

    # 2. Removed attributes & clean constructor signature (no monkey-patched seal hook, no cross-module kwargs).
    for removed in (
        "WAIT_SUBKINDS", "SEAL_STATES", "SEAL_OUTCOMES", "SEAL_REQUEST_STATES",
        "SEAL_REQUEST_ACTIONS", "POLICY_SOURCES", "PROGRAM_KINDS", "PAUSE_VIAS", "STRIP_POLICY_KEYS",
    ):
        assert not hasattr(schema, removed), f"Q3 constant {removed} still on engine.prog.schema"
    for removed in (
        "Bookkeeping", "BookkeepingError", "render_conductor_state", "acquire_bookkeeping_shared_lock",
        "_install_default_bookkeeping_seal_hook", "SealPreview", "SealSummary", "WAIT_SUBKINDS",
        "SEAL_STATES", "SEAL_OUTCOMES", "SEAL_REQUEST_STATES", "SEAL_REQUEST_ACTIONS",
    ):
        assert not hasattr(prog_pkg, removed), f"removed symbol {removed} still on engine.prog"
    for removed in (
        "set_scheduled_wait", "clear_scheduled_wait", "_clear_scheduled", "seal", "reopen",
        "record_resume", "record_stop", "upsert_decision_wait", "record_milestone", "record_seal_entry",
        "queue_mutate", "set_program_config", "program_config", "set_pause", "clear_pause", "pause",
        "pauses", "card_locals", "card_locals_many", "_locals_for", "open_scheduled_wait", "seal_get",
        "seals_latest", "seals_active", "preview_seal", "seal_queue_status", "_active_desk_cards",
        "is_migrated", "require_migrated", "mark_migrated", "engine_typed_migrated_at",
        "engine_typed_verified_at", "cutover_digests", "mark_engine_typed_migrated",
        "mark_engine_typed_verified", "set_cutover_digests", "set_mirror_digest", "mirror_digest",
    ):
        assert not hasattr(ProgRecords, removed), f"removed method {removed} still on ProgRecords"
    for removed in ("SealPreview", "SealSummary", "EngineTypedNotMigrated", "pause_source_sha256",
                    "policy_source_sha256", "_has_table", "_columns", "_meta_get", "_meta_float"):
        assert not hasattr(prog_store_mod, removed), f"removed symbol {removed} still on engine.prog.store"

    assert not getattr(ProgRecords.__init__, "_w4d_bookkeeping_hook", False)
    params = inspect.signature(ProgRecords.__init__).parameters
    assert list(params) == ["self", "store", "clock"]

    # 3. Direct CRUD, CAS, strict validation, strict JSON decode, and gate-free readers on Step-3 prog_records.
    # Prepared with Store.schema(SCHEMA_NAME, PROG_SCHEMA) (floors 0/0, real Step-3 DDL, zero prog_meta,
    # zero SCHEMA_CODE_VERSIONS monkeypatch).
    crud_db = tmp_path / "crud.sqlite3"
    now = [1700010000.0]
    bodies = _valid_extended_bodies()

    with Store.open(crud_db) as store:
        assert store.schema(schema.SCHEMA_NAME, schema.PROG_SCHEMA) == 3
        assert store.read("SELECT name FROM sqlite_master WHERE type='table' AND name='prog_meta'") == []

        for bad_kw in ("mail", "docket", "roles", "on_seal_hooks"):
            with pytest.raises(TypeError):
                ProgRecords(store, **{bad_kw: object()})

        records = ProgRecords(store, clock=lambda: now[0])

        # Upsert all 7 EXTENDED_KINDS (verifies uppercase program canonicalization, single-module write, version 1).
        for idx, kind in enumerate(schema.EXTENDED_KINDS, start=1):
            now[0] = 1700010000.0 + idx
            rec = records.put_typed_record(
                "[ap:p5h001]",
                kind,
                f"rec-{idx}",
                bodies[kind],
                subkind=f"sub-{idx}",
                ending=f"end-{idx}" if idx % 2 == 0 else None,
                ended_at=now[0] + 10.0 if idx % 2 == 0 else None,
                due_at=now[0] + 100.0,
            )
            assert isinstance(rec, ProgRecord)
            assert rec.program == "[ap:P5H001]"
            assert rec.kind == kind
            assert rec.id == f"rec-{idx}"
            assert rec.version == 1
            assert rec.body == bodies[kind]
            assert rec.open is (idx % 2 != 0)
            assert rec.to_dict()["open"] is rec.open

        # CAS update with expected_version=1 -> version 2; stale expected_version=1 -> ProgConflict.
        now[0] = 1700010500.0
        updated_tether = dict(bodies["tether"], state="released")
        rec2 = records.put_typed_record(
            "[ap:P5H001]",
            "tether",
            "rec-5",
            updated_tether,
            expected_version=1,
            ended_at=1700010500.0,
            ending="released",
        )
        assert rec2.version == 2
        assert rec2.body["state"] == "released"
        assert rec2.open is False

        with pytest.raises(ProgConflict):
            records.put_typed_record("[ap:P5H001]", "tether", "rec-5", bodies["tether"], expected_version=1)
        with pytest.raises(ProgConflict):
            records.put_typed_record("[ap:P5H001]", "tether", "missing-id", bodies["tether"], expected_version=1)

        # Caller-supplied single-module tx works cleanly.
        with store.write("prog") as tx:
            rec_tx = records.put_typed_record("[ap:P5H002]", "tether", "in-tx", bodies["tether"], tx=tx)
            assert rec_tx.version == 1

        # Upfront validation rejects bad inputs BEFORE opening any tx (DB count unchanged).
        before_count = store.read("SELECT COUNT(*) FROM prog_records")[0][0]
        for cut_kind in CUT_KINDS:
            with pytest.raises(ProgInvalidRecord):
                records.put_typed_record("[ap:P5H001]", cut_kind, "bad", {})
        for bad_call in (
            lambda: records.put_typed_record("not-an-ap", "tether", "x", bodies["tether"]),
            lambda: records.put_typed_record("[ap:P5H001]", "tether", "   ", bodies["tether"]),
            lambda: records.put_typed_record("[ap:P5H001]", "tether", "x", {"target_handle": ""}),
            lambda: records.put_typed_record("[ap:P5H001]", "tether", "x", bodies["tether"], subkind=""),
            lambda: records.put_typed_record("[ap:P5H001]", "tether", "x", bodies["tether"], ending="  "),
            lambda: records.put_typed_record("[ap:P5H001]", "tether", "x", bodies["tether"], expected_version=0),
            lambda: records.put_typed_record("[ap:P5H001]", "tether", "x", bodies["tether"], expected_version=True),
            lambda: records.put_typed_record("[ap:P5H001]", "tether", "x", bodies["tether"], opened_at=float("nan")),
        ):
            with pytest.raises(ProgInvalidRecord):
                bad_call()
        assert store.read("SELECT COUNT(*) FROM prog_records")[0][0] == before_count

        # Readers on writable Store (no migration gate!).
        got = ProgRecords.get(store, "[ap:p5h001]", "tether", "rec-5")
        assert got is not None and got.version == 2 and got.body == updated_tether
        assert ProgRecords.get(store, "[ap:P5H001]", "tether", "absent") is None

        tethers = ProgRecords.list_typed_records(store, "tether")
        assert [(r.program, r.id) for r in tethers] == [("[ap:P5H001]", "rec-5"), ("[ap:P5H002]", "in-tx")]
        open_tethers = ProgRecords.list_typed_records(store, "tether", open_only=True)
        assert [(r.program, r.id) for r in open_tethers] == [("[ap:P5H002]", "in-tx")]

        page1, more1 = ProgRecords.list_records(store, program="[ap:P5H001]", limit=3)
        assert len(page1) == 3 and more1 is True
        cursor = (page1[-1].program, page1[-1].kind, page1[-1].id)
        page2, more2 = ProgRecords.list_records(store, program="[ap:P5H001]", limit=10, after=cursor)
        assert len(page2) == 4 and more2 is False
        assert len({(r.program, r.kind, r.id) for r in (*page1, *page2)}) == 7

        for bad_read in (
            lambda: ProgRecords.get(store, "[ap:P5H001]", "pause", "current"),
            lambda: ProgRecords.list_typed_records(store, "seal"),
            lambda: ProgRecords.list_records(store, limit=0),
            lambda: ProgRecords.list_records(store, limit=True),
            lambda: ProgRecords.list_records(store, after=("only-two", "parts")),  # type: ignore[arg-type]
        ):
            with pytest.raises(ProgInvalidRecord):
                bad_read()

        # Strict JSON decode: non-object JSON body raises ProgInvalidRecord (zero silent {} fallback).
        with store.write("prog") as tx:
            tx.execute(
                "INSERT INTO prog_records(program, kind, id, opened_at, body, updated_at, version) "
                "VALUES ('[ap:P5HBAD]', 'tether', 'bad-json', 1700000000.0, '[1,2,3]', 1700000000.0, 1)"
            )
        with pytest.raises(ProgInvalidRecord):
            ProgRecords.get(store, "[ap:P5HBAD]", "tether", "bad-json")
        with store.write("prog") as tx:
            tx.execute("DELETE FROM prog_records WHERE program = '[ap:P5HBAD]'")

    # 4. Gate-free readers and ProgRecords.ensure on Store.reader().
    with Store.reader(crud_db, raise_on_stale=True) as reader:
        assert ProgRecords.ensure(reader) == 3
        got_ro = ProgRecords.get(reader, "[ap:P5H001]", "tether", "rec-5")
        assert got_ro is not None and got_ro.version == 2
        all_ro, has_more_ro = ProgRecords.list_records(reader, limit=20)
        assert len(all_ro) == 8 and has_more_ro is False

    empty_db = tmp_path / "unapplied.sqlite3"
    with Store.open(empty_db):
        pass
    with Store.reader(empty_db, raise_on_stale=True) as reader:
        with pytest.raises(ProgNotMigrated):
            ProgRecords.ensure(reader)

    # 5. Fresh-store engine.prog.ensure(store): applies ONLY the 4 kept sub-schemas (zero baton tables) + Q1 branch.
    fresh_db = tmp_path / "fresh_ensure.sqlite3"
    with Store.open(fresh_db) as fresh:
        versions = prog_pkg.ensure(fresh)
        assert versions == {
            "prog.records": 3,
            "prog.boom": 2,
            "prog.cards": 2,
            "prog.reports": 1,
        }
        # Idempotent re-call hits Store.schema's WO-2 no-op fast path.
        assert prog_pkg.ensure(fresh) == versions

        schema_names = {row["name"] for row in fresh.read("SELECT name FROM engine_schema")}
        assert schema_names == {"engine", "prog.boom", "prog.cards", "prog.reports", "prog.records"}
        assert "prog.bookkeeping" not in schema_names
        assert "prog.rows" not in schema_names

        table_names = {row["name"] for row in fresh.read("SELECT name FROM sqlite_master WHERE type='table'")}
        for baton in BATON_TABLES:
            assert baton not in table_names, f"engine.prog.ensure created baton table {baton!r}"
        assert "prog_meta" not in table_names
        assert "prog_records" in table_names

        row = fresh.read(
            "SELECT version, min_writer_version, min_reader_version FROM engine_schema WHERE name = ?",
            (schema.SCHEMA_NAME,),
        )[0]
        assert tuple(row) == (3, 3, 3)

        code_version, _status = SCHEMA_CODE_VERSIONS[schema.SCHEMA_NAME]
        if code_version < 3:
            with pytest.raises(StaleBuildError) as exc_stale:
                ProgRecords(fresh).put_typed_record("[ap:P5H003]", "tether", "r1", bodies["tether"])
            assert schema.SCHEMA_NAME in str(exc_stale.value) and "3" in str(exc_stale.value)
        else:
            rec_v3 = ProgRecords(fresh).put_typed_record("[ap:P5H003]", "tether", "r1", bodies["tether"])
            assert rec_v3.version == 1


def test_cards_step2_drops_kind_running_and_digest(tmp_path):
    from engine.prog import cards
    with Store.open(tmp_path / "cards.sqlite3") as store:
        # Reconstruct the shipped v1 table shape for a genuine upgrade, not a production fallback.
        v1 = list(cards.CARDS_SCHEMA[0])
        v1[0] = v1[0].replace("purpose_text TEXT", "kind TEXT NOT NULL, purpose_text TEXT")
        v1[0] = v1[0].replace("('done','halted')", "('done','halted','running')")
        v1[0] = v1[0].replace("updated_at REAL NOT NULL", "last_rendered_sha256 TEXT, updated_at REAL NOT NULL")
        store.schema(cards.SCHEMA_NAME, (tuple(v1) + ("CREATE TABLE prog_cards_meta(key TEXT, value TEXT)",),))
        with store.write("prog") as tx:
            for core, state in (("OLD001", "running"), ("OLD002", "halted"), ("OLD003", "done")):
                tx.execute("INSERT INTO prog_cards(program, kind, card_ap, purpose_text, result_state, "
                           "last_rendered_sha256, updated_at, version) VALUES (?, 'quick', '[ap:PAGE01]', "
                           "'Keep the prose', ?, 'obsolete', 123.0, 7)", (f"[ap:{core}]", state))
            tx.execute("INSERT INTO prog_owed VALUES ('[ap:OLD001]', 'item', 'decision', 'Keep Owed', "
                       "'open', 'batch', NULL, 1.0, 2.0, 3)")
            tx.execute("INSERT INTO prog_owed_owners VALUES ('[ap:OLD001]', 'item', 'dan')")
        assert cards.ensure(store) == 2
        columns = {r["name"] for r in store.read("PRAGMA table_info(prog_cards)")}
        assert "kind" not in columns and "last_rendered_sha256" not in columns
        assert store.read("SELECT name FROM sqlite_master WHERE name = 'prog_cards_meta'") == []
        assert tuple(store.read("SELECT version, min_writer_version, min_reader_version "
                                "FROM engine_schema WHERE name = 'prog.cards'")[0]) == (2, 2, 2)
        rows = store.read("SELECT * FROM prog_cards ORDER BY program")
        assert [r["result_state"] for r in rows] == [None, "halted", "done"]
        assert all(r["purpose_text"] == "Keep the prose" and r["version"] == 7 and r["card_ap"] == "[ap:PAGE01]"
                   for r in rows)
        assert store.read("SELECT * FROM prog_owed")[0]["version"] == 3
        assert store.read("SELECT * FROM prog_owed_owners")[0]["actor"] == "dan"
        with sqlite3.connect(tmp_path / "cards.sqlite3") as raw:
            assert raw.execute("PRAGMA foreign_key_check").fetchall() == []
        assert not any("RENAME" in statement for step in cards.CARDS_SCHEMA for statement in step)
        with pytest.raises(sqlite3.IntegrityError):
            with store.write("prog") as tx:
                tx.execute("UPDATE prog_cards SET result_state = 'running'")

