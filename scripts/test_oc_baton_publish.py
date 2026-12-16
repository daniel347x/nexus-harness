"""Unit 5 checkpoint 5e tests (U5-P9): one-time C7 step 7b baton publisher (oc_baton_publish.py).

All tests run on private ``tmp_path`` SQLite databases and fake ``Workflowy`` clients only:
zero live-store touches, zero ManagerLibrary touches, zero ``SCHEMA_CODE_VERSIONS`` mutation.
"""
from __future__ import annotations

from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import sqlite3
from typing import Any

import pytest
import yaml

from engine.state import schema as state_schema
from engine.store import Store
import oc_baton_publish
from workflowy_invocation import WorkflowyToolError

# Exact DDL of the 7 retired baton tables (prog.bookkeeping + prog.rows) for private tmp_path test fixtures.
_BOOKKEEPING_DDL: tuple[str, ...] = (
    "CREATE TABLE IF NOT EXISTS prog_bookkeeping_meta ("
    "key TEXT PRIMARY KEY CHECK(length(trim(key)) > 0), "
    "value TEXT NOT NULL)",
    "CREATE TABLE IF NOT EXISTS prog_conductor_state ("
    "program TEXT PRIMARY KEY CHECK("
    "substr(program, 1, 4) = '[ap:' AND substr(program, -1, 1) = ']' AND length(program) >= 6), "
    "state_handle TEXT NULL, "
    "last_rendered_sha256 TEXT NULL, "
    "history_dock_ap TEXT NULL, "
    "log_head_ap TEXT NULL, "
    "next_step TEXT NULL, "
    "next_reads_json TEXT NOT NULL DEFAULT '[]' CHECK(json_valid(next_reads_json)), "
    "pending_halt_json TEXT NULL CHECK(pending_halt_json IS NULL OR json_valid(pending_halt_json)), "
    "handoff_active INTEGER NOT NULL DEFAULT 0 CHECK(handoff_active IN (0, 1)), "
    "handoff_reason TEXT NULL, "
    "handoff_stopped_at REAL NULL, "
    "handoff_predecessor_n INTEGER NULL, "
    "handoff_successor_n INTEGER NULL, "
    "handoff_chat_notes_json TEXT NOT NULL DEFAULT '[]' CHECK(json_valid(handoff_chat_notes_json)), "
    "state_extra_json TEXT NOT NULL DEFAULT '{}' CHECK(json_valid(state_extra_json)), "
    "updated_at REAL NOT NULL, "
    "version INTEGER NOT NULL DEFAULT 1 CHECK(version >= 1))",
    "CREATE TABLE IF NOT EXISTS prog_conductor_items ("
    "program TEXT NOT NULL REFERENCES prog_conductor_state(program) ON DELETE CASCADE, "
    "item_kind TEXT NOT NULL CHECK(item_kind IN ('in_flight', 'wait', 'scope_entry', 'unreviewed_arrival')), "
    "item_key TEXT NOT NULL CHECK(length(trim(item_key)) > 0), "
    "socket_ap TEXT NULL, "
    "session_id TEXT NULL, "
    "status TEXT NOT NULL CHECK(status IN ('open', 'settled', 'retired')), "
    "payload_json TEXT NOT NULL DEFAULT '{}' CHECK(json_valid(payload_json)), "
    "opened_at REAL NOT NULL, "
    "settled_at REAL NULL, "
    "version INTEGER NOT NULL DEFAULT 1 CHECK(version >= 1), "
    "PRIMARY KEY (program, item_kind, item_key))",
    "CREATE TABLE IF NOT EXISTS prog_operation_journals ("
    "journal_key TEXT PRIMARY KEY CHECK(length(trim(journal_key)) > 0), "
    "program TEXT NOT NULL, "
    "operation_id TEXT NOT NULL, "
    "kind TEXT NOT NULL CHECK(kind IN ('step', 'handoff')), "
    "instruction_ref TEXT NULL, "
    "input_sha256 TEXT NOT NULL, "
    "input_bytes INTEGER NOT NULL, "
    "outcome TEXT NOT NULL CHECK(outcome IN ('in_progress', 'completed', 'failed', 'unknown', 'abandoned')), "
    "phase2_committed_at REAL NULL, "
    "phase2_state_version INTEGER NULL, "
    "receipt_ap TEXT NULL, "
    "journal_dir TEXT NULL, "
    "journal_path TEXT NOT NULL, "
    "summary_json TEXT NOT NULL CHECK(json_valid(summary_json)), "
    "started_at REAL NOT NULL, "
    "updated_at REAL NOT NULL, "
    "finished_at REAL NULL, "
    "version INTEGER NOT NULL DEFAULT 1)",
    "CREATE TABLE IF NOT EXISTS prog_bookkeeping_reclaim ("
    "path TEXT PRIMARY KEY CHECK(length(trim(path)) > 0), "
    "journal_key TEXT NOT NULL, "
    "kind TEXT NOT NULL CHECK(kind IN ('journal_dir')), "
    "queued_at REAL NOT NULL)",
)

_ROWS_DDL: tuple[str, ...] = (
    "CREATE TABLE IF NOT EXISTS prog_bookkeeping_rows ("
    "program TEXT NOT NULL, "
    "ap TEXT NOT NULL, "
    "row_kind TEXT NOT NULL, "
    "status TEXT NOT NULL, "
    "act_kind TEXT NULL, "
    "scope_kind TEXT, "
    "session_role TEXT, "
    "human_ap TEXT NULL, "
    "payload_json TEXT NOT NULL DEFAULT '{}' CHECK(json_valid(payload_json)), "
    "version INTEGER NOT NULL DEFAULT 1, "
    "updated_at REAL NOT NULL, "
    "PRIMARY KEY(program, ap))",
    "CREATE TABLE IF NOT EXISTS prog_ledger_items ("
    "program TEXT NOT NULL, "
    "item_id TEXT NOT NULL, "
    "item_kind TEXT NOT NULL, "
    "status TEXT NOT NULL, "
    "ref_ap TEXT NULL, "
    "payload_json TEXT NOT NULL DEFAULT '{}' CHECK(json_valid(payload_json)), "
    "version INTEGER NOT NULL DEFAULT 1, "
    "updated_at REAL NOT NULL, "
    "PRIMARY KEY(program, item_id))",
)


def _create_post_7a_db(db_path: Path, *, with_bookkeeping: bool = True, with_rows: bool = True) -> None:
    """Create a private tmp_path store at C7 stage 7a (engine floors 10/10, state v1, optional retired baton tables)."""
    with Store.open(db_path, create=True) as store:
        state_schema.ensure(store)

    conn = sqlite3.connect(db_path)
    try:
        conn.execute("PRAGMA foreign_keys=ON")
        if with_bookkeeping:
            for ddl in _BOOKKEEPING_DDL:
                conn.execute(ddl)
            conn.execute(
                "INSERT INTO engine_schema(name, version, updated_at, min_writer_version, min_reader_version) "
                "VALUES ('prog.bookkeeping', 1, 1700000000.0, 0, 0)"
            )
        if with_rows:
            for ddl in _ROWS_DDL:
                conn.execute(ddl)
            conn.execute(
                "INSERT INTO engine_schema(name, version, updated_at, min_writer_version, min_reader_version) "
                "VALUES ('prog.rows', 1, 1700000000.0, 0, 0)"
            )
        conn.commit()
    finally:
        conn.close()


def _seed_program_baton(
    db_path: Path,
    program: str,
    *,
    state_handle: str | None = "[ap:ST0001]",
    next_step: str = "continue unit work",
    next_reads: list[str] | None = None,
    state_extra: dict[str, Any] | None = None,
    pending_halt: dict[str, Any] | None = None,
    handoff_active: int = 0,
    version: int = 3,
    items: list[dict[str, Any]] | None = None,
    add_journal_and_reclaim: bool = False,
    add_rows_and_ledger: bool = False,
) -> None:
    conn = sqlite3.connect(db_path)
    try:
        conn.execute("PRAGMA foreign_keys=ON")
        conn.execute(
            "INSERT INTO prog_conductor_state("
            "program, state_handle, history_dock_ap, log_head_ap, next_step, next_reads_json, "
            "pending_halt_json, handoff_active, handoff_reason, handoff_stopped_at, "
            "handoff_predecessor_n, handoff_successor_n, handoff_chat_notes_json, state_extra_json, "
            "updated_at, version"
            ") VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, '[]', ?, ?, ?)",
            (
                program,
                state_handle,
                "[ap:HIST01]",
                "[ap:LOG001]",
                next_step,
                json.dumps(next_reads if next_reads is not None else ["[ap:READ01]"]),
                json.dumps(pending_halt) if pending_halt is not None else None,
                handoff_active,
                "context_full" if handoff_active else None,
                1700000500.0 if handoff_active else None,
                12 if handoff_active else None,
                13 if handoff_active else None,
                json.dumps(state_extra if state_extra is not None else {"stage_configuration": "[ap:SC0001]"}),
                1700000100.0,
                version,
            ),
        )
        for item in items or ():
            conn.execute(
                "INSERT INTO prog_conductor_items("
                "program, item_kind, item_key, socket_ap, session_id, status, payload_json, opened_at, version"
                ") VALUES (?, ?, ?, ?, ?, ?, ?, ?, 1)",
                (
                    program,
                    item["item_kind"],
                    item["item_key"],
                    item.get("socket_ap"),
                    item.get("session_id"),
                    item.get("status", "open"),
                    json.dumps(item.get("payload", {})),
                    item.get("opened_at", 1700000050.0),
                ),
            )
        if add_journal_and_reclaim:
            jkey = f"j-{program[4:-1]}"
            conn.execute(
                "INSERT INTO prog_operation_journals("
                "journal_key, program, operation_id, kind, input_sha256, input_bytes, outcome, "
                "journal_path, summary_json, started_at, updated_at, version"
                ") VALUES (?, ?, 'op-1', 'step', 'abc123', 42, 'completed', '/tmp/j.json', '{}', 1700000010.0, 1700000020.0, 1)",
                (jkey, program),
            )
            conn.execute(
                "INSERT INTO prog_bookkeeping_reclaim(path, journal_key, kind, queued_at) "
                "VALUES (?, ?, 'journal_dir', 1700000030.0)",
                (f"/tmp/reclaim-{program[4:-1]}", jkey),
            )
        if add_rows_and_ledger:
            conn.execute(
                "INSERT INTO prog_bookkeeping_rows("
                "program, ap, row_kind, status, payload_json, version, updated_at"
                ") VALUES (?, '[ap:ROW001]', 'result', 'landed', '{\"ok\":true}', 1, 1700000040.0)",
                (program,),
            )
            conn.execute(
                "INSERT INTO prog_ledger_items("
                "program, item_id, item_kind, status, payload_json, version, updated_at"
                ") VALUES (?, 'L-1', 'obligation', 'open', '{\"note\":\"check\"}', 1, 1700000045.0)",
                (program,),
            )
        conn.commit()
    finally:
        conn.close()


def _table_counts(db_path: Path, tables: tuple[str, ...] = oc_baton_publish.BATON_TABLES) -> dict[str, int]:
    conn = sqlite3.connect(db_path)
    try:
        return {t: int(conn.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0]) for t in tables}
    finally:
        conn.close()


def _read_jsonl(path: Path) -> list[dict[str, Any]]:
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


class FakeWorkflowy:
    """In-memory Workflowy client implementing node.edit, node.append_note, and read_note."""

    def __init__(
        self,
        *,
        on_call=None,
        on_read=None,
        page_names: dict[str, str] | None = None,
        fail_edit_handles: dict[str, Exception | str] | None = None,
        fail_append_handles: dict[str, Exception | str] | None = None,
        fail_read_handles: dict[str, Exception] | None = None,
        fail_readback_handles: dict[str, Exception] | None = None,
        corrupt_read_handles: dict[str, Any] | None = None,
    ):
        self.notes: dict[str, str] = {}
        self.calls: list[tuple[str, str, dict[str, Any]]] = []
        self.on_call = on_call
        self.on_read = on_read
        self.page_names = dict(page_names or {})
        self.fail_edit_handles = dict(fail_edit_handles or {})
        self.fail_append_handles = dict(fail_append_handles or {})
        self.fail_read_handles = dict(fail_read_handles or {})
        self.fail_readback_handles = dict(fail_readback_handles or {})
        self.corrupt_read_handles = dict(corrupt_read_handles or {})

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False

    async def call(self, family: str, verb: str, params: dict[str, Any] | None = None) -> str:
        params = dict(params or {})
        self.calls.append((family, verb, params))
        if self.on_call is not None:
            self.on_call(family, verb, params)
        handle = params.get("node_handle", "")
        if family == "node" and verb == "edit":
            if handle in self.fail_edit_handles:
                outcome = self.fail_edit_handles[handle]
                if isinstance(outcome, BaseException):
                    raise outcome
                return outcome
            self.notes[handle] = params["note"]
            return json.dumps({"success": True})
        if family == "node" and verb == "append_note":
            if handle in self.fail_append_handles:
                outcome = self.fail_append_handles[handle]
                if isinstance(outcome, BaseException):
                    raise outcome
                return outcome
            sep = params.get("separator", "\n")
            self.notes[handle] = self.notes.get(handle, "") + sep + params["text"]
            return json.dumps({"success": True})
        raise AssertionError(f"unexpected NEXUS call {family}.{verb}")

    async def read_note(self, handle: str) -> tuple[str, str]:
        self.calls.append(("node", "read", {"node_handle": handle}))
        if self.on_read is not None:
            self.on_read(handle)
        if handle in self.fail_read_handles:
            raise self.fail_read_handles[handle]
        if handle in self.fail_readback_handles and handle in self.notes:
            raise self.fail_readback_handles[handle]
        name = self.page_names.get(handle, f"Title {handle}")
        if handle in self.corrupt_read_handles:
            raw = self.corrupt_read_handles[handle]
            return name, raw(self.notes.get(handle, "")) if callable(raw) else raw
        note = self.notes.get(handle, "")
        return name, ("\n" + note) if note else ""


# ------------------------------------------------------------------------------ 11 locked test IDs


def test_refuses_before_7a_or_when_no_rows_remain(tmp_path, capsys):
    # Case A: pre-7a database WITHOUT floor columns (engine v9). Must refuse cutover_7a_not_done
    # BEFORE Store.open(), leaving the database file byte-identical and creating zero dumps.
    pre_db = tmp_path / "pre7a.sqlite3"
    conn = sqlite3.connect(pre_db)
    try:
        conn.execute("CREATE TABLE engine_schema(name TEXT PRIMARY KEY, version INTEGER NOT NULL, updated_at REAL NOT NULL)")
        conn.execute("INSERT INTO engine_schema(name, version, updated_at) VALUES ('engine', 9, 1700000000.0)")
        conn.execute("INSERT INTO engine_schema(name, version, updated_at) VALUES ('prog.bookkeeping', 1, 1700000000.0)")
        for ddl in _BOOKKEEPING_DDL:
            conn.execute(ddl)
        conn.execute(
            "INSERT INTO prog_conductor_state(program, state_handle, updated_at, version) "
            "VALUES ('[ap:PRE001]', '[ap:HPRE01]', 1700000000.0, 1)"
        )
        conn.commit()
    finally:
        conn.close()

    before_bytes = pre_db.read_bytes()
    act_rec = tmp_path / "c7-20261215T050000Z.jsonl"
    rc = oc_baton_publish.main(["--apply", "--db", str(pre_db), "--activation-record", str(act_rec)])
    assert rc == 2
    err = capsys.readouterr().err
    assert "cutover_7a_not_done" in err
    assert pre_db.read_bytes() == before_bytes
    assert not (tmp_path / "pre7a.sqlite3-wal").exists()
    assert not act_rec.exists()
    assert list(tmp_path.glob("baton-export-*.json")) == []

    # Case B: engine floors raised to 10/10, but `state` schema is still absent -> still cutover_7a_not_done.
    no_state_db = tmp_path / "no_state.sqlite3"
    with Store.open(no_state_db, create=True):
        pass
    rc_nostate = oc_baton_publish.main(["--apply", "--db", str(no_state_db), "--activation-record", str(act_rec)])
    assert rc_nostate == 2
    assert "cutover_7a_not_done" in capsys.readouterr().err

    # Case C: stage 7a complete, baton tables exist, 0 baton rows -> refuses no_baton_rows.
    empty_db = tmp_path / "empty_batons.sqlite3"
    _create_post_7a_db(empty_db)
    rc_empty = oc_baton_publish.main(["--apply", "--db", str(empty_db), "--activation-record", str(act_rec)])
    assert rc_empty == 2
    assert "no_baton_rows" in capsys.readouterr().err
    assert not act_rec.exists()
    assert list(tmp_path.glob("baton-export-*.json")) == []

    # Case D: stage 7a complete, neither retired baton family in engine_schema -> refuses no_baton_rows.
    no_families_db = tmp_path / "no_families.sqlite3"
    _create_post_7a_db(no_families_db, with_bookkeeping=False, with_rows=False)
    rc_nofam = oc_baton_publish.main(["--apply", "--db", str(no_families_db), "--activation-record", str(act_rec)])
    assert rc_nofam == 2
    assert "no_baton_rows" in capsys.readouterr().err


def test_dump_written_with_rows_and_whole_render_before_any_page_write(tmp_path):
    db_path = tmp_path / "engine.sqlite3"
    _create_post_7a_db(db_path)
    _seed_program_baton(
        db_path,
        "[ap:PRG001]",
        state_handle="[ap:ST0001]",
        next_step="Step 7b whole baton check",
        items=[{"item_kind": "in_flight", "item_key": "w1", "socket_ap": "[ap:SOCK01]", "session_id": "ses-1"}],
        add_journal_and_reclaim=True,
        add_rows_and_ledger=True,
    )
    act_rec = tmp_path / "c7-20261215T050100Z.jsonl"
    observed_before_first_write: dict[str, Any] = {}

    def on_call(family: str, verb: str, params: dict[str, Any]) -> None:
        if family == "node" and verb == "edit" and not observed_before_first_write:
            dumps = sorted(tmp_path.glob("baton-export-c7-20261215T050100Z-*.json"))
            assert len(dumps) == 1
            dump_bytes = dumps[0].read_bytes()
            records = _read_jsonl(act_rec)
            assert len(records) == 1
            assert records[0]["event"] == "baton_dump"
            assert records[0]["dump_path"] == str(dumps[0])
            assert records[0]["dump_sha256"] == hashlib.sha256(dump_bytes).hexdigest()
            payload = json.loads(dump_bytes.decode("utf-8"))
            assert len(payload["programs"]) == 1
            entry = payload["programs"][0]
            assert entry["program"] == "[ap:PRG001]"
            assert len(entry["raw_rows"]["prog_conductor_state"]) == 1
            assert len(entry["raw_rows"]["prog_conductor_items"]) == 1
            assert len(entry["raw_rows"]["prog_operation_journals"]) == 1
            assert len(entry["raw_rows"]["prog_bookkeeping_reclaim"]) == 1
            assert len(entry["raw_rows"]["prog_bookkeeping_rows"]) == 1
            assert len(entry["raw_rows"]["prog_ledger_items"]) == 1
            assert entry["render"] and "Step 7b whole baton check" in entry["render"]
            observed_before_first_write["verified"] = True

    fake = FakeWorkflowy(on_call=on_call)
    rc = oc_baton_publish.main(
        ["--apply", "--db", str(db_path), "--activation-record", str(act_rec)],
        client_factory=lambda: fake,
    )
    assert rc == 0
    assert observed_before_first_write.get("verified") is True


def test_no_nexus_call_file_write_or_render_inside_a_store_transaction(tmp_path, monkeypatch):
    db_path = tmp_path / "engine.sqlite3"
    _create_post_7a_db(db_path)
    _seed_program_baton(db_path, "[ap:TX0001]", state_handle="[ap:STTX01]")
    act_rec = tmp_path / "c7-20261215T050200Z.jsonl"

    active_store: list[Store] = []
    real_open = Store.open

    def tracking_open(path=None):
        s = real_open(path)
        active_store.append(s)
        return s

    def assert_no_open_tx(where: str) -> None:
        for s in active_store:
            assert s._tx is None, f"{where} ran inside an open write transaction"
            assert s._read_tx is None, f"{where} ran inside an open read_snapshot"

    real_render = oc_baton_publish.render_baton_whole
    real_write_dump = oc_baton_publish._write_plain_dump
    real_append_rec = oc_baton_publish._append_activation_record
    checks: list[str] = []

    def checked_render(*args, **kwargs):
        assert_no_open_tx("render_baton_whole")
        checks.append("render")
        return real_render(*args, **kwargs)

    def checked_dump(*args, **kwargs):
        assert_no_open_tx("_write_plain_dump")
        checks.append("dump")
        return real_write_dump(*args, **kwargs)

    def checked_append(*args, **kwargs):
        assert_no_open_tx("_append_activation_record")
        checks.append("activation_record")
        return real_append_rec(*args, **kwargs)

    monkeypatch.setattr(oc_baton_publish.Store, "open", staticmethod(tracking_open))
    monkeypatch.setattr(oc_baton_publish, "render_baton_whole", checked_render)
    monkeypatch.setattr(oc_baton_publish, "_write_plain_dump", checked_dump)
    monkeypatch.setattr(oc_baton_publish, "_append_activation_record", checked_append)

    fake = FakeWorkflowy(
        on_call=lambda f, v, p: (assert_no_open_tx(f"nexus:{f}.{v}"), checks.append(f"nexus:{f}.{v}")),
        on_read=lambda h: (assert_no_open_tx("nexus:node.read"), checks.append("nexus:node.read")),
    )
    rc = oc_baton_publish.main(
        ["--apply", "--db", str(db_path), "--activation-record", str(act_rec)],
        client_factory=lambda: fake,
    )
    assert rc == 0
    assert checks[:6] == [
        "render",
        "dump",
        "activation_record",
        "nexus:node.read",
        "nexus:node.edit",
        "nexus:node.read",
    ]
    assert checks[-1] == "activation_record"


def test_whole_render_no_truncation():
    long_step = "SENTINEL-BEGIN-" + ("X" * 120_000) + "-SENTINEL-END"
    extra_prose = "EXTRA-PROSE-" + ("Y" * 12_000) + "-EXTRA-END"
    many_reads = [f"[ap:RD{i:04d}]" for i in range(25)]
    arrivals = [
        {"item_kind": "unreviewed_arrival", "item_key": f"M-{i:03d}", "status": "open", "payload_json": "{}", "opened_at": 1700000000.0 + i}
        for i in range(12)
    ]
    scopes = [
        {"item_kind": "scope_entry", "item_key": f"[ap:SC{i:04d}]", "status": "open", "payload_json": "{}", "opened_at": 1700000100.0 + i}
        for i in range(24)
    ]
    state_row = {
        "program": "[ap:BIG001]",
        "version": 9,
        "updated_at": 1700000999.0,
        "history_dock_ap": "[ap:HIST99]",
        "log_head_ap": "[ap:LOG099]",
        "next_step": long_step,
        "next_reads_json": json.dumps(many_reads),
        "pending_halt_json": json.dumps({"reason": "waiting on review"}),
        "handoff_active": 1,
        "handoff_reason": "ctx",
        "handoff_stopped_at": 1700000900.0,
        "handoff_predecessor_n": 4,
        "handoff_successor_n": 5,
        "state_extra_json": json.dumps({"stage_configuration": "[ap:SC0001]", "custom_notes": extra_prose}),
    }
    note, digest = oc_baton_publish.render_baton_whole(state_row, [*arrivals, *scopes])
    assert len(note.encode("utf-8")) > 100_000
    assert digest == hashlib.sha256(note.encode("utf-8")).hexdigest()
    assert note.startswith("```yaml\n") and note.endswith("```\n")
    doc = yaml.safe_load(note[len("```yaml\n") : -len("```\n")])["conductor_state"]
    assert "truncated" not in doc
    assert "baton_cmd" not in doc
    assert doc["next_step"] == long_step
    assert doc["custom_notes"] == extra_prose
    assert doc["next_reads"] == many_reads
    assert doc["active_scopes"] == [f"[ap:SC{i:04d}]" for i in range(24)]
    assert doc["unreviewed_arrivals"] == {"count": 12, "newest": [f"M-{i:03d}" for i in range(12)]}
    assert doc["handoff_status"]["active"] is True
    assert doc["handoff_status"]["successor_n"] == 5


def test_parts_when_over_one_call(tmp_path):
    db_path = tmp_path / "engine.sqlite3"
    _create_post_7a_db(db_path)
    # Include multi-byte UTF-8 emojis & accented text so UTF-8 boundary splitting is exercised too.
    big_step = ("🧭 café — " * 400) + "TAIL-EXACT"
    _seed_program_baton(db_path, "[ap:PART01]", state_handle="[ap:HPRT01]", next_step=big_step)
    act_rec = tmp_path / "c7-20261215T050300Z.jsonl"
    fake = FakeWorkflowy()

    rc = oc_baton_publish.main(
        ["--apply", "--db", str(db_path), "--activation-record", str(act_rec), "--part-max-bytes", "512"],
        client_factory=lambda: fake,
    )
    assert rc == 0
    edit_calls = [c for c in fake.calls if c[0] == "node" and c[1] == "edit"]
    append_calls = [c for c in fake.calls if c[0] == "node" and c[1] == "append_note"]
    read_calls = [c for c in fake.calls if c[0] == "node" and c[1] == "read"]
    assert len(edit_calls) == 1
    assert len(append_calls) >= 5
    assert len(read_calls) == 2
    assert edit_calls[0][2]["diff"] == "none"
    assert len(edit_calls[0][2]["note"].encode("utf-8")) <= 512
    for _fam, _verb, params in append_calls:
        assert params["separator"] == ""
        assert 0 < len(params["text"].encode("utf-8")) <= 512

    dump_files = list(tmp_path.glob("baton-export-*.json"))
    dump_render = json.loads(dump_files[0].read_text(encoding="utf-8"))["programs"][0]["render"]
    assert fake.notes["[ap:HPRT01]"] == dump_render
    assert sum(_table_counts(db_path).values()) == 0


def test_readback_equal_rechecks_raw_rows_and_deletes(tmp_path):
    db_path = tmp_path / "engine.sqlite3"
    _create_post_7a_db(db_path)
    _seed_program_baton(
        db_path,
        "[ap:OK0001]",
        state_handle="[ap:HOK001]",
        items=[{"item_kind": "wait", "item_key": "w1", "payload": {"why": "test"}}],
        add_journal_and_reclaim=True,
        add_rows_and_ledger=True,
    )
    # Also seed global prog_bookkeeping_meta and an orphan reclaim row -> cleared once all per-program rows are 0.
    conn = sqlite3.connect(db_path)
    try:
        conn.execute("INSERT INTO prog_bookkeeping_meta(key, value) VALUES ('migrated_at', '1700000000.0')")
        conn.execute(
            "INSERT INTO prog_bookkeeping_reclaim(path, journal_key, kind, queued_at) "
            "VALUES ('/tmp/orphan-reclaim', 'j-orphan', 'journal_dir', 1700000001.0)"
        )
        conn.commit()
    finally:
        conn.close()

    act_rec = tmp_path / "c7-20261215T050400Z.jsonl"
    fake = FakeWorkflowy()
    rc = oc_baton_publish.main(
        ["--apply", "--db", str(db_path), "--activation-record", str(act_rec), "--json"],
        client_factory=lambda: fake,
    )
    assert rc == 0
    counts = _table_counts(db_path)
    assert counts == {t: 0 for t in oc_baton_publish.BATON_TABLES}
    lines = _read_jsonl(act_rec)
    assert [line["event"] for line in lines] == ["baton_dump", "baton_publish_summary"]
    assert lines[1]["published"] == ["[ap:OK0001]"]
    assert lines[1]["global_cleanup"] == "cleaned"
    assert lines[1]["remaining_rows"] == 0


def test_rows_changed_since_export_refuses_without_deleting(tmp_path, capsys):
    db_path = tmp_path / "engine.sqlite3"
    _create_post_7a_db(db_path)
    _seed_program_baton(
        db_path,
        "[ap:CHG001]",
        state_handle="[ap:HCHG01]",
        next_step="original step",
        items=[{"item_kind": "wait", "item_key": "w1"}],
        add_journal_and_reclaim=True,
        add_rows_and_ledger=True,
    )
    act_rec = tmp_path / "c7-20261215T050500Z.jsonl"

    # Also verify global prog_bookkeeping_meta stays untouched whenever any program failed to delete.
    conn = sqlite3.connect(db_path)
    try:
        conn.execute("INSERT INTO prog_bookkeeping_meta(key, value) VALUES ('migrated_at', '1700000000.0')")
        conn.commit()
    finally:
        conn.close()

    def mutate_during_read(_handle: str) -> None:
        conn = sqlite3.connect(db_path)
        try:
            conn.execute("UPDATE prog_conductor_state SET next_step = 'mutated concurrently' WHERE program = '[ap:CHG001]'")
            conn.commit()
        finally:
            conn.close()

    fake = FakeWorkflowy(on_read=mutate_during_read)
    rc = oc_baton_publish.main(
        ["--apply", "--db", str(db_path), "--activation-record", str(act_rec)],
        client_factory=lambda: fake,
    )
    assert rc == 1
    out = capsys.readouterr().out
    assert "rows_changed_since_export" in out and "[ap:CHG001]" in out
    counts = _table_counts(db_path)
    assert counts["prog_bookkeeping_meta"] == 1
    assert counts["prog_conductor_state"] == 1
    assert counts["prog_conductor_items"] == 1
    assert counts["prog_operation_journals"] == 1
    assert counts["prog_bookkeeping_reclaim"] == 1
    assert counts["prog_bookkeeping_rows"] == 1
    assert counts["prog_ledger_items"] == 1
    summary = _read_jsonl(act_rec)[-1]
    assert summary["rows_changed_since_export"] == ["[ap:CHG001]"]
    assert summary["global_cleanup"] == "kept_pending_programs"
    assert summary["remaining_rows"] == 7


def test_readback_mismatch_refusal_or_error_keeps_rows_names_and_continues(tmp_path, capsys):
    db_path = tmp_path / "engine.sqlite3"
    _create_post_7a_db(db_path)
    _seed_program_baton(db_path, "[ap:P00001]", state_handle="[ap:H00001]", next_step="mismatch case")
    _seed_program_baton(db_path, "[ap:P00002]", state_handle="[ap:H00002]", next_step="refusal case")
    _seed_program_baton(db_path, "[ap:P00003]", state_handle="[ap:H00003]", next_step="read error case")
    _seed_program_baton(db_path, "[ap:P00004]", state_handle="[ap:H00004]", next_step="malformed reply case")
    _seed_program_baton(db_path, "[ap:P00005]", state_handle="[ap:H00005]", next_step="healthy case")
    act_rec = tmp_path / "c7-20261215T050600Z.jsonl"

    fake = FakeWorkflowy(
        corrupt_read_handles={"[ap:H00001]": "DIFFERENT BYTES"},
        fail_edit_handles={
            "[ap:H00002]": json.dumps({"success": False, "error": {"code": "frozen_target", "message": "page frozen"}}),
            "[ap:H00004]": '{"truncated_json": ',
        },
        fail_readback_handles={
            "[ap:H00003]": WorkflowyToolError("read failed", error={"code": "node_not_found"})
        },
    )
    rc = oc_baton_publish.main(
        ["--apply", "--db", str(db_path), "--activation-record", str(act_rec)],
        client_factory=lambda: fake,
    )
    assert rc == 1
    out = capsys.readouterr().out
    assert "[ap:P00001]" in out and "readback_mismatch" in out
    assert "[ap:P00002]" in out and "write_failed" in out
    assert "[ap:P00003]" in out and "readback_failed" in out
    assert "[ap:P00004]" in out and "write_failed" in out
    assert "[ap:P00005]" in out and "published" in out

    conn = sqlite3.connect(db_path)
    try:
        remaining = [r[0] for r in conn.execute("SELECT program FROM prog_conductor_state ORDER BY program ASC")]
    finally:
        conn.close()
    assert remaining == ["[ap:P00001]", "[ap:P00002]", "[ap:P00003]", "[ap:P00004]"]
    summary = _read_jsonl(act_rec)[-1]
    assert summary["published"] == ["[ap:P00005]"]
    assert summary["failed"] == ["[ap:P00001]", "[ap:P00002]", "[ap:P00003]", "[ap:P00004]"]
    assert summary["remaining_rows"] == 4


def test_readback_extra_leading_newline_fails_mismatch_without_deleting(tmp_path):
    db_path = tmp_path / "engine.sqlite3"
    _create_post_7a_db(db_path)
    _seed_program_baton(db_path, "[ap:NL0001]", state_handle="[ap:HNL001]", next_step="exact byte check")
    act_rec = tmp_path / "c7-20261215T050650Z.jsonl"

    # Stored note with an extra genuine leading "\n" arrives framed as "\n\n" + expected;
    # unframing drops at most one "\n", leaving a 1-byte mismatch that must NOT delete rows.
    fake = FakeWorkflowy(corrupt_read_handles={"[ap:HNL001]": lambda note: "\n\n" + note})
    rc = oc_baton_publish.main(
        ["--apply", "--db", str(db_path), "--activation-record", str(act_rec), "--json"],
        client_factory=lambda: fake,
    )
    assert rc == 1
    assert _table_counts(db_path)["prog_conductor_state"] == 1
    summary = _read_jsonl(act_rec)[-1]
    assert summary["failed"] == ["[ap:NL0001]"]
    assert summary["published"] == []
    assert summary["remaining_rows"] == 1


def test_page_shared_keeps_all_naming_programs_and_continues(tmp_path, capsys):
    db_path = tmp_path / "engine.sqlite3"
    _create_post_7a_db(db_path)
    # Different spellings of the same canonical handle ([ap:shared1] vs ap:SHARED1) MUST detect page_shared!
    _seed_program_baton(db_path, "[ap:SH0001]", state_handle=" [ap:shared1] ", next_step="first owner")
    _seed_program_baton(db_path, "[ap:SH0002]", state_handle="ap:SHARED1", next_step="second owner")
    _seed_program_baton(db_path, "[ap:SH0003]", state_handle="[ap:UNIQ03]", next_step="unique owner")
    act_rec = tmp_path / "c7-20261215T050700Z.jsonl"

    fake = FakeWorkflowy()
    rc = oc_baton_publish.main(
        ["--apply", "--db", str(db_path), "--activation-record", str(act_rec)],
        client_factory=lambda: fake,
    )
    assert rc == 1
    out = capsys.readouterr().out
    assert "page_shared" in out and "[ap:SH0001]" in out and "[ap:SH0002]" in out and "[ap:SHARED1]" in out
    # Shared page was NEVER written; unique page WAS written and deleted.
    written_handles = {p["node_handle"] for _f, v, p in fake.calls if v == "edit"}
    assert written_handles == {"[ap:UNIQ03]"}

    conn = sqlite3.connect(db_path)
    try:
        remaining = [r[0] for r in conn.execute("SELECT program FROM prog_conductor_state ORDER BY program ASC")]
    finally:
        conn.close()
    assert remaining == ["[ap:SH0001]", "[ap:SH0002]"]
    summary = _read_jsonl(act_rec)[-1]
    assert summary["page_shared"] == ["[ap:SH0001]", "[ap:SH0002]"]
    assert summary["published"] == ["[ap:SH0003]"]


def test_missing_handle_exported_named_and_deleted(tmp_path, capsys):
    db_path = tmp_path / "engine.sqlite3"
    _create_post_7a_db(db_path)
    # Program 1: state row with whitespace-only handle.
    _seed_program_baton(
        db_path,
        "[ap:MISS01]",
        state_handle="   ",
        next_step="exported before delete",
        items=[{"item_kind": "scope_entry", "item_key": "[ap:SC001]"}],
        add_journal_and_reclaim=True,
    )
    # Program 2: no prog_conductor_state row at all, only prog_bookkeeping_rows + prog_ledger_items.
    conn = sqlite3.connect(db_path)
    try:
        conn.execute(
            "INSERT INTO prog_bookkeeping_rows(program, ap, row_kind, status, payload_json, version, updated_at) "
            "VALUES ('[ap:MISS02]', '[ap:AP0002]', 'spec', 'draft', '{}', 1, 1700000050.0)"
        )
        conn.execute(
            "INSERT INTO prog_ledger_items(program, item_id, item_kind, status, payload_json, version, updated_at) "
            "VALUES ('[ap:MISS02]', 'ITEM-2', 'nit', 'open', '{}', 1, 1700000055.0)"
        )
        conn.commit()
    finally:
        conn.close()

    act_rec = tmp_path / "c7-20261215T050800Z.jsonl"

    class RefusingWorkflowy:
        async def __aenter__(self):
            raise AssertionError("missing_handle-only run must make zero NEXUS calls")

        async def __aexit__(self, *exc):
            return False

    rc = oc_baton_publish.main(
        ["--apply", "--db", str(db_path), "--activation-record", str(act_rec)],
        client_factory=RefusingWorkflowy,
    )
    assert rc == 0
    out = capsys.readouterr().out
    assert "missing_handle" in out and "[ap:MISS01]" in out and "[ap:MISS02]" in out
    assert sum(_table_counts(db_path).values()) == 0

    dump_files = list(tmp_path.glob("baton-export-*.json"))
    assert len(dump_files) == 1
    dump = json.loads(dump_files[0].read_text(encoding="utf-8"))
    by_prog = {p["program"]: p for p in dump["programs"]}
    assert by_prog["[ap:MISS01]"]["normalized_handle"] is None
    assert "exported before delete" in by_prog["[ap:MISS01]"]["render"]
    assert by_prog["[ap:MISS02]"]["normalized_handle"] is None
    assert by_prog["[ap:MISS02]"]["render"] is None
    assert len(by_prog["[ap:MISS02]"]["raw_rows"]["prog_bookkeeping_rows"]) == 1
    assert len(by_prog["[ap:MISS02]"]["raw_rows"]["prog_ledger_items"]) == 1


def test_rerun_writes_only_remaining_programs_skips_deleted_and_preserves_prior_dump(tmp_path):
    db_path = tmp_path / "engine.sqlite3"
    _create_post_7a_db(db_path)
    _seed_program_baton(db_path, "[ap:RR0001]", state_handle="[ap:HRR001]", next_step="succeeds run 1")
    _seed_program_baton(db_path, "[ap:RR0002]", state_handle="[ap:HRR002]", next_step="fails run 1, succeeds run 2")
    act_rec = tmp_path / "c7-20261215T050900Z.jsonl"

    # Use the SAME fixed second timestamp on both runs to prove exclusive-create preserves run 1's dump!
    fixed_t1 = datetime(2026, 12, 15, 5, 9, 0, 111111, tzinfo=timezone.utc)
    fixed_t2 = datetime(2026, 12, 15, 5, 9, 0, 222222, tzinfo=timezone.utc)

    fake1 = FakeWorkflowy(fail_edit_handles={"[ap:HRR002]": RuntimeError("transient_error")})
    rc1 = oc_baton_publish.main(
        ["--apply", "--db", str(db_path), "--activation-record", str(act_rec)],
        client_factory=lambda: fake1,
        now_fn=lambda: fixed_t1,
    )
    assert rc1 == 1
    dumps_after_1 = sorted(tmp_path.glob("baton-export-c7-20261215T050900Z-*.json"))
    assert len(dumps_after_1) == 1
    dump1_path = dumps_after_1[0]
    dump1_bytes = dump1_path.read_bytes()

    # Run 2: skips [ap:RR0001] (already deleted), writes ONLY [ap:RR0002], preserves dump 1 untouched!
    fake2 = FakeWorkflowy()
    rc2 = oc_baton_publish.main(
        ["--apply", "--db", str(db_path), "--activation-record", str(act_rec)],
        client_factory=lambda: fake2,
        now_fn=lambda: fixed_t2,
    )
    assert rc2 == 0
    assert dump1_path.read_bytes() == dump1_bytes
    dumps_after_2 = sorted(tmp_path.glob("baton-export-c7-20261215T050900Z-*.json"))
    assert len(dumps_after_2) == 2
    assert {p["node_handle"] for _f, v, p in fake2.calls if v == "edit"} == {"[ap:HRR002]"}
    assert sum(_table_counts(db_path).values()) == 0

    events = _read_jsonl(act_rec)
    assert [e["event"] for e in events] == [
        "baton_dump",
        "baton_publish_summary",
        "baton_dump",
        "baton_publish_summary",
    ]
    assert events[0]["dump_path"] != events[2]["dump_path"]
    assert events[3]["published"] == ["[ap:RR0002]"]
    assert events[3]["remaining_rows"] == 0


def test_dry_run_read_only_and_cli_flag_validation(tmp_path, capsys, monkeypatch):
    # Pre-7a DB: dry-run stays on Store.reader(), never calls Store.open(), leaves DB byte-identical.
    pre_db = tmp_path / "dry_pre7a.sqlite3"
    conn = sqlite3.connect(pre_db)
    try:
        conn.execute("CREATE TABLE engine_schema(name TEXT PRIMARY KEY, version INTEGER NOT NULL, updated_at REAL NOT NULL)")
        conn.execute("INSERT INTO engine_schema(name, version, updated_at) VALUES ('engine', 9, 1700000000.0)")
        conn.execute("INSERT INTO engine_schema(name, version, updated_at) VALUES ('prog.bookkeeping', 1, 1700000000.0)")
        for ddl in _BOOKKEEPING_DDL:
            conn.execute(ddl)
        conn.execute(
            "INSERT INTO prog_conductor_state(program, state_handle, updated_at, version) "
            "VALUES ('[ap:DRY001]', '[ap:HDRY01]', 1700000000.0, 1)"
        )
        conn.commit()
    finally:
        conn.close()

    before_bytes = pre_db.read_bytes()
    import oc_view

    monkeypatch.setattr(oc_view, "Workflowy", lambda: (_ for _ in ()).throw(AssertionError("dry-run must not open Workflowy")))
    rc_dry = oc_baton_publish.main(["--db", str(pre_db), "--json"])
    assert rc_dry == 0
    assert pre_db.read_bytes() == before_bytes
    dry_report = json.loads(capsys.readouterr().out)
    assert dry_report["mode"] == "dry_run"
    assert dry_report["stage_7a_ready"] is False
    assert dry_report["total_rows"] == 1
    assert dry_report["publishable_programs"] == [{"program": "[ap:DRY001]", "handle": "[ap:HDRY01]"}]

    # Strict CLI validation: missing --activation-record on --apply, empty flags, invalid --part-max-bytes.
    for bad_argv in (
        ["--apply", "--db", str(pre_db)],
        ["--apply", "--db", str(pre_db), "--activation-record", "   "],
        ["--apply", "--db", str(pre_db), "--activation-record", str(tmp_path / "missing-dir" / "a.jsonl")],
        ["--apply", "--db", str(pre_db), "--activation-record", str(tmp_path / "a.jsonl"), "--backups-dir", ""],
        ["--apply", "--db", str(pre_db), "--activation-record", str(tmp_path / "a.jsonl"), "--backups-dir", str(tmp_path / "nope")],
        ["--db", ""],
        ["--db", str(pre_db), "--part-max-bytes", "0"],
        ["--db", str(pre_db), "--part-max-bytes", "-5"],
    ):
        assert oc_baton_publish.main(bad_argv) == 2
        assert "invalid_argument" in capsys.readouterr().err


# ------------------------------------------------------------------------------ D-4 / so-r20 item 1: page newer than row


def test_page_newer_than_row_skips_write_deletes_rows_and_reports_versions(tmp_path, capsys):
    db_path = tmp_path / "engine.sqlite3"
    _create_post_7a_db(db_path)
    _seed_program_baton(
        db_path,
        "[ap:NEW001]",
        state_handle="[ap:HNEW01]",
        version=2533,
        next_step="older row baton",
        items=[{"item_kind": "wait", "item_key": "w1"}],
        add_journal_and_reclaim=True,
        add_rows_and_ledger=True,
    )
    conn = sqlite3.connect(db_path)
    try:
        conn.execute("INSERT INTO prog_bookkeeping_meta(key, value) VALUES ('migrated_at', '1700000000.0')")
        conn.commit()
    finally:
        conn.close()

    act_rec = tmp_path / "c7-20261216T130000Z.jsonl"
    fake = FakeWorkflowy(
        page_names={"[ap:HNEW01]": "[ap:HNEW01] ⚙️ ConductorState · v2540 · implementation · active"}
    )
    rc = oc_baton_publish.main(
        ["--apply", "--db", str(db_path), "--activation-record", str(act_rec)],
        client_factory=lambda: fake,
    )
    assert rc == 0
    out = capsys.readouterr().out
    assert "page_newer_than_row=1" in out
    assert "page_newer_than_row: [ap:NEW001] ([ap:HNEW01]) page v2540 > row v2533" in out

    # Zero page writes; exactly one pre-write read for the handle.
    assert [c for c in fake.calls if c[0] == "node" and c[1] in ("edit", "append_note")] == []
    assert [c for c in fake.calls if c[0] == "node" and c[1] == "read"] == [
        ("node", "read", {"node_handle": "[ap:HNEW01]"})
    ]

    # Rows deleted and global cleanup completed because page_newer_than_row counts as done.
    assert _table_counts(db_path) == {t: 0 for t in oc_baton_publish.BATON_TABLES}

    # Activation record names page_newer_than_row with both versions and handle; dump holds all rows.
    lines = _read_jsonl(act_rec)
    assert [line["event"] for line in lines] == ["baton_dump", "baton_publish_summary"]
    summary = lines[1]
    assert summary["published"] == []
    assert summary["page_newer_than_row"] == ["[ap:NEW001]"]
    assert summary["failed"] == []
    assert summary["rows_changed_since_export"] == []
    assert summary["global_cleanup"] == "cleaned"
    assert summary["remaining_rows"] == 0
    assert summary["results"] == [
        {
            "program": "[ap:NEW001]",
            "handle": "[ap:HNEW01]",
            "status": "page_newer_than_row",
            "page_version": 2540,
            "row_version": 2533,
        }
    ]
    dump = json.loads(Path(summary["dump_path"]).read_text(encoding="utf-8"))
    assert dump["programs"][0]["raw_rows"]["prog_conductor_state"][0]["version"] == 2533


def test_page_title_equal_lower_or_unversioned_publishes_as_before(tmp_path):
    assert oc_baton_publish._page_title_version("⚙️ ConductorState · v605 · implementation · …") == 605
    assert oc_baton_publish._page_title_version("[ap:SEDD7I] ⚙️ ConductorState · v2540 · active") == 2540
    assert oc_baton_publish._page_title_version("[name: not editable] [ap:SEDD7I] ⚙️ ConductorState · v7") == 7
    assert oc_baton_publish._page_title_version("⚙️ ConductorState · no version") is None
    assert oc_baton_publish._page_title_version("⚙️ ConductorState history · v999") is None
    assert oc_baton_publish._page_title_version("") is None

    db_path = tmp_path / "engine.sqlite3"
    _create_post_7a_db(db_path)
    _seed_program_baton(db_path, "[ap:PEQ001]", state_handle="[ap:HPEQ01]", version=605, next_step="equal version")
    _seed_program_baton(db_path, "[ap:PLO001]", state_handle="[ap:HPLO01]", version=605, next_step="lower version")
    _seed_program_baton(db_path, "[ap:PNV001]", state_handle="[ap:HPNV01]", version=605, next_step="no version")

    act_rec = tmp_path / "c7-20261216T130100Z.jsonl"
    fake = FakeWorkflowy(
        page_names={
            "[ap:HPEQ01]": "⚙️ ConductorState · v605 · implementation · equal",
            "[ap:HPLO01]": "[ap:HPLO01] ⚙️ ConductorState · v600 · implementation · lower",
            "[ap:HPNV01]": "⚙️ ConductorState · active without version",
        }
    )
    rc = oc_baton_publish.main(
        ["--apply", "--db", str(db_path), "--activation-record", str(act_rec), "--json"],
        client_factory=lambda: fake,
    )
    assert rc == 0
    edit_handles = [p["node_handle"] for _f, v, p in fake.calls if v == "edit"]
    assert edit_handles == ["[ap:HPEQ01]", "[ap:HPLO01]", "[ap:HPNV01]"]
    assert _table_counts(db_path) == {t: 0 for t in oc_baton_publish.BATON_TABLES}

    summary = _read_jsonl(act_rec)[-1]
    assert summary["published"] == ["[ap:PEQ001]", "[ap:PLO001]", "[ap:PNV001]"]
    assert summary["page_newer_than_row"] == []
    assert summary["failed"] == []
    assert summary["remaining_rows"] == 0

    dump = json.loads(Path(summary["dump_path"]).read_text(encoding="utf-8"))
    by_prog = {p["program"]: p for p in dump["programs"]}
    assert fake.notes["[ap:HPEQ01]"] == by_prog["[ap:PEQ001]"]["render"]
    assert fake.notes["[ap:HPLO01]"] == by_prog["[ap:PLO001]"]["render"]
    assert fake.notes["[ap:HPNV01]"] == by_prog["[ap:PNV001]"]["render"]


def test_page_newer_than_row_rows_changed_since_export_keeps_rows(tmp_path, capsys):
    db_path = tmp_path / "engine.sqlite3"
    _create_post_7a_db(db_path)
    _seed_program_baton(
        db_path,
        "[ap:NCHG01]",
        state_handle="[ap:HNCH01]",
        version=2533,
        next_step="original step",
        items=[{"item_kind": "wait", "item_key": "w1"}],
        add_journal_and_reclaim=True,
        add_rows_and_ledger=True,
    )
    conn = sqlite3.connect(db_path)
    try:
        conn.execute("INSERT INTO prog_bookkeeping_meta(key, value) VALUES ('migrated_at', '1700000000.0')")
        conn.commit()
    finally:
        conn.close()

    def mutate_during_read(_handle: str) -> None:
        c = sqlite3.connect(db_path)
        try:
            c.execute("UPDATE prog_conductor_state SET next_step = 'mutated concurrently' WHERE program = '[ap:NCHG01]'")
            c.commit()
        finally:
            c.close()

    act_rec = tmp_path / "c7-20261216T130200Z.jsonl"
    fake = FakeWorkflowy(
        page_names={"[ap:HNCH01]": "⚙️ ConductorState · v2540 · active"},
        on_read=mutate_during_read,
    )
    rc = oc_baton_publish.main(
        ["--apply", "--db", str(db_path), "--activation-record", str(act_rec)],
        client_factory=lambda: fake,
    )
    assert rc == 1
    out = capsys.readouterr().out
    assert "rows_changed_since_export" in out and "[ap:NCHG01]" in out
    assert [c for c in fake.calls if c[0] == "node" and c[1] in ("edit", "append_note")] == []

    counts = _table_counts(db_path)
    assert all(counts[t] == 1 for t in oc_baton_publish.BATON_TABLES)

    summary = _read_jsonl(act_rec)[-1]
    assert summary["rows_changed_since_export"] == ["[ap:NCHG01]"]
    assert summary["page_newer_than_row"] == []
    assert summary["published"] == []
    assert summary["global_cleanup"] == "kept_pending_programs"
    assert summary["remaining_rows"] == 7


def test_pre_write_page_read_failure_keeps_rows_and_continues_next_program(tmp_path, capsys):
    db_path = tmp_path / "engine.sqlite3"
    _create_post_7a_db(db_path)
    _seed_program_baton(db_path, "[ap:PRD001]", state_handle="[ap:HPRD01]", version=10, next_step="pre-read fails")
    _seed_program_baton(db_path, "[ap:PRD002]", state_handle="[ap:HPRD02]", version=10, next_step="next publishes")
    conn = sqlite3.connect(db_path)
    try:
        conn.execute("INSERT INTO prog_bookkeeping_meta(key, value) VALUES ('migrated_at', '1700000000.0')")
        conn.commit()
    finally:
        conn.close()

    act_rec = tmp_path / "c7-20261216T130300Z.jsonl"
    fake = FakeWorkflowy(
        page_names={"[ap:HPRD02]": "⚙️ ConductorState · v10 · active"},
        fail_read_handles={
            "[ap:HPRD01]": WorkflowyToolError("pre-write read failed", error={"code": "node_not_found"})
        },
    )
    rc = oc_baton_publish.main(
        ["--apply", "--db", str(db_path), "--activation-record", str(act_rec)],
        client_factory=lambda: fake,
    )
    assert rc == 1
    out = capsys.readouterr().out
    assert "page_read_failed" in out and "[ap:PRD001]" in out
    assert "published" in out and "[ap:PRD002]" in out

    # Failed handle: single read, zero retries, zero writes.
    assert [c for c in fake.calls if c[2].get("node_handle") == "[ap:HPRD01]"] == [
        ("node", "read", {"node_handle": "[ap:HPRD01]"})
    ]
    # Next handle: written and published.
    assert [p["node_handle"] for _f, v, p in fake.calls if v == "edit"] == ["[ap:HPRD02]"]

    conn = sqlite3.connect(db_path)
    try:
        remaining = [r[0] for r in conn.execute("SELECT program FROM prog_conductor_state ORDER BY program ASC")]
    finally:
        conn.close()
    assert remaining == ["[ap:PRD001]"]
    assert _table_counts(db_path)["prog_bookkeeping_meta"] == 1

    summary = _read_jsonl(act_rec)[-1]
    assert summary["failed"] == ["[ap:PRD001]"]
    assert summary["published"] == ["[ap:PRD002]"]
    assert summary["page_newer_than_row"] == []
    assert summary["global_cleanup"] == "kept_pending_programs"
    assert summary["remaining_rows"] == 2
    by_prog = {r["program"]: r for r in summary["results"]}
    assert by_prog["[ap:PRD001]"]["status"] == "page_read_failed"
    assert by_prog["[ap:PRD001]"]["error_code"] == "node_not_found"
