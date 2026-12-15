"""Unit 5 checkpoint 5d tests: prog.records breaking Step 3 and pure-syntax oc_records_check.

Pending later Unit 5 checkpoints (not stubbed here):
- ``::test_cards_step2_drops_kind_running_and_digest`` (checkpoint 5c)
- ``::test_no_mail_or_has_table_in_prog_store`` (checkpoint 5h)
"""
from __future__ import annotations

import json
import re
import sqlite3
import sys

import pytest

from engine.prog import schema
from engine.store import SCHEMA_CODE_VERSIONS, StaleBuildError, Store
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
