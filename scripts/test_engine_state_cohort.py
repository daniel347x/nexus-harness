"""Unit 2 checkpoint 2h tests (U2-P9): one-time C7 cutover command (cohort.py, cutover.py, oc_room CLI).

All tests build private ``tmp_path`` SQLite fixtures from exact pre-C7 schemas and fake Workflowy clients.
Zero live stores, zero sleeps/timers, and zero side channels.
"""
from __future__ import annotations

from datetime import datetime, timezone
import json
from pathlib import Path
import sqlite3
from typing import Any

import pytest

from engine.state import cohort, cutover
from engine.state.cohort import CutoverRefused
from engine.store import SCHEMA_CODE_VERSIONS, Store, StoreError
import oc_baton_publish
from oc_baton_publish import BatonPublishRefused
import oc_room

# ------------------------------------------------------------------------------ exact pre-C7 fixture DDLs

_META_PROGRAM_TRUTH_DDL = """CREATE TABLE IF NOT EXISTS meta_program_truth (
    handle TEXT PRIMARY KEY
        CHECK(substr(handle,1,4)='[ap:' AND substr(handle,-1,1)=']' AND length(handle)>=7),
    core TEXT NOT NULL UNIQUE,
    root_id TEXT NULL UNIQUE,
    kind TEXT NULL CHECK(kind IS NULL OR kind IN ('quick', 'full')),
    sensitivity_class TEXT NOT NULL DEFAULT 'standard'
        CHECK(sensitivity_class IN ('standard', 'company_restricted')),
    job_ap TEXT NULL,
    card_node_uuid TEXT NULL,
    working_notes_uuid TEXT NULL,
    skyview_ap TEXT NULL,
    brief_ap TEXT NULL,
    project_map_ap TEXT NULL,
    source_commit TEXT NULL,
    version INTEGER NOT NULL DEFAULT 1 CHECK(version >= 1),
    updated_at REAL NOT NULL
)"""

_MSG_DDL: tuple[str, ...] = (
    """CREATE TABLE IF NOT EXISTS msg_messages(
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        key TEXT NOT NULL UNIQUE,
        kind TEXT NOT NULL CHECK(kind IN (
            'steer','ask','answer','ruling','notice','wake','note','relay','batch','reminder','offer'
        )),
        sender TEXT NOT NULL,
        sender_session TEXT,
        stamp TEXT,
        authority TEXT NOT NULL CHECK(authority IN ('dan','manager','desk','conductor','worker','system')),
        sender_actor TEXT NOT NULL,
        sender_class TEXT NOT NULL,
        author_kind TEXT NOT NULL,
        policy_kinds TEXT NOT NULL DEFAULT '[]' CHECK(json_valid(policy_kinds)),
        delegation_ap TEXT,
        resume_grant TEXT NOT NULL DEFAULT 'none' CHECK(resume_grant IN ('none','dan_follow_up')),
        follow_up_ap TEXT,
        disposition TEXT CHECK(disposition IS NULL OR disposition IN ('take','decline')),
        recipient TEXT NOT NULL,
        program TEXT,
        "when" TEXT NOT NULL CHECK("when" IN ('now','idle','with_next')),
        not_before REAL,
        body TEXT,
        body_sha TEXT NOT NULL,
        reply_to INTEGER REFERENCES msg_messages(id),
        repeats INTEGER REFERENCES msg_messages(id),
        about TEXT,
        about_rev INTEGER,
        wake_landed INTEGER NOT NULL DEFAULT 0 CHECK(wake_landed IN (0,1)),
        no_redirect INTEGER NOT NULL DEFAULT 0 CHECK(no_redirect IN (0,1)),
        intended_session TEXT,
        intended_leg TEXT,
        state TEXT NOT NULL CHECK(state IN (
            'pending','delivering','uncertain','held','delivered','withdrawn','returned'
        )),
        version INTEGER NOT NULL DEFAULT 1,
        created_at REAL NOT NULL,
        due_at REAL NOT NULL,
        delivered_at REAL,
        settled_at REAL,
        delivered_to TEXT,
        delivered_scope TEXT,
        delivered_tenure INTEGER,
        native_message_id TEXT,
        consumed_state TEXT CHECK(consumed_state IS NULL OR consumed_state IN ('consumed','not_consumed','unknown')),
        consumed_at REAL,
        answered_by INTEGER REFERENCES msg_messages(id),
        answered_at REAL,
        waiting_for TEXT CHECK(waiting_for IS NULL OR waiting_for IN (
            'busy','no_live_holder','unknown_coverage','not_before','resume_failed','invalid','fenced'
        )),
        why TEXT,
        legacy INTEGER NOT NULL DEFAULT 0 CHECK(legacy IN (0,1)),
        delivered_via INTEGER REFERENCES msg_messages(id)
    )""",
    """CREATE TABLE IF NOT EXISTS msg_records(
        message_id INTEGER NOT NULL REFERENCES msg_messages(id),
        role TEXT NOT NULL CHECK(role IN ('steer_record','qa','qa_pointer','asker_pointer')),
        parent_uuid TEXT NOT NULL,
        node_uuid TEXT NOT NULL,
        node_ap TEXT,
        created_at REAL NOT NULL,
        updated_at REAL,
        frozen_at REAL,
        PRIMARY KEY(message_id, role, parent_uuid)
    )""",
    """CREATE TABLE IF NOT EXISTS msg_attempts(
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        message INTEGER NOT NULL REFERENCES msg_messages(id),
        n INTEGER NOT NULL,
        state TEXT NOT NULL CHECK(state IN ('sending','admitted','refused','uncertain','abandoned','resolved')),
        requested_by TEXT NOT NULL,
        worker_boot_id TEXT NOT NULL,
        worker_pid INTEGER NOT NULL,
        worker_start_ticks INTEGER NOT NULL,
        worker_unit TEXT NOT NULL,
        taken_at REAL NOT NULL,
        session TEXT NOT NULL,
        target_leg TEXT,
        tenure INTEGER,
        adapter TEXT NOT NULL CHECK(adapter IN ('claude','opencode','antigravity','inbox')),
        resumed INTEGER NOT NULL DEFAULT 0 CHECK(resumed IN (0,1)),
        native_message_id TEXT NOT NULL,
        body_sha TEXT NOT NULL,
        composed_body TEXT,
        carried_note_ids TEXT NOT NULL DEFAULT '[]' CHECK(json_valid(carried_note_ids)),
        write_started_at REAL,
        next_look_at REAL,
        admitted_at REAL,
        consumed_at REAL,
        unknown_since REAL,
        refusal TEXT,
        evidence TEXT,
        resolved_as TEXT,
        resolved_by TEXT,
        resolved_why TEXT,
        version INTEGER NOT NULL DEFAULT 1,
        message_version INTEGER,
        UNIQUE(message, n)
    )""",
    """CREATE TABLE IF NOT EXISTS msg_handover_obligations(
        message INTEGER PRIMARY KEY REFERENCES msg_messages(id),
        scope TEXT NOT NULL,
        owner_scope TEXT,
        owner_tenure INTEGER,
        owner_session TEXT,
        notice INTEGER REFERENCES msg_messages(id),
        state TEXT NOT NULL CHECK(state IN ('open','resolved')),
        opened_at REAL NOT NULL,
        resolved_at REAL,
        resolved_by TEXT,
        resolution TEXT CHECK(resolution IS NULL OR resolution IN ('consumed','carried','handled','moot')),
        evidence TEXT,
        version INTEGER NOT NULL DEFAULT 1
    )""",
    """CREATE TABLE IF NOT EXISTS msg_counters(
        key TEXT PRIMARY KEY,
        value INTEGER NOT NULL,
        text_value TEXT,
        updated_at REAL NOT NULL
    )""",
)

_BATON_DDL: tuple[str, ...] = (
    """CREATE TABLE IF NOT EXISTS prog_bookkeeping_meta (
        key TEXT PRIMARY KEY CHECK(length(trim(key)) > 0),
        value TEXT NOT NULL
    )""",
    """CREATE TABLE IF NOT EXISTS prog_conductor_state (
        program TEXT PRIMARY KEY CHECK(
            substr(program, 1, 4) = '[ap:' AND substr(program, -1, 1) = ']' AND length(program) >= 6
        ),
        state_handle TEXT NULL,
        last_rendered_sha256 TEXT NULL,
        history_dock_ap TEXT NULL,
        log_head_ap TEXT NULL,
        next_step TEXT NULL,
        next_reads_json TEXT NOT NULL DEFAULT '[]' CHECK(json_valid(next_reads_json)),
        pending_halt_json TEXT NULL CHECK(pending_halt_json IS NULL OR json_valid(pending_halt_json)),
        handoff_active INTEGER NOT NULL DEFAULT 0 CHECK(handoff_active IN (0, 1)),
        handoff_reason TEXT NULL,
        handoff_stopped_at REAL NULL,
        handoff_predecessor_n INTEGER NULL,
        handoff_successor_n INTEGER NULL,
        handoff_chat_notes_json TEXT NOT NULL DEFAULT '[]' CHECK(json_valid(handoff_chat_notes_json)),
        state_extra_json TEXT NOT NULL DEFAULT '{}' CHECK(json_valid(state_extra_json)),
        updated_at REAL NOT NULL,
        version INTEGER NOT NULL DEFAULT 1 CHECK(version >= 1)
    )""",
    """CREATE TABLE IF NOT EXISTS prog_conductor_items (
        program TEXT NOT NULL REFERENCES prog_conductor_state(program) ON DELETE CASCADE,
        item_kind TEXT NOT NULL CHECK(item_kind IN ('in_flight', 'wait', 'scope_entry', 'unreviewed_arrival')),
        item_key TEXT NOT NULL CHECK(length(trim(item_key)) > 0),
        socket_ap TEXT NULL,
        session_id TEXT NULL,
        status TEXT NOT NULL CHECK(status IN ('open', 'settled', 'retired')),
        payload_json TEXT NOT NULL DEFAULT '{}' CHECK(json_valid(payload_json)),
        opened_at REAL NOT NULL,
        settled_at REAL NULL,
        version INTEGER NOT NULL DEFAULT 1 CHECK(version >= 1),
        PRIMARY KEY (program, item_kind, item_key)
    )""",
    """CREATE TABLE IF NOT EXISTS prog_operation_journals (
        journal_key TEXT PRIMARY KEY CHECK(length(trim(journal_key)) > 0),
        program TEXT NOT NULL,
        operation_id TEXT NOT NULL,
        kind TEXT NOT NULL CHECK(kind IN ('step', 'handoff')),
        instruction_ref TEXT NULL,
        input_sha256 TEXT NOT NULL,
        input_bytes INTEGER NOT NULL,
        outcome TEXT NOT NULL CHECK(outcome IN ('in_progress', 'completed', 'failed', 'unknown', 'abandoned')),
        phase2_committed_at REAL NULL,
        phase2_state_version INTEGER NULL,
        receipt_ap TEXT NULL,
        journal_dir TEXT NULL,
        journal_path TEXT NOT NULL,
        summary_json TEXT NOT NULL CHECK(json_valid(summary_json)),
        started_at REAL NOT NULL,
        updated_at REAL NOT NULL,
        finished_at REAL NULL,
        version INTEGER NOT NULL DEFAULT 1
    )""",
    """CREATE TABLE IF NOT EXISTS prog_bookkeeping_reclaim (
        path TEXT PRIMARY KEY CHECK(length(trim(path)) > 0),
        journal_key TEXT NOT NULL,
        kind TEXT NOT NULL CHECK(kind IN ('journal_dir')),
        queued_at REAL NOT NULL
    )""",
    """CREATE TABLE IF NOT EXISTS prog_bookkeeping_rows (
        program TEXT NOT NULL,
        ap TEXT NOT NULL,
        row_kind TEXT NOT NULL,
        status TEXT NOT NULL,
        act_kind TEXT NULL,
        scope_kind TEXT,
        session_role TEXT,
        human_ap TEXT NULL,
        payload_json TEXT NOT NULL DEFAULT '{}' CHECK(json_valid(payload_json)),
        version INTEGER NOT NULL DEFAULT 1,
        updated_at REAL NOT NULL,
        PRIMARY KEY(program, ap)
    )""",
    """CREATE TABLE IF NOT EXISTS prog_ledger_items (
        program TEXT NOT NULL,
        item_id TEXT NOT NULL,
        item_kind TEXT NOT NULL,
        status TEXT NOT NULL,
        ref_ap TEXT NULL,
        payload_json TEXT NOT NULL DEFAULT '{}' CHECK(json_valid(payload_json)),
        version INTEGER NOT NULL DEFAULT 1,
        updated_at REAL NOT NULL,
        PRIMARY KEY(program, item_id)
    )""",
)

_HOST_DDL: tuple[str, ...] = (
    """CREATE TABLE IF NOT EXISTS sessions(
        sid TEXT PRIMARY KEY,
        record TEXT NOT NULL
    )""",
    """CREATE TABLE IF NOT EXISTS receipts(
        sid TEXT,
        mid TEXT,
        body TEXT NOT NULL,
        PRIMARY KEY(sid, mid)
    )""",
    """CREATE TABLE IF NOT EXISTS agy_sessions(
        host_uuid TEXT PRIMARY KEY,
        execution_id TEXT NOT NULL,
        body_json TEXT NOT NULL
    )""",
    """CREATE TABLE IF NOT EXISTS agy_sends(
        host_uuid TEXT NOT NULL,
        message_uuid TEXT NOT NULL,
        generation INTEGER NOT NULL,
        accepted_at REAL NOT NULL,
        status TEXT NOT NULL,
        write_intent INTEGER NOT NULL DEFAULT 0 CHECK(write_intent IN (0,1)),
        original TEXT NOT NULL,
        submitted TEXT NULL,
        body_sha256 TEXT NOT NULL,
        stamp_sender_kind TEXT,
        consumption_step INTEGER,
        consumed INTEGER NOT NULL DEFAULT 0 CHECK(consumed IN (0,1)),
        completed INTEGER NOT NULL DEFAULT 0 CHECK(completed IN (0,1)),
        body_json TEXT NOT NULL CHECK(json_valid(body_json)),
        PRIMARY KEY(host_uuid, message_uuid)
    )""",
)


# ------------------------------------------------------------------------------ fixture builders


def _create_host_db(path: Path) -> Path:
    conn = sqlite3.connect(path)
    try:
        for ddl in _HOST_DDL:
            conn.execute(ddl)
        conn.commit()
    finally:
        conn.close()
    return path


def _add_claude_receipt(host_db: Path, sid: str, mid: str, body: str | dict[str, Any]) -> None:
    raw = body if isinstance(body, str) else json.dumps(body)
    conn = sqlite3.connect(host_db)
    try:
        conn.execute("INSERT INTO receipts(sid, mid, body) VALUES (?, ?, ?)", (sid, mid, raw))
        conn.commit()
    finally:
        conn.close()


def _add_neon_send(
    host_db: Path,
    host_uuid: str,
    message_uuid: str,
    status: str,
    body_json: str | dict[str, Any],
) -> None:
    raw = body_json if isinstance(body_json, str) else json.dumps(body_json)
    conn = sqlite3.connect(host_db)
    try:
        conn.execute(
            "INSERT INTO agy_sends("
            "host_uuid, message_uuid, generation, accepted_at, status, write_intent, "
            "original, submitted, body_sha256, consumed, completed, body_json"
            ") VALUES (?, ?, 1, 1700000000.0, ?, 0, 'hello', 'hello', 'sha', 0, ?, ?)",
            (host_uuid, message_uuid, status, 1 if status == "completed" else 0, raw),
        )
        conn.commit()
    finally:
        conn.close()


def _create_pre_c7_db(
    db_path: Path,
    *,
    with_baton_tables: bool = True,
    with_all_retired_schemas: bool = False,
    with_extra_retired_tables: bool = False,
    pre_v9_schema: bool = False,
) -> Path:
    """Create a realistic pre-C7 engine store on ``tmp_path``."""
    conn = sqlite3.connect(db_path)
    try:
        conn.execute("PRAGMA foreign_keys=ON")
        if pre_v9_schema:
            conn.execute(
                "CREATE TABLE engine_schema(name TEXT PRIMARY KEY, version INTEGER NOT NULL, updated_at REAL NOT NULL)"
            )
            conn.execute("INSERT INTO engine_schema VALUES ('engine', 8, 1700000000.0)")
            conn.execute("INSERT INTO engine_schema VALUES ('meta.records', 3, 1700000000.0)")
            conn.execute("INSERT INTO engine_schema VALUES ('msg', 3, 1700000000.0)")
        else:
            conn.execute(
                "CREATE TABLE engine_schema("
                "name TEXT PRIMARY KEY, version INTEGER NOT NULL, updated_at REAL NOT NULL, "
                "min_writer_version INTEGER NOT NULL DEFAULT 0, "
                "min_reader_version INTEGER NOT NULL DEFAULT 0)"
            )
            conn.execute("INSERT INTO engine_schema VALUES ('engine', 9, 1700000000.0, 0, 0)")
            conn.execute("INSERT INTO engine_schema VALUES ('meta.records', 3, 1700000000.0, 0, 0)")
            conn.execute("INSERT INTO engine_schema VALUES ('msg', 3, 1700000000.0, 0, 0)")

        conn.execute(_META_PROGRAM_TRUTH_DDL)
        for ddl in _MSG_DDL:
            conn.execute(ddl)

        if with_baton_tables:
            for ddl in _BATON_DDL:
                conn.execute(ddl)
            if pre_v9_schema:
                conn.execute("INSERT OR IGNORE INTO engine_schema VALUES ('prog.bookkeeping', 1, 1700000000.0)")
                conn.execute("INSERT OR IGNORE INTO engine_schema VALUES ('prog.rows', 1, 1700000000.0)")
            else:
                conn.execute("INSERT OR IGNORE INTO engine_schema VALUES ('prog.bookkeeping', 1, 1700000000.0, 0, 0)")
                conn.execute("INSERT OR IGNORE INTO engine_schema VALUES ('prog.rows', 1, 1700000000.0, 0, 0)")

        if with_all_retired_schemas:
            for name, (ver, status) in SCHEMA_CODE_VERSIONS.items():
                if status != "retired":
                    continue
                if pre_v9_schema:
                    conn.execute(
                        "INSERT OR IGNORE INTO engine_schema VALUES (?, ?, 1700000000.0)",
                        (name, ver),
                    )
                else:
                    conn.execute(
                        "INSERT OR IGNORE INTO engine_schema VALUES (?, ?, 1700000000.0, 0, 0)",
                        (name, ver),
                    )

        if with_extra_retired_tables:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS dk_decisions(
                    id TEXT PRIMARY KEY,
                    message INTEGER UNIQUE REFERENCES msg_messages(id)
                );
                CREATE TABLE IF NOT EXISTS dk_counters(key TEXT PRIMARY KEY, value INTEGER);
                CREATE TABLE IF NOT EXISTS dk_handover_watermarks(key TEXT PRIMARY KEY, value INTEGER);
                CREATE TABLE IF NOT EXISTS seats_batch_replies(
                    id INTEGER PRIMARY KEY,
                    message_id INTEGER NULL REFERENCES msg_messages(id)
                );
                CREATE TABLE IF NOT EXISTS strand_losses(
                    id INTEGER PRIMARY KEY,
                    message INTEGER REFERENCES msg_messages(id)
                );
                CREATE TABLE IF NOT EXISTS meta_sessions(id TEXT PRIMARY KEY, backend TEXT);
                CREATE TABLE IF NOT EXISTS seats_items(role TEXT, n INTEGER);
                CREATE TABLE IF NOT EXISTS sb_cursor(name TEXT PRIMARY KEY, value TEXT, at REAL NOT NULL);
                CREATE TABLE IF NOT EXISTS relay_meta(key TEXT PRIMARY KEY, value TEXT);
                """
            )
        conn.commit()
    finally:
        conn.close()
    return db_path


def _insert_program_truth(
    db_path: Path,
    handle: str,
    *,
    kind: str | None = "full",
    sensitivity_class: str = "standard",
) -> None:
    core = handle[4:-1]
    conn = sqlite3.connect(db_path)
    try:
        conn.execute(
            "INSERT INTO meta_program_truth("
            "handle, core, root_id, kind, sensitivity_class, job_ap, card_node_uuid, "
            "working_notes_uuid, skyview_ap, brief_ap, project_map_ap, source_commit, version, updated_at"
            ") VALUES (?, ?, ?, ?, ?, '[ap:JOB001]', 'card-uuid', 'notes-uuid', "
            "'[ap:SKY001]', '[ap:BRF001]', '[ap:MAP001]', 'deadbeef', 2, 1700000000.0)",
            (handle, core, f"root-{core}", kind, sensitivity_class),
        )
        conn.commit()
    finally:
        conn.close()


def _insert_msg(
    db_path: Path,
    *,
    msg_id: int,
    key: str,
    kind: str = "steer",
    sender: str = "manager",
    sender_session: str | None = "cc-sender-1",
    recipient: str = "program:[ap:PRG001]",
    when: str = "now",
    not_before: float | None = None,
    body: str | None = "hello body",
    about: str | None = None,
    reply_to: int | None = None,
    repeats: int | None = None,
    answered_by: int | None = None,
    delivered_via: int | None = None,
    state: str = "pending",
    created_at: float = 1700000100.0,
    delivered_at: float | None = None,
    delivered_to: str | None = None,
    native_message_id: str | None = None,
    waiting_for: str | None = None,
    why: str | None = None,
    legacy: int = 0,
) -> None:
    conn = sqlite3.connect(db_path)
    try:
        conn.execute("PRAGMA foreign_keys=ON")
        conn.execute(
            'INSERT INTO msg_messages('
            'id, key, kind, sender, sender_session, authority, sender_actor, sender_class, author_kind, '
            'recipient, "when", not_before, body, body_sha, reply_to, repeats, about, state, '
            'created_at, due_at, delivered_at, delivered_to, native_message_id, '
            'answered_by, waiting_for, why, legacy, delivered_via'
            ") VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (
                msg_id,
                key,
                kind,
                sender,
                sender_session,
                "manager",
                "manager",
                "standing_role",
                "agent_steer",
                recipient,
                when,
                not_before,
                body,
                "sha-placeholder",
                reply_to,
                repeats,
                about,
                state,
                created_at,
                created_at,
                delivered_at,
                delivered_to,
                native_message_id,
                answered_by,
                waiting_for,
                why,
                legacy,
                delivered_via,
            ),
        )
        conn.commit()
    finally:
        conn.close()


def _insert_attempt(db_path: Path, message_id: int, n: int = 1) -> None:
    conn = sqlite3.connect(db_path)
    try:
        conn.execute("PRAGMA foreign_keys=ON")
        conn.execute(
            "INSERT INTO msg_attempts("
            "message, n, state, requested_by, worker_boot_id, worker_pid, worker_start_ticks, "
            "worker_unit, taken_at, session, adapter, native_message_id, body_sha"
            ") VALUES (?, ?, 'uncertain', 'worker', 'boot-1', 1234, 5678, 'unit', 1700000110.0, "
            "'cc-1', 'claude', 'mid-att-1', 'sha-att')",
            (message_id, n),
        )
        conn.commit()
    finally:
        conn.close()


def _seed_baton_program(db_path: Path, program: str, *, state_handle: str = "[ap:ST0001]") -> None:
    conn = sqlite3.connect(db_path)
    try:
        conn.execute("PRAGMA foreign_keys=ON")
        conn.execute(
            "INSERT INTO prog_conductor_state("
            "program, state_handle, next_step, updated_at, version"
            ") VALUES (?, ?, 'finish cutover', 1700000010.0, 2)",
            (program, state_handle),
        )
        conn.execute(
            "INSERT INTO prog_conductor_items("
            "program, item_kind, item_key, status, opened_at, version"
            ") VALUES (?, 'in_flight', 'item-1', 'open', 1700000020.0, 1)",
            (program,),
        )
        conn.execute("INSERT OR IGNORE INTO prog_bookkeeping_meta(key, value) VALUES ('k1', 'v1')")
        conn.execute(
            "INSERT INTO prog_bookkeeping_rows("
            "program, ap, row_kind, status, updated_at"
            ") VALUES (?, '[ap:ROW001]', 'result', 'landed', 1700000030.0)",
            (program,),
        )
        conn.execute(
            "INSERT INTO prog_ledger_items("
            "program, item_id, item_kind, status, updated_at"
            ") VALUES (?, 'L-1', 'obligation', 'open', 1700000040.0)",
            (program,),
        )
        conn.commit()
    finally:
        conn.close()


def _make_boot_file(tmp_path: Path, boot_id: str = "boot-test-uuid-0001") -> Path:
    p = tmp_path / "boot_id"
    p.write_text(f"{boot_id}\n", encoding="utf-8")
    return p


class _FakeWorkflowy:
    """In-memory Workflowy stub supporting node.edit, node.append_note, and read_note for 7b tests."""

    def __init__(self) -> None:
        self.notes: dict[str, str] = {}
        self.calls: list[tuple[str, str, dict[str, Any]]] = []

    async def __aenter__(self) -> "_FakeWorkflowy":
        return self

    async def __aexit__(self, *exc) -> bool:
        return False

    async def call(self, family: str, verb: str, params: dict[str, Any] | None = None) -> str:
        params = dict(params or {})
        self.calls.append((family, verb, params))
        handle = params.get("node_handle", "")
        if family == "node" and verb == "edit":
            self.notes[handle] = params["note"]
            return json.dumps({"success": True})
        if family == "node" and verb == "append_note":
            self.notes[handle] = self.notes.get(handle, "") + params["text"]
            return json.dumps({"success": True})
        raise AssertionError(f"unexpected call: {family}.{verb}")

    async def read_note(self, handle: str) -> tuple[str, str]:
        return (f"ConductorState {handle}", self.notes[handle])


# ------------------------------------------------------------------------------ 19 targeted tests


def test_programs_fields_null_but_id(tmp_path: Path) -> None:
    db_path = _create_pre_c7_db(tmp_path / "engine.sqlite3", with_baton_tables=False)
    host_db = _create_host_db(tmp_path / "host.sqlite3")
    boot_file = _make_boot_file(tmp_path)

    _insert_program_truth(db_path, "[ap:PRG001]", kind="full", sensitivity_class="company_restricted")
    _insert_program_truth(db_path, "[ap:PRG002]", kind="quick", sensitivity_class="standard")
    _insert_program_truth(db_path, "[ap:PRG003]", kind=None, sensitivity_class="standard")

    res = cutover.apply(db_path=db_path, host_db_path=host_db, boot_id_path=boot_file)
    assert res["ok"] is True
    assert res["7c"]["programs_carried"] == 3

    with Store.reader(db_path, raise_on_stale=True) as reader:
        rows = reader.read("SELECT * FROM programs ORDER BY id")
    assert [r["id"] for r in rows] == ["[ap:PRG001]", "[ap:PRG002]", "[ap:PRG003]"]
    other_cols = [col for col in rows[0].keys() if col != "id"]
    assert "export_opt_out" in other_cols
    assert len(other_cols) == 21
    for row in rows:
        for col in other_cols:
            assert row[col] is None, f"programs.{col} must enter NULL at C7, got {row[col]!r}"


def test_retired_rows_returned(tmp_path: Path) -> None:
    db_path = _create_pre_c7_db(tmp_path / "engine.sqlite3", with_baton_tables=False)
    host_db = _create_host_db(tmp_path / "host.sqlite3")
    boot_file = _make_boot_file(tmp_path)

    _insert_msg(db_path, msg_id=1, key="k-idle", kind="steer", when="idle", state="pending")
    _insert_msg(db_path, msg_id=2, key="k-with-next", kind="ask", when="with_next", state="pending")
    _insert_msg(db_path, msg_id=3, key="k-ret-ruling", kind="ruling", when="now", state="pending")
    _insert_msg(db_path, msg_id=4, key="k-ret-note", kind="note", when="now", state="pending")
    _insert_msg(db_path, msg_id=5, key="k-wait-now", kind="steer", when="now", state="pending")
    _insert_msg(db_path, msg_id=6, key="k-wait-at", kind="ask", when="now", not_before=1700009999.5, state="pending")
    _insert_msg(db_path, msg_id=7, key="k-ret-sup", kind="steer", state="returned", why="superseded")
    _insert_msg(db_path, msg_id=8, key="k-wd-drop", kind="steer", state="withdrawn", why="dropped")
    _insert_msg(db_path, msg_id=9, key="k-ret-ret", kind="steer", state="returned", why="retired")
    _insert_msg(db_path, msg_id=10, key="k-ret-none", kind="steer", state="returned", why=None)
    _insert_msg(db_path, msg_id=11, key="k-wd-unmapped", kind="steer", state="withdrawn", why="wait_cleared")

    cutover.apply(db_path=db_path, host_db_path=host_db, boot_id_path=boot_file)

    with Store.reader(db_path, raise_on_stale=True) as reader:
        by_key = {r["key"]: dict(r) for r in reader.read("SELECT * FROM messages")}

    assert (by_key["k-idle"]["state"], by_key["k-idle"]["returned_why"]) == ("returned", "retired")
    assert (by_key["k-with-next"]["state"], by_key["k-with-next"]["returned_why"], by_key["k-with-next"]["delivery"]) == (
        "returned",
        "retired",
        "queue",
    )
    assert (by_key["k-ret-ruling"]["state"], by_key["k-ret-ruling"]["returned_why"]) == ("returned", "retired")
    assert (by_key["k-ret-note"]["state"], by_key["k-ret-note"]["returned_why"]) == ("returned", "retired")
    assert (by_key["k-wait-now"]["state"], by_key["k-wait-now"]["returned_why"], by_key["k-wait-now"]["wake"]) == (
        "waiting",
        None,
        "now",
    )
    assert (by_key["k-wait-at"]["state"], by_key["k-wait-at"]["returned_why"], by_key["k-wait-at"]["wake"]) == (
        "waiting",
        None,
        "at:1700009999.5",
    )
    assert (by_key["k-ret-sup"]["state"], by_key["k-ret-sup"]["returned_why"]) == ("returned", "superseded")
    assert (by_key["k-wd-drop"]["state"], by_key["k-wd-drop"]["returned_why"]) == ("returned", "dropped")
    assert (by_key["k-ret-ret"]["state"], by_key["k-ret-ret"]["returned_why"]) == ("returned", "retired")
    assert (by_key["k-ret-none"]["state"], by_key["k-ret-none"]["returned_why"]) == ("not known", None)
    assert (by_key["k-wd-unmapped"]["state"], by_key["k-wd-unmapped"]["returned_why"]) == ("not known", None)


def test_nonfinal_receipts_not_known(tmp_path: Path) -> None:
    db_path = _create_pre_c7_db(tmp_path / "engine.sqlite3", with_baton_tables=False)
    host_db = _create_host_db(tmp_path / "host.sqlite3")
    boot_file = _make_boot_file(tmp_path)

    nonfinal = ("accepted", "admitted", "possible_write", "failed", "refused")
    mid_num = 1
    for st in nonfinal:
        _add_claude_receipt(host_db, f"c-{st}", f"mc-{st}", {"execution_id": f"cc-c-{st}", "status": st})
        _insert_msg(
            db_path,
            msg_id=mid_num,
            key=f"claude-{st}",
            state="delivered",
            delivered_at=1700000500.0,
            delivered_to=f"cc-c-{st}",
            native_message_id=f"mc-{st}",
        )
        mid_num += 1

        _add_neon_send(host_db, f"n-{st}", f"mn-{st}", st, {"execution_id": f"agy-n-{st}"})
        _insert_msg(
            db_path,
            msg_id=mid_num,
            key=f"neon-{st}",
            state="delivered",
            delivered_at=1700000500.0,
            delivered_to=f"agy-n-{st}",
            native_message_id=f"mn-{st}",
        )
        mid_num += 1

    # Non-JSON Claude receipt body
    _add_claude_receipt(host_db, "c-badjson", "mc-badjson", "not-valid-json{{{")
    _insert_msg(
        db_path,
        msg_id=mid_num,
        key="claude-badjson",
        state="delivered",
        delivered_at=1700000500.0,
        delivered_to="cc-c-badjson",
        native_message_id="mc-badjson",
    )
    mid_num += 1

    # Missing receipt, missing delivered_to / native_message_id
    _insert_msg(
        db_path,
        msg_id=mid_num,
        key="missing-receipt",
        state="delivered",
        delivered_at=1700000500.0,
        delivered_to="cc-none",
        native_message_id="mc-none",
    )
    mid_num += 1
    _insert_msg(db_path, msg_id=mid_num, key="uncertain-row", state="uncertain")
    mid_num += 1
    _insert_msg(db_path, msg_id=mid_num, key="held-row", state="held")
    mid_num += 1
    _insert_msg(db_path, msg_id=mid_num, key="delivering-row", state="delivering")
    mid_num += 1
    _insert_msg(db_path, msg_id=mid_num, key="pending-with-attempt", state="pending")
    _insert_attempt(db_path, mid_num)
    mid_num += 1
    _insert_msg(db_path, msg_id=mid_num, key="pending-with-target", state="pending", delivered_to="cc-target")

    cutover.apply(db_path=db_path, host_db_path=host_db, boot_id_path=boot_file)

    with Store.reader(db_path, raise_on_stale=True) as reader:
        rows = reader.read("SELECT key, state, passed_at, returned_why FROM messages")
    assert len(rows) == mid_num
    for row in rows:
        assert row["state"] == "not known", f"{row['key']} should be 'not known', got {row['state']!r}"
        assert row["passed_at"] is None
        assert row["returned_why"] is None


def test_carried_sender_null(tmp_path: Path) -> None:
    db_path = _create_pre_c7_db(tmp_path / "engine.sqlite3", with_baton_tables=False)
    host_db = _create_host_db(tmp_path / "host.sqlite3")
    boot_file = _make_boot_file(tmp_path)

    _add_claude_receipt(host_db, "s1", "m1", {"execution_id": "cc-s1", "status": "completed"})
    _insert_msg(
        db_path,
        msg_id=1,
        key="k1",
        sender="session:cc-orig",
        sender_session="cc-orig",
        state="delivered",
        delivered_at=1700000500.0,
        delivered_to="cc-s1",
        native_message_id="m1",
    )
    _insert_msg(db_path, msg_id=2, key="k2", sender="program:[ap:PRG001]", sender_session="agy-orig", state="pending")
    _insert_msg(db_path, msg_id=3, key="k3", sender="desk", sender_session=None, state="returned", why="dropped")

    cutover.apply(db_path=db_path, host_db_path=host_db, boot_id_path=boot_file)

    with Store.reader(db_path, raise_on_stale=True) as reader:
        rows = reader.read("SELECT key, sender FROM messages ORDER BY id")
    assert len(rows) == 3
    assert all(r["sender"] is None for r in rows)


def test_second_run_refused(tmp_path: Path) -> None:
    db_path = _create_pre_c7_db(tmp_path / "engine.sqlite3", with_baton_tables=False)
    host_db = _create_host_db(tmp_path / "host.sqlite3")
    boot_file = _make_boot_file(tmp_path)
    _insert_program_truth(db_path, "[ap:PRG001]")
    _insert_msg(db_path, msg_id=1, key="k1", state="pending")

    first = cutover.apply(db_path=db_path, host_db_path=host_db, boot_id_path=boot_file)
    assert first["ok"] is True

    with pytest.raises(CutoverRefused) as exc_apply:
        cutover.apply(db_path=db_path, host_db_path=host_db, boot_id_path=boot_file)
    assert exc_apply.value.code == "missing_source_table"

    with pytest.raises(CutoverRefused) as exc_7c:
        cutover.apply_7c(db_path=db_path, host_db_path=host_db, boot_id_path=boot_file)
    assert exc_7c.value.code == "missing_source_table"

    with Store.reader(db_path, raise_on_stale=True) as reader:
        assert reader.read("SELECT COUNT(*) FROM programs")[0][0] == 1
        assert reader.read("SELECT COUNT(*) FROM messages")[0][0] == 1
        assert reader.read("SELECT COUNT(*) FROM cutover")[0][0] == 1


def test_stages_refuse_out_of_order(tmp_path: Path) -> None:
    db_path = _create_pre_c7_db(tmp_path / "engine.sqlite3", with_baton_tables=True, pre_v9_schema=True)
    host_db = _create_host_db(tmp_path / "host.sqlite3")
    boot_file = _make_boot_file(tmp_path)
    _seed_baton_program(db_path, "[ap:PRG001]")

    # 7b before 7a refuses without raising engine floor or mutating pre-v9 engine_schema
    with pytest.raises(BatonPublishRefused) as exc_7b:
        cutover.apply_7b(
            db_path=db_path,
            activation_record=tmp_path / "act.jsonl",
            backups_dir=tmp_path,
            client_factory=_FakeWorkflowy,
        )
    assert exc_7b.value.code == "cutover_7a_not_done"

    # 7c before 7a refuses without opening writer or adding floor columns
    with pytest.raises(CutoverRefused) as exc_7c:
        cutover.apply_7c(db_path=db_path, host_db_path=host_db, boot_id_path=boot_file)
    assert exc_7c.value.code == "stage_7a_required"

    conn = sqlite3.connect(db_path)
    try:
        cols = {r[1] for r in conn.execute("PRAGMA table_info(engine_schema)").fetchall()}
        assert "min_writer_version" not in cols
        ver = conn.execute("SELECT version FROM engine_schema WHERE name='engine'").fetchone()[0]
        assert ver == 8
    finally:
        conn.close()

    # Non-empty target table after 7a also refuses 7c
    db2 = _create_pre_c7_db(tmp_path / "engine2.sqlite3", with_baton_tables=False)
    cutover.apply_7a(db2)
    with Store.open(db2) as store:
        with store.write("state") as tx:
            tx.execute("INSERT INTO programs(id) VALUES ('[ap:EXISTS]')")
    with pytest.raises(CutoverRefused) as exc_nonempty:
        cutover.apply_7c(db_path=db2, host_db_path=host_db, boot_id_path=boot_file)
    assert exc_nonempty.value.code == "cutover_targets_non_empty"


def test_refuses_while_a_baton_row_remains(tmp_path: Path) -> None:
    db_path = _create_pre_c7_db(tmp_path / "engine.sqlite3", with_baton_tables=True)
    host_db = _create_host_db(tmp_path / "host.sqlite3")
    boot_file = _make_boot_file(tmp_path)
    _insert_program_truth(db_path, "[ap:PRG001]")
    _seed_baton_program(db_path, "[ap:PRG001]")

    cutover.apply_7a(db_path)
    assert cutover.count_remaining_baton_rows(db_path) > 0

    with pytest.raises(CutoverRefused) as exc:
        cutover.apply_7c(db_path=db_path, host_db_path=host_db, boot_id_path=boot_file)
    assert exc.value.code == "baton_rows_remain"

    with Store.reader(db_path, raise_on_stale=True) as reader:
        assert reader.read("SELECT COUNT(*) FROM programs")[0][0] == 0
        assert reader.read("SELECT COUNT(*) FROM cutover")[0][0] == 0
        assert reader.table_exists("meta_program_truth")

    # Also verify apply_7b refuses if a shared handle leaves baton rows behind
    _seed_baton_program(db_path, "[ap:PRG002]", state_handle="[ap:ST0001]")
    with pytest.raises(CutoverRefused) as exc_7b:
        cutover.apply_7b(
            db_path=db_path,
            activation_record=tmp_path / "act.jsonl",
            backups_dir=tmp_path,
            client_factory=_FakeWorkflowy,
        )
    assert exc_7b.value.code == "baton_rows_remain"


def test_drops_in_the_carry_transaction(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    db_path = _create_pre_c7_db(
        tmp_path / "engine.sqlite3",
        with_baton_tables=True,
        with_all_retired_schemas=True,
        with_extra_retired_tables=True,
    )
    host_db = _create_host_db(tmp_path / "host.sqlite3")
    boot_file = _make_boot_file(tmp_path)
    _insert_program_truth(db_path, "[ap:PRG001]")
    _insert_msg(db_path, msg_id=1, key="k1", state="pending")
    cutover.apply_7a(db_path)

    # Simulate failure AFTER carry_cohort writes inside cutover_write() (e.g. bad drop statement):
    # the entire transaction must roll back so neither carry nor drop partially commits.
    real_carry = cohort.carry_cohort

    def _carry_then_fail(tx: Any, **kwargs: Any) -> dict[str, Any]:
        real_carry(tx, **kwargs)
        tx.execute('DROP TABLE "seats_items"')
        raise RuntimeError("injected_mid_7c_failure")

    monkeypatch.setattr(cohort, "carry_cohort", _carry_then_fail)
    with pytest.raises(RuntimeError, match="injected_mid_7c_failure"):
        cutover.apply_7c(db_path=db_path, host_db_path=host_db, boot_id_path=boot_file)

    with Store.reader(db_path, raise_on_stale=True) as reader:
        assert reader.read("SELECT COUNT(*) FROM programs")[0][0] == 0
        assert reader.read("SELECT COUNT(*) FROM messages")[0][0] == 0
        assert reader.read("SELECT COUNT(*) FROM cutover")[0][0] == 0
        assert reader.table_exists("seats_items")
        assert reader.table_exists("meta_program_truth")
        assert reader.table_exists("msg_messages")

    # Restore and prove clean carry + drop commits atomically
    monkeypatch.setattr(cohort, "carry_cohort", real_carry)
    res = cutover.apply_7c(db_path=db_path, host_db_path=host_db, boot_id_path=boot_file)
    assert res["programs_carried"] == 1
    assert res["messages_carried"] == 1
    assert "meta_program_truth" in res["dropped_tables"]
    assert "msg_messages" in res["dropped_tables"]
    assert "seats_items" in res["dropped_tables"]
    with Store.reader(db_path, raise_on_stale=True) as reader:
        assert reader.read("SELECT COUNT(*) FROM programs")[0][0] == 1
        assert reader.read("SELECT COUNT(*) FROM messages")[0][0] == 1
        assert not reader.table_exists("meta_program_truth")
        assert not reader.table_exists("msg_messages")
        assert not reader.table_exists("seats_items")


def test_retired_schema_rows_deleted(tmp_path: Path) -> None:
    db_path = _create_pre_c7_db(
        tmp_path / "engine.sqlite3",
        with_baton_tables=True,
        with_all_retired_schemas=True,
    )
    host_db = _create_host_db(tmp_path / "host.sqlite3")
    boot_file = _make_boot_file(tmp_path)

    expected_retired = {n for n, (_, st) in SCHEMA_CODE_VERSIONS.items() if st == "retired"}
    expected_kept = {n for n, (_, st) in SCHEMA_CODE_VERSIONS.items() if st == "kept"}
    assert len(expected_retired) == 23

    res = cutover.apply(db_path=db_path, host_db_path=host_db, boot_id_path=boot_file)
    assert set(res["7c"]["deleted_schema_rows"]) == expected_retired

    with Store.reader(db_path, raise_on_stale=True) as reader:
        remaining = {r["name"] for r in reader.read("SELECT name FROM engine_schema")}
    assert remaining == expected_kept
    assert remaining.isdisjoint(expected_retired)


def test_no_sessions_carried(tmp_path: Path) -> None:
    db_path = _create_pre_c7_db(
        tmp_path / "engine.sqlite3",
        with_baton_tables=False,
        with_extra_retired_tables=True,
    )
    host_db = _create_host_db(tmp_path / "host.sqlite3")
    boot_file = _make_boot_file(tmp_path)

    conn = sqlite3.connect(db_path)
    try:
        conn.execute("INSERT INTO meta_sessions(id, backend) VALUES ('cc-1', 'claude'), ('ses_1', 'opencode')")
        conn.commit()
    finally:
        conn.close()

    hconn = sqlite3.connect(host_db)
    try:
        hconn.execute("INSERT INTO sessions(sid, record) VALUES ('1', '{}')")
        hconn.execute("INSERT INTO agy_sessions(host_uuid, execution_id, body_json) VALUES ('u1', 'agy-u1', '{}')")
        hconn.commit()
    finally:
        hconn.close()

    res = cutover.apply(db_path=db_path, host_db_path=host_db, boot_id_path=boot_file)
    assert res["7c"]["sessions_carried"] == 0
    with Store.reader(db_path, raise_on_stale=True) as reader:
        assert reader.read("SELECT COUNT(*) FROM sessions")[0][0] == 0


def test_delivered_passed_only_on_completed_receipt(tmp_path: Path) -> None:
    db_path = _create_pre_c7_db(tmp_path / "engine.sqlite3", with_baton_tables=False)
    host_db = _create_host_db(tmp_path / "host.sqlite3")
    boot_file = _make_boot_file(tmp_path)

    # Exact Claude completed receipt (execution_id == delivered_to, mid == native_message_id)
    _add_claude_receipt(host_db, "1111-bare", "m-claude-ok", {"execution_id": "cc-1111-bare", "status": "completed"})
    # Bare sid WITHOUT execution_id in JSON body — must NOT match via prefix stripping
    _add_claude_receipt(host_db, "2222-bare", "m-claude-strip", {"status": "completed"})

    # Exact Neon completed send (body_json.execution_id == delivered_to, message_uuid == native_message_id)
    _add_neon_send(host_db, "3333-bare", "m-neon-ok", "completed", {"execution_id": "agy-3333-bare"})
    # Bare host_uuid WITHOUT execution_id in body_json — must NOT match via prefix stripping
    _add_neon_send(host_db, "4444-bare", "m-neon-strip", "completed", {})

    _insert_msg(
        db_path,
        msg_id=1,
        key="claude-ok",
        state="delivered",
        delivered_at=1700001001.0,
        delivered_to="cc-1111-bare",
        native_message_id="m-claude-ok",
    )
    _insert_msg(
        db_path,
        msg_id=2,
        key="claude-strip",
        state="delivered",
        delivered_at=1700001002.0,
        delivered_to="cc-2222-bare",
        native_message_id="m-claude-strip",
    )
    _insert_msg(
        db_path,
        msg_id=3,
        key="neon-ok",
        state="delivered",
        delivered_at=1700001003.0,
        delivered_to="agy-3333-bare",
        native_message_id="m-neon-ok",
    )
    _insert_msg(
        db_path,
        msg_id=4,
        key="neon-strip",
        state="delivered",
        delivered_at=1700001004.0,
        delivered_to="agy-4444-bare",
        native_message_id="m-neon-strip",
    )

    cutover.apply(db_path=db_path, host_db_path=host_db, boot_id_path=boot_file)

    with Store.reader(db_path, raise_on_stale=True) as reader:
        by_key = {r["key"]: dict(r) for r in reader.read("SELECT * FROM messages")}

    assert by_key["claude-ok"]["state"] == "passed"
    assert by_key["claude-ok"]["passed_to"] == "cc-1111-bare"
    assert by_key["claude-ok"]["native_id"] == "m-claude-ok"
    assert by_key["claude-ok"]["passed_at"] == 1700001001.0

    assert by_key["neon-ok"]["state"] == "passed"
    assert by_key["neon-ok"]["passed_to"] == "agy-3333-bare"
    assert by_key["neon-ok"]["native_id"] == "m-neon-ok"
    assert by_key["neon-ok"]["passed_at"] == 1700001003.0

    assert by_key["claude-strip"]["state"] == "not known"
    assert by_key["claude-strip"]["passed_at"] is None
    assert by_key["neon-strip"]["state"] == "not known"
    assert by_key["neon-strip"]["passed_at"] is None


def test_legacy_and_opencode_delivered_not_known(tmp_path: Path) -> None:
    db_path = _create_pre_c7_db(tmp_path / "engine.sqlite3", with_baton_tables=False)
    host_db = _create_host_db(tmp_path / "host.sqlite3")
    boot_file = _make_boot_file(tmp_path)

    # Matching completed receipts exist for BOTH legacy rows, yet legacy=1 must stay 'not known'.
    _add_claude_receipt(host_db, "leg-c", "mid-leg-c", {"execution_id": "cc-leg-c", "status": "completed"})
    _add_neon_send(host_db, "leg-n", "mid-leg-n", "completed", {"execution_id": "agy-leg-n"})

    _insert_msg(
        db_path,
        msg_id=1,
        key="legacy-claude",
        state="delivered",
        delivered_at=1700002001.0,
        delivered_to="cc-leg-c",
        native_message_id="mid-leg-c",
        legacy=1,
    )
    _insert_msg(
        db_path,
        msg_id=2,
        key="legacy-neon",
        state="delivered",
        delivered_at=1700002002.0,
        delivered_to="agy-leg-n",
        native_message_id="mid-leg-n",
        legacy=1,
    )
    _insert_msg(
        db_path,
        msg_id=3,
        key="opencode-delivered",
        state="delivered",
        delivered_at=1700002003.0,
        delivered_to="ses_opencode_abc",
        native_message_id="oc-msg-1",
        legacy=0,
    )

    cutover.apply(db_path=db_path, host_db_path=host_db, boot_id_path=boot_file)

    with Store.reader(db_path, raise_on_stale=True) as reader:
        by_key = {r["key"]: dict(r) for r in reader.read("SELECT * FROM messages")}
    for key in ("legacy-claude", "legacy-neon", "opencode-delivered"):
        assert by_key[key]["state"] == "not known"
        assert by_key[key]["passed_at"] is None


def test_unreadable_source_refuses(tmp_path: Path) -> None:
    db_path = _create_pre_c7_db(tmp_path / "engine.sqlite3", with_baton_tables=False)
    boot_file = _make_boot_file(tmp_path)
    _insert_program_truth(db_path, "[ap:PRG001]")
    _insert_msg(db_path, msg_id=1, key="k1", state="pending")
    cutover.apply_7a(db_path)

    # 1. Missing host.sqlite3
    with pytest.raises(CutoverRefused) as exc_missing:
        cutover.apply_7c(db_path=db_path, host_db_path=tmp_path / "missing-host.sqlite3", boot_id_path=boot_file)
    assert exc_missing.value.code == "unreadable_source"

    # 2. Corrupt non-SQLite host.sqlite3
    bad_host = tmp_path / "corrupt-host.sqlite3"
    bad_host.write_bytes(b"not a sqlite file at all")
    with pytest.raises(CutoverRefused) as exc_corrupt:
        cutover.apply_7c(db_path=db_path, host_db_path=bad_host, boot_id_path=boot_file)
    assert exc_corrupt.value.code == "unreadable_source"

    # 3. host.sqlite3 missing agy_sends table
    partial_host = tmp_path / "partial-host.sqlite3"
    conn = sqlite3.connect(partial_host)
    try:
        conn.execute("CREATE TABLE receipts(sid TEXT, mid TEXT, body TEXT NOT NULL, PRIMARY KEY(sid, mid))")
        conn.commit()
    finally:
        conn.close()
    with pytest.raises(CutoverRefused) as exc_partial:
        cutover.apply_7c(db_path=db_path, host_db_path=partial_host, boot_id_path=boot_file)
    assert exc_partial.value.code == "unreadable_source"

    # Nothing was written or dropped across all three refusals
    with Store.reader(db_path, raise_on_stale=True) as reader:
        assert reader.read("SELECT COUNT(*) FROM programs")[0][0] == 0
        assert reader.read("SELECT COUNT(*) FROM messages")[0][0] == 0
        assert reader.read("SELECT COUNT(*) FROM cutover")[0][0] == 0
        assert reader.table_exists("meta_program_truth")
        assert reader.table_exists("msg_messages")

    # 4. Missing engine source table (msg_attempts absent)
    db_missing_src = _create_pre_c7_db(tmp_path / "missing-src.sqlite3", with_baton_tables=False)
    valid_host = _create_host_db(tmp_path / "valid-host.sqlite3")
    cutover.apply_7a(db_missing_src)
    conn = sqlite3.connect(db_missing_src)
    try:
        conn.execute("DROP TABLE msg_attempts")
        conn.commit()
    finally:
        conn.close()
    with pytest.raises(CutoverRefused) as exc_eng_missing:
        cutover.apply_7c(db_path=db_missing_src, host_db_path=valid_host, boot_id_path=boot_file)
    assert exc_eng_missing.value.code == "missing_source_table"


def test_drop_order_children_first(tmp_path: Path) -> None:
    db_path = _create_pre_c7_db(
        tmp_path / "engine.sqlite3",
        with_baton_tables=True,
        with_all_retired_schemas=True,
        with_extra_retired_tables=True,
    )
    host_db = _create_host_db(tmp_path / "host.sqlite3")
    boot_file = _make_boot_file(tmp_path)

    # Populate msg_messages with mutual self-FKs (reply_to, repeats, answered_by, delivered_via)
    _insert_msg(db_path, msg_id=1, key="m1", kind="ask", state="pending")
    _insert_msg(db_path, msg_id=2, key="m2", kind="answer", state="pending", reply_to=1, repeats=1, delivered_via=1)
    conn = sqlite3.connect(db_path)
    try:
        conn.execute("PRAGMA foreign_keys=ON")
        conn.execute("UPDATE msg_messages SET answered_by = 2 WHERE id = 1")
        # Populate every FK child of msg_messages
        conn.execute(
            "INSERT INTO msg_records(message_id, role, parent_uuid, node_uuid, created_at) "
            "VALUES (1, 'qa', 'p-uuid', 'n-uuid', 1700000200.0)"
        )
        conn.execute(
            "INSERT INTO msg_handover_obligations(message, scope, notice, state, opened_at) "
            "VALUES (1, 'program:[ap:PRG001]', 2, 'open', 1700000210.0)"
        )
        conn.execute("INSERT INTO dk_decisions(id, message) VALUES ('D-1', 1)")
        conn.execute("INSERT INTO seats_batch_replies(id, message_id) VALUES (1, 2)")
        conn.execute("INSERT INTO strand_losses(id, message) VALUES (1, 1)")
        conn.commit()
    finally:
        conn.close()
    _insert_attempt(db_path, 1)

    # Run 7a so kept desk tables (including desk_proxy_rounds + desk_proxy_answers) exist, then populate them
    cutover.apply_7a(db_path)
    with Store.open(db_path) as store:
        with store.write("desk") as tx:
            tx.execute(
                "INSERT INTO desk_runs(run_id, state, started_at_ms) VALUES ('run-1', 'running', 1700000000000)"
            )
            tx.execute(
                "INSERT INTO desk_proxy_rounds("
                "round_id, run_id, round_num, question_num, question_text, state, "
                "proxy_session, round_input_uuid, asked_at_ms"
                ") VALUES ('rnd-1', 'run-1', 1, 1, 'q?', 'answered', 'cc-p', 'in-1', 1700000001000)"
            )
            tx.execute(
                "INSERT INTO desk_proxy_answers(round_id, status, answered_at_ms) "
                "VALUES ('rnd-1', 'answered', 1700000002000)"
            )

    res = cutover.apply_7c(db_path=db_path, host_db_path=host_db, boot_id_path=boot_file)
    dropped = res["dropped_tables"]
    # Children dropped strictly before parents
    for child in (
        "msg_attempts",
        "msg_records",
        "msg_handover_obligations",
        "dk_decisions",
        "seats_batch_replies",
        "strand_losses",
    ):
        assert dropped.index(child) < dropped.index("msg_messages")
    assert dropped.index("prog_conductor_items") < dropped.index("prog_conductor_state")
    assert dropped.index("desk_proxy_answers") < dropped.index("desk_proxy_rounds")

    fk_conn = sqlite3.connect(f"{db_path.resolve().as_uri()}?mode=ro", uri=True)
    try:
        assert fk_conn.execute("PRAGMA foreign_key_check").fetchall() == []
    finally:
        fk_conn.close()

    with Store.reader(db_path, raise_on_stale=True) as reader:
        assert [r["run_id"] for r in reader.read("SELECT run_id FROM desk_runs")] == ["run-1"]
        assert not reader.table_exists("msg_messages")
        assert not reader.table_exists("desk_proxy_rounds")
        assert not reader.table_exists("desk_proxy_answers")
        assert not reader.table_exists("desk_deliveries")
        assert not reader.table_exists("relay_meta")


def test_carried_messages_delivery_and_retired_kind_mapping(tmp_path: Path) -> None:
    db_path = _create_pre_c7_db(tmp_path / "engine.sqlite3", with_baton_tables=False)
    host_db = _create_host_db(tmp_path / "host.sqlite3")
    boot_file = _make_boot_file(tmp_path)

    expected = [
        ("steer", "steer", "steer", "waiting", None),
        ("ask", "ask", "queue", "waiting", None),
        ("answer", "answer", "steer", "waiting", None),
        ("notice", "notice", "steer", "waiting", None),
        ("wake", "ring", "steer", "waiting", None),
        ("ruling", "answer", "steer", "returned", "retired"),
        ("note", "notice", "steer", "returned", "retired"),
        ("relay", "notice", "steer", "returned", "retired"),
        ("batch", "notice", "steer", "returned", "retired"),
        ("reminder", "notice", "steer", "returned", "retired"),
        ("offer", "notice", "steer", "returned", "retired"),
    ]
    for idx, (old_kind, _new_kind, _delivery, _st, _why) in enumerate(expected, start=1):
        _insert_msg(db_path, msg_id=idx, key=f"kind-{old_kind}", kind=old_kind, state="pending", when="now")

    res = cutover.apply(db_path=db_path, host_db_path=host_db, boot_id_path=boot_file)
    assert res["7c"]["messages_carried"] == len(expected)

    with Store.reader(db_path, raise_on_stale=True) as reader:
        by_key = {r["key"]: dict(r) for r in reader.read("SELECT * FROM messages")}
    for old_kind, new_kind, delivery, exp_state, exp_why in expected:
        row = by_key[f"kind-{old_kind}"]
        assert row["kind"] == new_kind
        assert row["delivery"] == delivery
        assert row["state"] == exp_state
        assert row["returned_why"] == exp_why

    # Unknown message kind must fail 7c loudly with ZERO writes
    db_bad = tmp_path / "bad_kind.sqlite3"
    conn = sqlite3.connect(db_bad)
    try:
        conn.executescript(
            """
            CREATE TABLE engine_schema(
                name TEXT PRIMARY KEY, version INTEGER NOT NULL, updated_at REAL NOT NULL,
                min_writer_version INTEGER NOT NULL DEFAULT 0, min_reader_version INTEGER NOT NULL DEFAULT 0
            );
            INSERT INTO engine_schema VALUES ('engine', 9, 1.0, 0, 0);
            INSERT INTO engine_schema VALUES ('meta.records', 3, 1.0, 0, 0);
            INSERT INTO engine_schema VALUES ('msg', 3, 1.0, 0, 0);
            CREATE TABLE meta_program_truth(handle TEXT PRIMARY KEY);
            INSERT INTO meta_program_truth VALUES ('[ap:PRG999]');
            CREATE TABLE msg_messages(
                id INTEGER PRIMARY KEY, key TEXT NOT NULL, kind TEXT NOT NULL,
                sender TEXT, sender_session TEXT, recipient TEXT NOT NULL,
                "when" TEXT NOT NULL, not_before REAL, body TEXT, reply_to INTEGER,
                repeats INTEGER, about TEXT, state TEXT NOT NULL, created_at REAL NOT NULL,
                delivered_at REAL, delivered_to TEXT, native_message_id TEXT,
                answered_by INTEGER, waiting_for TEXT, why TEXT, legacy INTEGER NOT NULL DEFAULT 0,
                delivered_via INTEGER
            );
            CREATE TABLE msg_attempts(id INTEGER PRIMARY KEY, message INTEGER NOT NULL);
            INSERT INTO msg_messages(id, key, kind, recipient, "when", state, created_at, legacy)
            VALUES (1, 'k-good', 'steer', 'program:[ap:PRG999]', 'now', 'pending', 1.0, 0),
                   (2, 'k-unknown', 'mystery_kind', 'program:[ap:PRG999]', 'now', 'pending', 2.0, 0);
            """
        )
        conn.commit()
    finally:
        conn.close()

    cutover.apply_7a(db_bad)
    with pytest.raises(CutoverRefused) as exc:
        cutover.apply_7c(db_path=db_bad, host_db_path=host_db, boot_id_path=boot_file)
    assert exc.value.code == "unknown_message_kind"
    assert "mystery_kind" in exc.value.message
    with Store.reader(db_bad, raise_on_stale=True) as reader:
        assert reader.read("SELECT COUNT(*) FROM programs")[0][0] == 0
        assert reader.read("SELECT COUNT(*) FROM messages")[0][0] == 0
        assert reader.read("SELECT COUNT(*) FROM cutover")[0][0] == 0
        assert reader.table_exists("msg_messages")


def test_cutover_row_records_boot_id_and_recorded_at(tmp_path: Path) -> None:
    db_path = _create_pre_c7_db(tmp_path / "engine.sqlite3", with_baton_tables=False)
    host_db = _create_host_db(tmp_path / "host.sqlite3")
    boot_file = _make_boot_file(tmp_path, "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee")

    cutover.apply_7a(db_path)
    res = cutover.apply_7c(db_path=db_path, host_db_path=host_db, boot_id_path=boot_file, now=1765791234.5)
    assert res["boot_id"] == "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee"
    assert res["recorded_at"] == 1765791234.5

    with Store.reader(db_path, raise_on_stale=True) as reader:
        rows = reader.read("SELECT id, boot_id, recorded_at FROM cutover")
    assert len(rows) == 1
    assert tuple(rows[0]) == (1, "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee", 1765791234.5)

    # Unreadable/missing boot_id refuses with zero writes
    db2 = _create_pre_c7_db(tmp_path / "engine2.sqlite3", with_baton_tables=False)
    cutover.apply_7a(db2)
    with pytest.raises(CutoverRefused) as exc:
        cutover.apply_7c(db_path=db2, host_db_path=host_db, boot_id_path=tmp_path / "no_such_boot_id")
    assert exc.value.code == "boot_id_unreadable"
    with Store.reader(db2, raise_on_stale=True) as reader:
        assert reader.read("SELECT COUNT(*) FROM cutover")[0][0] == 0
        assert reader.table_exists("meta_program_truth")


def test_w4e_fixture_tables_dropped_by_schema_rows(tmp_path: Path) -> None:
    db_path = _create_pre_c7_db(tmp_path / "engine.sqlite3", with_baton_tables=False)
    host_db = _create_host_db(tmp_path / "host.sqlite3")
    boot_file = _make_boot_file(tmp_path)

    conn = sqlite3.connect(db_path)
    try:
        conn.executescript(
            """
            CREATE TABLE desk_w4e_idle(id INTEGER PRIMARY KEY, value INTEGER NOT NULL);
            INSERT INTO desk_w4e_idle VALUES (1, 100);
            CREATE TABLE mark_w4e_idle(id INTEGER PRIMARY KEY, value INTEGER NOT NULL);
            INSERT INTO mark_w4e_idle VALUES (1, 200);
            INSERT INTO engine_schema VALUES ('desk.w4e_fixture', 1, 1700000000.0, 0, 0);
            INSERT INTO engine_schema VALUES ('mark.w4e_fixture', 1, 1700000000.0, 0, 0);
            """
        )
        conn.commit()
    finally:
        conn.close()

    res = cutover.apply(db_path=db_path, host_db_path=host_db, boot_id_path=boot_file)
    assert "desk_w4e_idle" in res["7c"]["dropped_tables"]
    assert "mark_w4e_idle" in res["7c"]["dropped_tables"]
    assert "desk.w4e_fixture" in res["7c"]["deleted_schema_rows"]
    assert "mark.w4e_fixture" in res["7c"]["deleted_schema_rows"]

    with Store.reader(db_path, raise_on_stale=True) as reader:
        assert not reader.table_exists("desk_w4e_idle")
        assert not reader.table_exists("mark_w4e_idle")
        schema_names = {r["name"] for r in reader.read("SELECT name FROM engine_schema")}
        assert "desk.w4e_fixture" not in schema_names
        assert "mark.w4e_fixture" not in schema_names


def test_oc_room_cutover_cli_wiring(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    db_path = _create_pre_c7_db(tmp_path / "engine.sqlite3", with_baton_tables=False)
    host_db = _create_host_db(tmp_path / "host.sqlite3")
    _insert_program_truth(db_path, "[ap:CLI001]")
    _insert_msg(db_path, msg_id=1, key="cli-m1", kind="ask", state="pending")

    # Without --apply refuses cleanly with zero mutations
    rc_no_apply = oc_room.main(["cutover", "--db", str(db_path), "--host-db", str(host_db), "--json"])
    out_no_apply = json.loads(capsys.readouterr().out)
    assert rc_no_apply == 5
    assert out_no_apply["ok"] is False
    assert out_no_apply["error"]["code"] == "apply_required"

    # With --apply executes 7a -> skipped 7b -> 7c end-to-end
    rc = oc_room.main(["cutover", "--apply", "--db", str(db_path), "--host-db", str(host_db), "--json"])
    payload = json.loads(capsys.readouterr().out)
    assert rc == 0
    assert payload["ok"] is True
    assert payload["data"]["7b"]["status"] == "skipped_zero_baton_rows"
    assert payload["data"]["7c"]["programs_carried"] == 1
    assert payload["data"]["7c"]["messages_carried"] == 1

    # Second CLI call (plain text) refuses with exit 5 naming missing_source_table
    rc_second = oc_room.main(["cutover", "--apply", "--db", str(db_path), "--host-db", str(host_db)])
    out_second = capsys.readouterr().out
    assert rc_second == 5
    assert "missing_source_table" in out_second


def test_retry_reaches_7c_after_7b_emptied_batons(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """T2DEH-1: 7a+7b empty batons, 7c refuses on bad host.sqlite3; fixing host.sqlite3 and rerunning
    cutover.apply never invokes publish_batons again, completes 7c, and a third run refuses by name."""
    db_path = _create_pre_c7_db(tmp_path / "engine.sqlite3", with_baton_tables=True, with_all_retired_schemas=True)
    _insert_program_truth(db_path, "[ap:PRG001]")
    _insert_msg(db_path, msg_id=1, key="retry-m1", kind="steer", state="pending")
    _seed_baton_program(db_path, "[ap:PRG001]", state_handle="[ap:ST0001]")

    act_record = tmp_path / "activation-record.jsonl"
    backups_dir = tmp_path / "backups"
    backups_dir.mkdir()
    boot_file = _make_boot_file(tmp_path)
    missing_host_db = tmp_path / "host.sqlite3"
    fake_wf = _FakeWorkflowy()
    fixed_now = lambda: datetime(2026, 12, 15, 10, 0, 0, tzinfo=timezone.utc)

    # Run 1: 7a succeeds, 7b publishes and empties all baton rows, 7c refuses on missing host.sqlite3
    with pytest.raises(CutoverRefused) as exc1:
        cutover.apply(
            db_path=db_path,
            host_db_path=missing_host_db,
            activation_record=act_record,
            backups_dir=backups_dir,
            client_factory=lambda: fake_wf,
            now_fn=fixed_now,
            boot_id_path=boot_file,
        )
    assert exc1.value.code == "unreadable_source"
    assert "[ap:ST0001]" in fake_wf.notes
    assert cutover.count_remaining_baton_rows(db_path) == 0
    with Store.reader(db_path, raise_on_stale=True) as reader:
        assert reader.read("SELECT COUNT(*) FROM programs")[0][0] == 0
        assert reader.read("SELECT COUNT(*) FROM messages")[0][0] == 0
        assert reader.table_exists("meta_program_truth")

    # Fix host.sqlite3 and wire a failing spy on oc_baton_publish.publish_batons
    _create_host_db(missing_host_db)
    publish_calls = 0

    async def _fail_if_publish_called(**kwargs: Any) -> dict[str, Any]:
        nonlocal publish_calls
        publish_calls += 1
        raise AssertionError("publish_batons must NOT be called when remaining baton rows == 0")

    monkeypatch.setattr(oc_baton_publish, "publish_batons", _fail_if_publish_called)

    # Run 2: skips publish_batons cleanly and completes 7c
    res2 = cutover.apply(
        db_path=db_path,
        host_db_path=missing_host_db,
        activation_record=act_record,
        backups_dir=backups_dir,
        now_fn=fixed_now,
        boot_id_path=boot_file,
    )
    assert publish_calls == 0
    assert res2["ok"] is True
    assert res2["7b"] == {"status": "skipped_zero_baton_rows", "remaining_baton_rows": 0}
    assert res2["7c"]["programs_carried"] == 1
    assert res2["7c"]["messages_carried"] == 1

    # Run 3: refuses by name (sources dropped) and still never invokes publish_batons
    with pytest.raises(CutoverRefused) as exc3:
        cutover.apply(
            db_path=db_path,
            host_db_path=missing_host_db,
            activation_record=act_record,
            backups_dir=backups_dir,
            now_fn=fixed_now,
            boot_id_path=boot_file,
        )
    assert exc3.value.code == "missing_source_table"
    assert publish_calls == 0
