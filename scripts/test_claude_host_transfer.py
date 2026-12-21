"""Unit 3 H1 / 3j (U3-P16) real-boundary tests for one-time C7 host-store transfer.

All tests use pytest ``tmp_path`` exclusively, real ``EngineStore`` + locked schemas
(``state``, ``purge``, ``supervision``, ``login``), authentic pin-``28dab6a91`` legacy
``host.sqlite3`` tables, zero fake ``sys.modules``, zero sleeps/polls, and zero live-store contact.
"""
from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
from typing import Any

import pytest

_SCRIPTS = str(Path(__file__).resolve().parent)
if _SCRIPTS not in sys.path:
    sys.path.insert(0, _SCRIPTS)

from claude_headless import adoption, host as host_mod, host_start, transfer
from claude_headless.store import KEPT_TABLES, LEGACY_TABLES, Store as HostStore, private_dir
from engine import state as engine_state
from engine.login import schema as login_schema
from engine.neon_gate import schema as neon_gate_schema
from engine.purge import schema as purge_schema
from engine.state import (
    StateRefused,
    process as proc_mod,
    schema as state_schema,
    sessions as session_writers,
)
from engine.store import Store as EngineStore
from engine.supervision import schema as supervision_schema


def _open_engine(tmp_path: Path, name: str = "engine.sqlite3") -> EngineStore:
    store = EngineStore.open(tmp_path / name, create=True)
    state_schema.ensure(store)
    purge_schema.ensure(store)
    supervision_schema.ensure(store)
    login_schema.ensure(store)
    neon_gate_schema.ensure(store)
    with store.write("neon_gate") as tx:
        tx.execute(
            "INSERT OR IGNORE INTO neon_gate (id, state, set_at, set_by, version) "
            "VALUES (1, 'open', '2026-12-15T00:00:00Z', 'cc-test-seed', 1)"
        )
    return store


def _user_tables(db: sqlite3.Connection) -> set[str]:
    rows = db.execute(
        "SELECT name FROM sqlite_master WHERE type = 'table' AND name NOT LIKE 'sqlite_%'"
    ).fetchall()
    return {str(row[0]) for row in rows}


def _create_legacy_host_db(root: Path, *, all_27: bool = True) -> sqlite3.Connection:
    private_dir(root)
    db_path = root / "host.sqlite3"
    conn = sqlite3.connect(db_path)
    conn.execute(
        """CREATE TABLE IF NOT EXISTS sessions(
            sid TEXT PRIMARY KEY,
            record TEXT NOT NULL,
            first_turn_at REAL,
            prior_generations_json TEXT NOT NULL DEFAULT '[]',
            stdin_closed_generation INTEGER,
            pending_native_requests_json TEXT
        )"""
    )
    conn.execute(
        """CREATE TABLE IF NOT EXISTS stream_ends(
            sid TEXT,
            generation INTEGER,
            stream TEXT,
            end INTEGER NOT NULL,
            PRIMARY KEY(sid, generation, stream)
        )"""
    )
    conn.execute(
        """CREATE TABLE IF NOT EXISTS agy_sessions(
            host_uuid TEXT PRIMARY KEY,
            execution_id TEXT NOT NULL,
            native_session_id TEXT,
            native_tier_name TEXT,
            role TEXT,
            state TEXT NOT NULL,
            owner TEXT,
            model TEXT,
            effort TEXT,
            agent TEXT,
            program TEXT,
            socket TEXT,
            parent TEXT,
            run_dir TEXT,
            forgotten INTEGER NOT NULL DEFAULT 0 CHECK(forgotten IN (0, 1)),
            first_launched_at REAL,
            labels_json TEXT NOT NULL DEFAULT '{}',
            body_json TEXT NOT NULL
        )"""
    )
    conn.execute(
        """CREATE TABLE IF NOT EXISTS agy_sources(
            host_uuid TEXT NOT NULL,
            generation INTEGER NOT NULL,
            native_session_id TEXT,
            path TEXT,
            artifact_root TEXT,
            offset INTEGER NOT NULL DEFAULT 0,
            body_json TEXT NOT NULL DEFAULT '{}',
            PRIMARY KEY(host_uuid, generation)
        )"""
    )
    conn.execute("CREATE TABLE IF NOT EXISTS meta(key TEXT PRIMARY KEY, value TEXT NOT NULL)")
    if all_27:
        already = {"sessions", "stream_ends", "agy_sessions", "agy_sources", "meta"}
        for table in LEGACY_TABLES:
            if table in already:
                continue
            conn.execute(f'CREATE TABLE IF NOT EXISTS "{table}" (k TEXT PRIMARY KEY, v TEXT)')
    conn.commit()
    return conn


def _insert_legacy_claude(
    conn: sqlite3.Connection,
    sid: str,
    record: dict[str, Any],
    *,
    stdout_end: int | None = None,
) -> None:
    conn.execute(
        "INSERT INTO sessions(sid, record) VALUES (?, ?)",
        (sid, json.dumps(record)),
    )
    if stdout_end is not None and isinstance(record.get("generation"), int):
        conn.execute(
            "INSERT INTO stream_ends(sid, generation, stream, end) VALUES (?, ?, 'stdout', ?)",
            (sid, record["generation"], stdout_end),
        )


def _insert_legacy_neon(
    conn: sqlite3.Connection,
    *,
    host_uuid: str,
    execution_id: str | None = None,
    native_session_id: str | None = None,
    role: str | None = "worker",
    state: str = "ready",
    owner: str | None = "owned",
    model: str | None = None,
    effort: str | None = None,
    program: str | None = None,
    socket: str | None = None,
    parent: str | None = None,
    run_dir: str | None = None,
    forgotten: int = 0,
    first_launched_at: float | None = None,
    labels: dict[str, Any] | None = None,
    body: dict[str, Any] | None = None,
) -> None:
    conn.execute(
        """INSERT INTO agy_sessions(
            host_uuid, execution_id, native_session_id, role, state, owner, model, effort,
            program, socket, parent, run_dir, forgotten, first_launched_at, labels_json, body_json
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
        (
            host_uuid,
            execution_id if execution_id is not None else f"agy-{host_uuid}",
            native_session_id,
            role,
            state,
            owner,
            model,
            effort,
            program,
            socket,
            parent,
            run_dir,
            forgotten,
            first_launched_at,
            json.dumps(labels if labels is not None else {}),
            json.dumps(body if body is not None else {}),
        ),
    )


def _fake_os(tmp_path: Path, boot_id: str = "boot-c7") -> tuple[Path, Path]:
    proc = tmp_path / "proc"
    proc.mkdir(exist_ok=True)
    boot_file = tmp_path / "boot_id"
    boot_file.write_text(f"{boot_id}\n", encoding="utf-8")
    return proc, boot_file


def _make_channel_files(gen_dir: Path, stdout_bytes: bytes = b"") -> None:
    gen_dir.mkdir(parents=True, exist_ok=True)
    fifo = gen_dir / "stdin.fifo"
    if not fifo.exists():
        os.mkfifo(fifo)
    (gen_dir / "stdout.bin").write_bytes(stdout_bytes)
    (gen_dir / "stderr.bin").write_bytes(b"")


def _write_claude_birth_snapshot(run_dir: Path, prompt_text: str = "claude prompt") -> None:
    run_dir.mkdir(parents=True, exist_ok=True)
    (run_dir / "prompt.md").write_text(prompt_text, encoding="utf-8")
    (run_dir / "settings.json").write_text("{}", encoding="utf-8")
    (run_dir / "mcp.json").write_text("{}", encoding="utf-8")
    (run_dir / "launch.json").write_text("{}", encoding="utf-8")


def _write_neon_birth_snapshot(run_dir: Path, prompt_text: str = "neon prompt") -> None:
    run_dir.mkdir(parents=True, exist_ok=True)
    (run_dir / "system-prompt.txt").write_text(prompt_text, encoding="utf-8")


def _read_session_map(eng: EngineStore) -> dict[str, dict[str, Any]]:
    rows = eng.read("SELECT * FROM sessions ORDER BY id ASC")
    return {str(r["id"]): dict(r) for r in rows}


def _read_purges_map(eng: EngineStore) -> dict[str, dict[str, Any]]:
    rows = eng.read("SELECT * FROM purges ORDER BY target ASC")
    return {str(r["target"]): dict(r) for r in rows}


def test_rows_from_predecessor_records(tmp_path: Path) -> None:
    """Authentic legacy host.sqlite3 transfers live Claude + live/closed Neon with exact D-3/B2/F1/X6 fidelity."""
    eng = _open_engine(tmp_path)
    root = tmp_path / "host-root"
    proc, boot_file = _fake_os(tmp_path, "boot-c7")

    claude_live_dir = tmp_path / "runs" / "cc-live-1" / "g000002"
    _make_channel_files(claude_live_dir, b"x" * 512)
    claude_cwd = tmp_path / "work-claude"
    claude_cwd.mkdir()

    neon_live_dir = tmp_path / "runs" / "agy-live-1"
    _make_channel_files(neon_live_dir, b"y" * 256)
    neon_cwd = tmp_path / "work-neon"
    neon_cwd.mkdir()

    neon_closed_dir = tmp_path / "runs" / "agy-closed-1"
    neon_closed_dir.mkdir(parents=True)

    conn = _create_legacy_host_db(root, all_27=True)
    try:
        conn.execute("INSERT INTO meta(key, value) VALUES ('store_epoch', 'legacy-7')")

        # Live Claude with full D-3 facts, override row, stream_ends, and legacy actual_model (must NOT copy).
        _insert_legacy_claude(
            conn,
            "11111111-1111-4111-8111-111111111111",
            {
                "execution_id": "cc-11111111-1111-4111-8111-111111111111",
                "role": "Manager",
                "state": "ready",
                "owner": "host",
                "program": "[ap:T9Z3NQ]",
                "socket": "[ap:2PA125]",
                "parent": "cc-parent-0",
                "generation": 2,
                "pid": 900101,
                "process_witness": {"pid": 900101, "start_ticks": "445566", "boot_id": "boot-c7"},
                "actual_model": "claude-opus-4-6",
                "requested_model": "claude-opus-4-6",
                "requested_effort": "high",
                "cwd": str(claude_cwd),
                "run_dir": str(claude_live_dir),
                "first_launched_at": 1700000001.5,
                "labels": {"row": "RESEARCH.explain", "row_by": "override"},
                "context_binding_sha256": "b" * 64,
            },
            stdout_end=512,
        )

        # Live Claude missing cwd/requested_effort/program/stream_ends and non-override row (zero defaults!).
        _insert_legacy_claude(
            conn,
            "22222222-2222-4222-8222-222222222222",
            {
                "execution_id": "cc-22222222-2222-4222-8222-222222222222",
                "role": "worker",
                "state": "initializing",
                "owner": "host",
                "generation": 1,
                "labels": {"row": "RESEARCH.explain", "row_by": "default"},
            },
        )

        # Non-live Claude rows (MUST all be skipped).
        for idx, extra in enumerate(
            [
                {"archived": True, "state": "ready", "owner": "host"},
                {"owner": "gone", "state": "ready"},
                {"close": {"state": "closed"}, "state": "ready", "owner": "host"},
                {"state": "exited", "owner": "host"},
                {"state": "launch_failed", "owner": "host"},
                {"state": "launch_blocked", "owner": "host"},
            ],
            start=1,
        ):
            _insert_legacy_claude(
                conn,
                f"dead000{idx}-0000-4000-8000-00000000000{idx}",
                {"role": "worker", "generation": 1, **extra},
            )

        # Live verified Neon row: canonical antigravity/gemini-4-neon, acp_offsets.stdout (NOT agy_sources.offset!).
        _insert_legacy_neon(
            conn,
            host_uuid="aaaa1111-1111-4111-8111-111111111111",
            native_session_id="conv-live-verified",
            role="conductor",
            state="ready",
            owner="owned",
            model="not-from-top-level",
            effort="xhigh",
            program="[ap:T9Z3NQ]",
            socket="[ap:SOCK01]",
            parent="cc-11111111-1111-4111-8111-111111111111",
            run_dir=str(neon_live_dir),
            forgotten=0,
            first_launched_at=1700000010.25,
            labels={"row": "BUILD.impl", "row_by": "override"},
            body={
                "cwd": str(neon_cwd),
                "generation": 3,
                "pid": 900202,
                "process_witness": {"pid": 900202, "start_ticks": "778899", "boot_id": "boot-c7"},
                "acp_offsets": {"stdout": 256, "stderr": 0},
                "choices": {"verified": True, "applied_model": "gemini-4-neon"},
                "context_binding_hash": "c" * 64,
            },
        )
        conn.execute(
            "INSERT INTO agy_sources(host_uuid, generation, native_session_id, offset) VALUES (?, 3, ?, 99999)",
            ("aaaa1111-1111-4111-8111-111111111111", "conv-live-verified"),
        )

        # Live unverified Neon row with _typed_nulls=['effort'] -> model=None, effort=None.
        _insert_legacy_neon(
            conn,
            host_uuid="bbbb2222-2222-4222-8222-222222222222",
            native_session_id="conv-live-unverified",
            role="helper",
            state="open",
            owner="owned",
            model="gemini-4-neon",
            effort="high",
            labels={"row": "HELPER.sweep", "row_by": "inferred"},
            body={
                "_typed_nulls": ["effort"],
                "generation": 1,
                "choices": {"verified": False, "applied_model": "gemini-4-neon"},
            },
        )

        # Closed Neon row 1 (forgotten=1, explicit closed_at, verified choices ignored -> model=None).
        _insert_legacy_neon(
            conn,
            host_uuid="cccc3333-3333-4333-8333-333333333333",
            native_session_id="conv-closed-forgotten",
            role="worker",
            state="closed",
            owner="gone",
            model="gemini-4-neon",
            effort="medium",
            program="[ap:T9Z3NQ]",
            run_dir=str(neon_closed_dir),
            forgotten=1,
            first_launched_at=1700000020.0,
            body={
                "cwd": str(neon_cwd),
                "generation": 4,
                "pid": 900303,
                "process_witness": {"pid": 900303, "start_ticks": "112233", "boot_id": "boot-c7"},
                "acp_offsets": {"stdout": 4096, "stderr": 0},
                "choices": {"verified": True, "applied_model": "gemini-4-neon"},
                "close": {"state": "closed", "closed_at": 1700000099.5},
            },
        )

        # Closed Neon row 2 (state='ended', no close timestamps, missing cwd/effort).
        _insert_legacy_neon(
            conn,
            host_uuid="dddd4444-4444-4444-8444-444444444444",
            native_session_id="conv-closed-ended",
            role="worker",
            state="ended",
            owner="gone",
            forgotten=0,
            body={"generation": 1},
        )

        conn.commit()
    finally:
        conn.close()

    h = host_mod.Host(
        root=root,
        socket_path=tmp_path / "host.sock",
        engine_store=eng,
        proc=proc,
        boot_id_path=boot_file,
    )
    try:
        summary = h.c7_transfer
        assert summary is not None
        assert summary["claude_inserted"] == 2
        assert summary["claude_existing"] == 0
        assert summary["claude_skipped_closed"] == 6
        assert summary["neon_live_inserted"] == 2
        assert summary["neon_closed_inserted"] == 2
        assert summary["neon_existing"] == 0
        assert summary["neon_total_verified"] == 4
        assert summary["legacy_tables_dropped"] == 27

        # All 27 legacy tables dropped; kept restart tables survive.
        assert h.store.present_legacy_tables() == ()
        assert _user_tables(h.store.db) == set(KEPT_TABLES)

        sessions = _read_session_map(eng)
        assert set(sessions.keys()) == {
            "cc-11111111-1111-4111-8111-111111111111",
            "cc-22222222-2222-4222-8222-222222222222",
            "agy-aaaa1111-1111-4111-8111-111111111111",
            "agy-bbbb2222-2222-4222-8222-222222222222",
            "agy-cccc3333-3333-4333-8333-333333333333",
            "agy-dddd4444-4444-4444-8444-444444444444",
        }

        # Live Claude 1
        c1 = sessions["cc-11111111-1111-4111-8111-111111111111"]
        assert c1["engine"] == "claude"
        assert c1["role"] == "manager"
        assert c1["program"] == "[ap:T9Z3NQ]"
        assert c1["program_kind"] == "program"
        assert c1["socket"] == "[ap:2PA125]"
        assert c1["parent"] == "cc-parent-0"
        assert c1["model"] is None  # never legacy actual_model
        assert c1["binding_sha256"] is None
        assert c1["generation"] == 2
        assert (c1["pid"], c1["pid_start"], c1["boot_id"]) == (900101, 445566, "boot-c7")
        assert c1["run_dir"] == str(claude_live_dir)
        assert c1["spool"] == str(claude_live_dir / "stdout.bin")
        assert c1["read_offset"] == 512
        assert c1["cwd"] == str(claude_cwd)
        assert c1["effort"] == "high"
        assert c1["row"] == "RESEARCH.explain"
        assert c1["started_at"] == 1700000001.5
        # [ap:40QKKD] rev 5 §2.1: live transferred rows record live_state='running', last_activity_at, stop_act_generation=None.
        assert c1["live_state"] == "running"
        assert c1["last_activity_at"] == 1700000001.5
        assert c1["stop_act_generation"] is None
        assert c1["close_requested_at"] is None
        assert c1["close_requested_by"] is None

        # Live Claude 2 (nulls preserved — zero synthetic values)
        c2 = sessions["cc-22222222-2222-4222-8222-222222222222"]
        assert c2["role"] == "worker"
        assert c2["program"] is None
        assert c2["program_kind"] is None
        assert c2["cwd"] is None
        assert c2["effort"] is None
        assert c2["run_dir"] is None
        assert c2["spool"] is None
        assert c2["read_offset"] is None
        assert c2["row"] is None

        # Live verified Neon
        n1 = sessions["agy-aaaa1111-1111-4111-8111-111111111111"]
        assert n1["engine"] == "antigravity"
        assert n1["role"] == "conductor"
        assert n1["engine_session_id"] == "conv-live-verified"
        assert n1["model"] == "antigravity/gemini-4-neon"
        assert n1["binding_sha256"] is None
        assert (n1["pid"], n1["pid_start"], n1["boot_id"]) == (900202, 778899, "boot-c7")
        assert n1["run_dir"] == str(neon_live_dir)
        assert n1["spool"] == str(neon_live_dir / "stdout.bin")
        assert n1["read_offset"] == 256  # from acp_offsets.stdout, NEVER agy_sources.offset=99999
        assert n1["cwd"] == str(neon_cwd)
        assert n1["effort"] == "xhigh"
        assert n1["row"] == "BUILD.impl"
        assert n1["program"] == "[ap:T9Z3NQ]"
        assert n1["program_kind"] == "program"
        # [ap:40QKKD] rev 5 §2.1: live Neon row writes live_state='running', last_activity_at, stop_act_generation=None.
        assert n1["live_state"] == "running"
        assert n1["last_activity_at"] == 1700000010.25
        assert n1["stop_act_generation"] is None
        assert n1["close_requested_at"] is None

        # Live unverified Neon
        n2 = sessions["agy-bbbb2222-2222-4222-8222-222222222222"]
        assert n2["model"] is None  # choices.verified is False; never top-level model
        assert n2["effort"] is None  # respected _typed_nulls
        assert n2["row"] is None  # row_by != 'override'
        assert n2["program_kind"] is None

        # Closed Neon 1 (forgotten=1)
        nc1 = sessions["agy-cccc3333-3333-4333-8333-333333333333"]
        assert nc1["engine"] == "antigravity"
        assert nc1["engine_session_id"] == "conv-closed-forgotten"
        assert nc1["run_dir"] == str(neon_closed_dir)
        assert nc1["cwd"] == str(neon_cwd)
        assert nc1["effort"] == "medium"
        assert nc1["model"] is None  # non-running Neon enters model=None (Desk D-556 pt 3)
        assert nc1["binding_sha256"] is None
        # [ap:40QKKD] rev 5 §2.1/§6.1: closed transferred Neon rows write live_state='stopped', stop_act_generation, last_activity_at.
        assert nc1["live_state"] == "stopped"
        assert nc1["stop_act_generation"] == 4
        assert nc1["last_activity_at"] == 1700000099.5
        assert nc1["close_requested_at"] is None
        assert nc1["close_requested_by"] is None
        assert (nc1["pid"], nc1["pid_start"], nc1["boot_id"], nc1["spool"], nc1["read_offset"]) == (
            None,
            None,
            None,
            None,
            None,
        )

        # Closed Neon 2 (ended)
        nc2 = sessions["agy-dddd4444-4444-4444-8444-444444444444"]
        assert nc2["engine_session_id"] == "conv-closed-ended"
        # [ap:40QKKD] rev 5 §2.1/§6.1: closed transferred Neon rows write live_state='stopped', stop_act_generation, last_activity_at.
        assert nc2["live_state"] == "stopped"
        assert nc2["stop_act_generation"] == 1
        assert nc2["last_activity_at"] is not None
        assert nc2["close_requested_at"] is None
        assert nc2["close_requested_by"] is None
        assert nc2["cwd"] is None
        assert nc2["effort"] is None
        assert (nc2["pid"], nc2["pid_start"], nc2["boot_id"], nc2["spool"], nc2["read_offset"]) == (
            None,
            None,
            None,
            None,
            None,
        )

        # Common zero/null invariants across ALL carried rows.
        for row in sessions.values():
            assert row["binding_sha256"] is None
            assert row["requested_model"] is None
            assert row["requested_ladder"] is None
            assert row["requested_rung"] is None
            assert row["drained_generation"] is None
            assert row["run_scope"] is None
            assert row["transcript_path"] is None
            assert row["started_by_job"] is None
            assert row["prompt_source"] is None
            assert row["seat"] is None
            assert row["seat_number"] is None
            assert row["seat_input"] is None
            assert row["holds_seat"] == 0
            assert row["covered_seq"] == 0
            assert row["close_on_done"] == 0

        # [ap:40QKKD] rev 5 §6.1/§8.1: F2 X6 on_session_close is deleted; transfer enqueues no pending purge rows.
        assert _read_purges_map(eng) == {}

        # Closed Neon rows cleanly skipped by adoption.takeover (never pollute host.warm["uncertain"]).
        assert "agy-cccc3333-3333-4333-8333-333333333333" not in h.warm["uncertain"]
        assert "agy-dddd4444-4444-4444-8444-444444444444" not in h.warm["uncertain"]
    finally:
        h.close_stores()
        eng.close()


def test_rerun_after_partial_rows_keeps_rows(tmp_path: Path) -> None:
    """Crash after engine.sqlite3 commit and before legacy drop reruns insert-only without overwriting newer rows."""
    eng = _open_engine(tmp_path)
    root = tmp_path / "host-root"
    proc, boot_file = _fake_os(tmp_path, "boot-c7")

    conn = _create_legacy_host_db(root, all_27=True)
    try:
        _insert_legacy_claude(
            conn,
            "11111111-aaaa-4111-8111-111111111111",
            {"role": "worker", "state": "ready", "owner": "host", "generation": 1, "requested_effort": "high"},
        )
        _insert_legacy_claude(
            conn,
            "22222222-bbbb-4222-8222-222222222222",
            {"role": "helper", "state": "ready", "owner": "host", "generation": 1, "requested_effort": "medium"},
        )
        _insert_legacy_neon(
            conn,
            host_uuid="33333333-cccc-4333-8333-333333333333",
            native_session_id="conv-rerun-1",
            role="worker",
            state="closed",
            owner="gone",
            forgotten=1,
            body={"generation": 1, "close": {"state": "closed", "closed_at": 1700000100.0}},
        )
        conn.commit()
    finally:
        conn.close()

    # Pre-seed an already-transferred Claude row that has moved on to generation 2 + new binding & model.
    with eng.write("state") as tx:
        tx.execute(
            """INSERT INTO sessions(
                id, engine, role, model, generation, binding_sha256,
                holds_seat, covered_seq, close_on_done, effort
            ) VALUES (?, 'claude', 'worker', 'anthropic/claude-opus-4-6', 2, ?, 0, 0, 0, 'max')""",
            ("cc-11111111-aaaa-4111-8111-111111111111", "f" * 64),
        )

    h = host_mod.Host(
        root=root,
        socket_path=tmp_path / "host.sock",
        engine_store=eng,
        proc=proc,
        boot_id_path=boot_file,
    )
    try:
        summary = h.c7_transfer
        assert summary is not None
        assert summary["claude_inserted"] == 1
        assert summary["claude_existing"] == 1
        assert summary["neon_closed_inserted"] == 1
        assert summary["neon_total_verified"] == 1
        assert h.store.present_legacy_tables() == ()

        sessions = _read_session_map(eng)
        kept = sessions["cc-11111111-aaaa-4111-8111-111111111111"]
        assert kept["generation"] == 2
        assert kept["model"] == "anthropic/claude-opus-4-6"
        assert kept["binding_sha256"] == "f" * 64
        assert kept["effort"] == "max"

        added = sessions["cc-22222222-bbbb-4222-8222-222222222222"]
        assert added["generation"] == 1
        assert added["effort"] == "medium"

        # [ap:40QKKD] rev 5 §2.1/§6.1: closed Neon lands stopped with last_activity_at and no X6 pending purge row.
        closed_neon = sessions["agy-33333333-cccc-4333-8333-333333333333"]
        assert closed_neon["live_state"] == "stopped"
        assert closed_neon["stop_act_generation"] == 1
        assert closed_neon["last_activity_at"] == 1700000100.0
        assert closed_neon["close_requested_at"] is None
        assert _read_purges_map(eng) == {}
    finally:
        h.close_stores()
        eng.close()


def test_drop_is_the_done_fact(tmp_path: Path) -> None:
    """After legacy tables drop, subsequent Host start is an immediate no-op; residual meta-only still drops."""
    eng = _open_engine(tmp_path)
    root = tmp_path / "host-root"
    proc, boot_file = _fake_os(tmp_path, "boot-c7")

    # Case 1: legacy host.sqlite3 with ONLY residual meta table (no sessions/agy_sessions).
    private_dir(root)
    seed = sqlite3.connect(root / "host.sqlite3")
    try:
        seed.execute("CREATE TABLE meta(key TEXT PRIMARY KEY, value TEXT NOT NULL)")
        seed.execute("INSERT INTO meta(key, value) VALUES ('receipt_seq', '42')")
        seed.commit()
    finally:
        seed.close()

    with HostStore(root) as hs:
        assert hs.present_legacy_tables() == ("meta",)

    h1 = host_mod.Host(
        root=root,
        socket_path=tmp_path / "host.sock",
        engine_store=eng,
        proc=proc,
        boot_id_path=boot_file,
    )
    try:
        assert h1.c7_transfer is not None
        assert h1.c7_transfer["legacy_tables_present"] == ["meta"]
        assert h1.c7_transfer["legacy_tables_dropped"] == 27
        assert h1.store.present_legacy_tables() == ()
    finally:
        h1.close_stores()

    # Case 2: second Host start sees zero legacy tables -> c7_transfer is None (done fact).
    h2 = host_mod.Host(
        root=root,
        socket_path=tmp_path / "host.sock",
        engine_store=eng,
        proc=proc,
        boot_id_path=boot_file,
    )
    try:
        assert h2.c7_transfer is None
        assert h2.store.present_legacy_tables() == ()
    finally:
        h2.close_stores()
        eng.close()


def test_neon_count_mismatch_refuses_before_drop(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Corrupt Neon record OR count verification failure rolls back engine.sqlite3 and NEVER drops agy_sessions."""
    eng = _open_engine(tmp_path)
    proc, boot_file = _fake_os(tmp_path, "boot-c7")

    # Subcase A: corrupt body_json in 1 of 2 Neon rows refuses BEFORE any write or drop.
    root_a = tmp_path / "host-a"
    conn_a = _create_legacy_host_db(root_a, all_27=True)
    try:
        _insert_legacy_neon(
            conn_a,
            host_uuid="1111aaaa-1111-4111-8111-111111111111",
            native_session_id="conv-ok",
            role="worker",
            state="closed",
            owner="gone",
            forgotten=1,
            body={"generation": 1},
        )
        conn_a.execute(
            """INSERT INTO agy_sessions(
                host_uuid, execution_id, role, state, owner, forgotten, labels_json, body_json
            ) VALUES ('2222bbbb-2222-4222-8222-222222222222', 'agy-2222bbbb-2222-4222-8222-222222222222',
                      'worker', 'closed', 'gone', 1, '{}', '{not-json')"""
        )
        conn_a.commit()
    finally:
        conn_a.close()

    with pytest.raises(transfer.TransferRefused) as exc_a:
        host_mod.Host(
            root=root_a,
            socket_path=tmp_path / "host-a.sock",
            engine_store=eng,
            proc=proc,
            boot_id_path=boot_file,
        )
    assert exc_a.value.code == "corrupt_legacy_record"
    assert _read_session_map(eng) == {}
    assert _read_purges_map(eng) == {}
    with HostStore(root_a) as hs_a:
        assert len(hs_a.present_legacy_tables()) == 27
        assert hs_a.db.execute("SELECT COUNT(*) FROM agy_sessions").fetchone()[0] == 2

    # Subcase B: post-insert Neon count mismatch refuses neon_transfer_count_mismatch, rolls back engine.sqlite3,
    # and leaves agy_sessions and all 27 legacy tables intact in host.sqlite3.
    root_b = tmp_path / "host-b"
    conn_b = _create_legacy_host_db(root_b, all_27=True)
    try:
        _insert_legacy_neon(
            conn_b,
            host_uuid="3333cccc-3333-4333-8333-333333333333",
            native_session_id="conv-one",
            role="worker",
            state="closed",
            owner="gone",
            forgotten=1,
            body={"generation": 1},
        )
        _insert_legacy_neon(
            conn_b,
            host_uuid="4444dddd-4444-4444-8444-444444444444",
            native_session_id="conv-two",
            role="worker",
            state="ready",
            owner="owned",
            body={"generation": 1},
        )
        conn_b.commit()
    finally:
        conn_b.close()

    monkeypatch.setattr(transfer, "_count_sessions_present", lambda tx, ids: len(ids) - 1)
    with pytest.raises(transfer.TransferRefused) as exc_b:
        host_mod.Host(
            root=root_b,
            socket_path=tmp_path / "host-b.sock",
            engine_store=eng,
            proc=proc,
            boot_id_path=boot_file,
        )
    assert exc_b.value.code == "neon_transfer_count_mismatch"
    assert _read_session_map(eng) == {}
    assert _read_purges_map(eng) == {}
    with HostStore(root_b) as hs_b:
        assert len(hs_b.present_legacy_tables()) == 27
        assert hs_b.db.execute("SELECT COUNT(*) FROM agy_sessions").fetchone()[0] == 2
    eng.close()


def test_role_table_and_start_ticks_parse(tmp_path: Path) -> None:
    """Fixed role map refuses unknown_legacy_role fail-closed; strict base-10 start_ticks is all-or-none."""
    # All declared pin-launcher role words map deterministically.
    for raw_role, expected_role in transfer.LEGACY_ROLE_MAP.items():
        mapped = transfer.map_legacy_claude_row(
            f"role-{raw_role}",
            {"role": raw_role, "state": "ready", "owner": "host", "generation": 1},
        )
        assert mapped is not None
        assert mapped["role"] == expected_role

    # Unmapped or missing role refuses fail-closed BEFORE any write or drop.
    eng = _open_engine(tmp_path)
    proc, boot_file = _fake_os(tmp_path, "boot-c7")
    for idx, bad_role in enumerate(("mystery-role", "", None, 123)):
        root_bad = tmp_path / f"bad-role-{idx}"
        conn = _create_legacy_host_db(root_bad, all_27=True)
        try:
            _insert_legacy_claude(
                conn,
                f"bad0000{idx}-0000-4000-8000-00000000000{idx}",
                {"role": bad_role, "state": "ready", "owner": "host", "generation": 1},
            )
            conn.commit()
        finally:
            conn.close()
        with pytest.raises(transfer.TransferRefused) as exc_info:
            host_mod.Host(
                root=root_bad,
                socket_path=tmp_path / f"bad-role-{idx}.sock",
                engine_store=eng,
                proc=proc,
                boot_id_path=boot_file,
            )
        assert exc_info.value.code == "unknown_legacy_role"
        assert _read_session_map(eng) == {}
        with HostStore(root_bad) as hs:
            assert len(hs.present_legacy_tables()) == 27

    # Valid string and int base-10 start_ticks transfer full I-9 (pid, pid_start, boot_id).
    assert transfer._parse_witness(1234, {"pid": 1234, "start_ticks": "987654", "boot_id": "boot-c7"}) == (
        1234,
        987654,
        "boot-c7",
    )
    assert transfer._parse_witness(1234, {"pid": 1234, "start_ticks": 987654, "boot_id": "boot-c7"}) == (
        1234,
        987654,
        "boot-c7",
    )

    # Every malformed start_ticks / witness produces (None, None, None) — NEVER a partial witness.
    bad_witnesses = [
        (1234, {"pid": 1234, "start_ticks": "abc", "boot_id": "boot-c7"}),
        (1234, {"pid": 1234, "start_ticks": "-5", "boot_id": "boot-c7"}),
        (1234, {"pid": 1234, "start_ticks": "0", "boot_id": "boot-c7"}),
        (1234, {"pid": 1234, "start_ticks": " 12", "boot_id": "boot-c7"}),
        (1234, {"pid": 1234, "start_ticks": "12 ", "boot_id": "boot-c7"}),
        (1234, {"pid": 1234, "start_ticks": "0x10", "boot_id": "boot-c7"}),
        (1234, {"pid": 1234, "start_ticks": "12.5", "boot_id": "boot-c7"}),
        (1234, {"pid": 1234, "start_ticks": "", "boot_id": "boot-c7"}),
        (1234, {"pid": 1234, "start_ticks": None, "boot_id": "boot-c7"}),
        (1234, {"pid": 1234, "start_ticks": True, "boot_id": "boot-c7"}),
        (1234, {"pid": 1234, "start_ticks": 0, "boot_id": "boot-c7"}),
        (1234, {"pid": 1234, "start_ticks": -1, "boot_id": "boot-c7"}),
        (1234, {"pid": 9999, "start_ticks": "123", "boot_id": "boot-c7"}),
        (1234, {"pid": 1234, "start_ticks": "123", "boot_id": " boot-c7"}),
        (1234, {"pid": 1234, "start_ticks": "123", "boot_id": ""}),
        (0, {"pid": 0, "start_ticks": "123", "boot_id": "boot-c7"}),
        (True, {"pid": True, "start_ticks": "123", "boot_id": "boot-c7"}),
        (1234, None),
    ]
    for pid_raw, w_raw in bad_witnesses:
        assert transfer._parse_witness(pid_raw, w_raw) == (None, None, None), (pid_raw, w_raw)

    # Live carried row with spool + invalid start_ticks lands with all-null witness -> adoption marks "uncertain".
    root_u = tmp_path / "host-uncertain"
    uncertain_dir = tmp_path / "runs" / "cc-bad-witness" / "g000001"
    _make_channel_files(uncertain_dir, b"")
    conn_u = _create_legacy_host_db(root_u, all_27=True)
    try:
        _insert_legacy_claude(
            conn_u,
            "55555555-5555-4555-8555-555555555555",
            {
                "role": "worker",
                "state": "ready",
                "owner": "host",
                "generation": 1,
                "pid": 1234,
                "process_witness": {"pid": 1234, "start_ticks": "not-int", "boot_id": "boot-c7"},
                "run_dir": str(uncertain_dir),
            },
        )
        conn_u.commit()
    finally:
        conn_u.close()

    h = host_mod.Host(
        root=root_u,
        socket_path=tmp_path / "host-u.sock",
        engine_store=eng,
        proc=proc,
        boot_id_path=boot_file,
    )
    try:
        row = _read_session_map(eng)["cc-55555555-5555-4555-8555-555555555555"]
        assert (row["pid"], row["pid_start"], row["boot_id"]) == (None, None, None)
        assert row["spool"] == str(uncertain_dir / "stdout.bin")
        assert "cc-55555555-5555-4555-8555-555555555555" in h.warm["uncertain"]
    finally:
        h.close_stores()
        eng.close()


def test_carried_binding_always_null_and_no_unproved_fifo_readback(tmp_path: Path) -> None:
    """Carried Claude & Neon enter binding_sha256=None, input_stream_known=False, read from read_offset, and write 0 bytes to pre-C7 FIFOs."""
    eng = _open_engine(tmp_path)
    root = tmp_path / "host-root"

    claude_dir = tmp_path / "runs" / "cc-live" / "g000001"
    neon_dir = tmp_path / "runs" / "agy-live"
    claude_line1 = json.dumps({"type": "system", "subtype": "init", "model": "claude-opus-4-6"}) + "\n"
    claude_line2 = json.dumps({"type": "assistant", "message": {"usage": {"input_tokens": 10}}}) + "\n"
    neon_line1 = json.dumps({"jsonrpc": "2.0", "id": "init-1", "result": {}}) + "\n"
    neon_line2 = json.dumps({"jsonrpc": "2.0", "method": "session/update", "params": {}}) + "\n"
    _make_channel_files(claude_dir, (claude_line1 + claude_line2).encode("utf-8"))
    _make_channel_files(neon_dir, (neon_line1 + neon_line2).encode("utf-8"))

    # Keep non-blocking read ends open on both FIFOs AND attach real child fds 0/1/2 to stdin.fifo/stdout.bin/stderr.bin
    # so channels.attach verifies live process channel identity via /proc/<pid>/fd/{0,1,2}.
    claude_fifo_rd = os.open(claude_dir / "stdin.fifo", os.O_RDONLY | os.O_NONBLOCK)
    neon_fifo_rd = os.open(neon_dir / "stdin.fifo", os.O_RDONLY | os.O_NONBLOCK)
    c_out_fd = os.open(claude_dir / "stdout.bin", os.O_WRONLY | os.O_APPEND)
    c_err_fd = os.open(claude_dir / "stderr.bin", os.O_WRONLY | os.O_APPEND)
    n_out_fd = os.open(neon_dir / "stdout.bin", os.O_WRONLY | os.O_APPEND)
    n_err_fd = os.open(neon_dir / "stderr.bin", os.O_WRONLY | os.O_APPEND)

    # Spawn two real idle child processes bound to those exact channel fds (child pauses on signal.pause(), never reads fd 0).
    p_claude = subprocess.Popen(
        [sys.executable, "-c", "import signal; signal.pause()"],
        stdin=claude_fifo_rd,
        stdout=c_out_fd,
        stderr=c_err_fd,
    )
    p_neon = subprocess.Popen(
        [sys.executable, "-c", "import signal; signal.pause()"],
        stdin=neon_fifo_rd,
        stdout=n_out_fd,
        stderr=n_err_fd,
    )
    for fd in (c_out_fd, c_err_fd, n_out_fd, n_err_fd):
        os.close(fd)
    try:
        w_claude = proc_mod.capture_witness(p_claude.pid)
        w_neon = proc_mod.capture_witness(p_neon.pid)
        assert w_claude is not None and w_neon is not None

        conn = _create_legacy_host_db(root, all_27=True)
        try:
            _insert_legacy_claude(
                conn,
                "66666666-6666-4666-8666-666666666666",
                {
                    "role": "worker",
                    "state": "ready",
                    "owner": "host",
                    "generation": 1,
                    "pid": w_claude["pid"],
                    "process_witness": {
                        "pid": w_claude["pid"],
                        "start_ticks": str(w_claude["pid_start"]),
                        "boot_id": w_claude["boot_id"],
                    },
                    "run_dir": str(claude_dir),
                    "cwd": str(tmp_path),
                    "requested_effort": "high",
                    "actual_model": "claude-opus-4-6",
                    "context_binding_sha256": "a" * 64,
                },
                stdout_end=len(claude_line1.encode("utf-8")),
            )
            _insert_legacy_neon(
                conn,
                host_uuid="77777777-7777-4777-8777-777777777777",
                native_session_id="conv-live-fifo",
                role="worker",
                state="ready",
                owner="owned",
                effort="xhigh",
                run_dir=str(neon_dir),
                body={
                    "cwd": str(tmp_path),
                    "generation": 1,
                    "pid": w_neon["pid"],
                    "process_witness": {
                        "pid": w_neon["pid"],
                        "start_ticks": str(w_neon["pid_start"]),
                        "boot_id": w_neon["boot_id"],
                    },
                    "acp_offsets": {"stdout": len(neon_line1.encode("utf-8")), "stderr": 0},
                    "choices": {"verified": True, "applied_model": "gemini-4-neon"},
                    "context_binding_hash": "e" * 64,
                },
            )
            conn.commit()
        finally:
            conn.close()

        h = host_mod.Host(
            root=root,
            socket_path=tmp_path / "host.sock",
            engine_store=eng,
        )
        try:
            sessions = _read_session_map(eng)
            c_row = sessions["cc-66666666-6666-4666-8666-666666666666"]
            n_row = sessions["agy-77777777-7777-4777-8777-777777777777"]
            assert c_row["binding_sha256"] is None
            assert n_row["binding_sha256"] is None
            assert c_row["model"] is None
            assert n_row["model"] == "antigravity/gemini-4-neon"
            assert c_row["read_offset"] == len(claude_line1.encode("utf-8"))
            assert n_row["read_offset"] == len(neon_line1.encode("utf-8"))

            assert "cc-66666666-6666-4666-8666-666666666666" in h.warm["input_not_known"]
            assert "agy-77777777-7777-4777-8777-777777777777" in h.warm["input_not_known"]
            assert "cc-66666666-6666-4666-8666-666666666666" not in h.warm["adopted"]
            assert "agy-77777777-7777-4777-8777-777777777777" not in h.warm["adopted"]

            c_sess = h.sessions["66666666-6666-4666-8666-666666666666"]
            n_sess = h.antigravity.sessions["77777777-7777-4777-8777-777777777777"]
            assert c_sess.input_stream_known is False
            assert n_sess.input_stream_known is False
            assert c_sess.process.stdout.offset == len(claude_line1.encode("utf-8"))
            assert n_sess.process.stdout.offset == len(neon_line1.encode("utf-8"))

            async def _exercise_adopted() -> None:
                # Read directly from stdout channels starting at read_offset (never replaying line 1).
                c_chunk = await c_sess.process.stdout.read(4096)
                n_chunk = await n_sess.process.stdout.read(4096)
                assert c_chunk == claude_line2.encode("utf-8")
                assert n_chunk == neon_line2.encode("utf-8")

                # Any control (incl. get_settings) or send on pre-C7 FIFO refuses input_stream_not_known.
                with pytest.raises(host_mod.SendBusy) as ctrl_exc:
                    await c_sess.run_control("get_settings", {})
                assert ctrl_exc.value.code == "input_stream_not_known"

                c_send = await c_sess.send(
                    generation=1,
                    message_id=1,
                    native_id="nat-c1",
                    witness=w_claude,
                    text="hello",
                    delivery="steer",
                )
                assert c_send["status"] == "refused"
                assert c_send["code"] == "input_stream_not_known"

                n_send = await n_sess.send(
                    generation=1,
                    message_id=2,
                    native_id="nat-n1",
                    witness=w_neon,
                    text="hello",
                    delivery="steer",
                )
                assert n_send["status"] == "refused"
                assert n_send["code"] == "input_stream_not_known"

            asyncio.run(_exercise_adopted())

            # ZERO writers opened and ZERO bytes written to either carried pre-C7 stdin FIFO.
            # On POSIX, O_RDONLY|O_NONBLOCK returns b"" (EOF) when no writer holds the FIFO and 0 bytes exist.
            assert c_sess.process.stdin.writer is None
            assert n_sess.process.stdin.writer is None
            assert os.read(claude_fifo_rd, 64) == b""
            assert os.read(neon_fifo_rd, 64) == b""

            c_sess.process.close_readers()
            n_sess.process.close_readers()
        finally:
            h.close_stores()
    finally:
        for fd in (claude_fifo_rd, neon_fifo_rd):
            os.close(fd)
        for p in (p_claude, p_neon):
            p.kill()
            p.wait()
        eng.close()


def test_all_27_predecessor_tables_including_meta_dropped_after(tmp_path: Path) -> None:
    """All 27 LEGACY_TABLES (including meta) are dropped while restart_operations and restart_drained_streams survive."""
    eng = _open_engine(tmp_path)
    root = tmp_path / "host-root"
    proc, boot_file = _fake_os(tmp_path, "boot-c7")

    conn = _create_legacy_host_db(root, all_27=True)
    try:
        conn.execute("INSERT INTO meta(key, value) VALUES ('identity', 'legacy-host')")
        for table in LEGACY_TABLES:
            if table not in ("sessions", "stream_ends", "agy_sessions", "agy_sources", "meta"):
                conn.execute(f'INSERT INTO "{table}" (k, v) VALUES (?, ?)', ("sample", table))
        conn.commit()
    finally:
        conn.close()

    # Initialize kept restart tables and populate rows before Host starts.
    with HostStore(root) as hs:
        assert len(hs.present_legacy_tables()) == 27
        assert set(hs.present_legacy_tables()) == set(LEGACY_TABLES)
        with hs.transaction() as db:
            db.execute(
                """INSERT INTO restart_operations(
                    operation_id, kind, target_commit, phase, old_host_drained, created_at, updated_at
                ) VALUES ('op-c7-start', 'start', '6044711f4', 'starting_new', 0, 1700000000.0, 1700000001.0)"""
            )
            db.execute(
                """INSERT INTO restart_drained_streams(operation_id, session_id, generation)
                   VALUES ('op-c7-start', 'cc-99999999-9999-4999-8999-999999999999', 1)"""
            )

    h = host_mod.Host(
        root=root,
        socket_path=tmp_path / "host.sock",
        engine_store=eng,
        proc=proc,
        boot_id_path=boot_file,
    )
    try:
        assert h.c7_transfer is not None
        assert len(h.c7_transfer["legacy_tables_present"]) == 27
        assert h.c7_transfer["legacy_tables_dropped"] == 27
        assert h.store.present_legacy_tables() == ()
        assert _user_tables(h.store.db) == set(KEPT_TABLES)

        ops = h.store.db.execute("SELECT operation_id, kind, phase FROM restart_operations").fetchall()
        assert [(r["operation_id"], r["kind"], r["phase"]) for r in ops] == [
            ("op-c7-start", "start", "starting_new")
        ]
        streams = h.store.db.execute(
            "SELECT operation_id, session_id, generation FROM restart_drained_streams"
        ).fetchall()
        assert [(r["operation_id"], r["session_id"], r["generation"]) for r in streams] == [
            ("op-c7-start", "cc-99999999-9999-4999-8999-999999999999", 1)
        ]
    finally:
        h.close_stores()
        eng.close()


def test_required_reboot_continuation_after_transfer(tmp_path: Path) -> None:
    """sessions.next_generation refuses on cutover.boot_id and succeeds after reboot reading carried D-3 facts & birth snapshots."""
    eng = _open_engine(tmp_path)
    root = tmp_path / "host-root"
    proc, boot_file = _fake_os(tmp_path, "boot-c7")

    with eng.write("state") as tx:
        tx.execute(
            "INSERT INTO cutover(id, boot_id, recorded_at) VALUES (1, 'boot-c7', 1700000000.0)"
        )

    cwd_c1 = tmp_path / "cwd-c1"
    cwd_c2 = tmp_path / "cwd-c2"
    cwd_n1 = tmp_path / "cwd-n1"
    cwd_n3 = tmp_path / "cwd-n3"
    for d in (cwd_c1, cwd_c2, cwd_n1, cwd_n3):
        d.mkdir()

    run_c1 = tmp_path / "runs" / "c1" / "g000002"
    run_c2 = tmp_path / "runs" / "c2" / "g000001"
    run_n1 = tmp_path / "runs" / "n1"
    run_n2 = tmp_path / "runs" / "n2"
    run_n3 = tmp_path / "runs" / "n3"
    _write_claude_birth_snapshot(run_c1, "manager c1 prompt")
    _write_claude_birth_snapshot(run_c2, "manager c2 prompt")
    _write_neon_birth_snapshot(run_n1, "neon n1 prompt")
    _write_neon_birth_snapshot(run_n2, "neon n2 prompt")
    _write_neon_birth_snapshot(run_n3, "neon n3 prompt")

    conn = _create_legacy_host_db(root, all_27=True)
    try:
        # 1. Witnessed Claude manager on boot-c7
        _insert_legacy_claude(
            conn,
            "10000000-0000-4000-8000-000000000001",
            {
                "role": "Manager",
                "state": "ready",
                "owner": "host",
                "generation": 2,
                "pid": 880001,
                "process_witness": {"pid": 880001, "start_ticks": "555001", "boot_id": "boot-c7"},
                "run_dir": str(run_c1),
                "cwd": str(cwd_c1),
                "requested_effort": "high",
            },
        )
        # 2. Witness-less Claude manager (boot_id=None -> relies on cutover.boot_id)
        _insert_legacy_claude(
            conn,
            "10000000-0000-4000-8000-000000000002",
            {
                "role": "Manager",
                "state": "ready",
                "owner": "host",
                "generation": 1,
                "run_dir": str(run_c2),
                "cwd": str(cwd_c2),
                "requested_effort": "medium",
            },
        )
        # 3. Witnessed live verified Neon worker on boot-c7 (carries model -> resumes without explicit --model!)
        _insert_legacy_neon(
            conn,
            host_uuid="20000000-0000-4000-8000-000000000001",
            native_session_id="conv-reboot-1",
            role="worker",
            state="ready",
            owner="owned",
            effort="xhigh",
            run_dir=str(run_n1),
            body={
                "cwd": str(cwd_n1),
                "generation": 3,
                "pid": 880002,
                "process_witness": {"pid": 880002, "start_ticks": "555002", "boot_id": "boot-c7"},
                "choices": {"verified": True, "applied_model": "gemini-4-neon"},
            },
        )
        # 4. Witness-less Neon worker lacking cwd -> must refuse cwd_not_recorded after reboot.
        _insert_legacy_neon(
            conn,
            host_uuid="20000000-0000-4000-8000-000000000002",
            native_session_id="conv-reboot-2",
            role="worker",
            state="ready",
            owner="owned",
            effort="high",
            run_dir=str(run_n2),
            body={"generation": 1, "choices": {"verified": True, "applied_model": "gemini-4-neon"}},
        )
        # 5. Witness-less Neon worker with cwd but lacking effort -> must refuse effort_not_recorded after reboot.
        _insert_legacy_neon(
            conn,
            host_uuid="20000000-0000-4000-8000-000000000003",
            native_session_id="conv-reboot-3",
            role="worker",
            state="ready",
            owner="owned",
            effort=None,
            run_dir=str(run_n3),
            body={"cwd": str(cwd_n3), "generation": 1, "choices": {"verified": True, "applied_model": "gemini-4-neon"}},
        )
        conn.commit()
    finally:
        conn.close()

    h = host_mod.Host(
        root=root,
        socket_path=tmp_path / "host.sock",
        engine_store=eng,
        proc=proc,
        boot_id_path=boot_file,
    )
    h.close_stores()

    try:
        # On the cutover boot (boot-c7), EVERY carried row refuses generation_end_not_known.
        for sid, gen, req_model in (
            ("cc-10000000-0000-4000-8000-000000000001", 2, "anthropic/claude-opus-4-6"),
            ("cc-10000000-0000-4000-8000-000000000002", 1, "anthropic/claude-opus-4-6"),
            ("agy-20000000-0000-4000-8000-000000000001", 3, None),
            ("agy-20000000-0000-4000-8000-000000000002", 1, None),
        ):
            with pytest.raises(StateRefused) as exc_same:
                with eng.write(engine_state.resume_write_modules()) as tx:
                    session_writers.next_generation(
                        tx,
                        session=sid,
                        expected_generation=gen,
                        boot_id="boot-c7",
                        binding_sha256="1" * 64,
                        requested_model=req_model,
                        current_boot_id="boot-c7",
                    )
            assert exc_same.value.code == "generation_end_not_known", sid

        # After the required WSL reboot (boot-after-reboot != cutover.boot_id):
        # 1. Witnessed Claude manager advances to generation 3 with fresh binding + carried D-3 launch facts.
        with eng.write(engine_state.resume_write_modules()) as tx:
            res_c1 = session_writers.next_generation(
                tx,
                session="cc-10000000-0000-4000-8000-000000000001",
                expected_generation=2,
                boot_id="boot-after-reboot",
                binding_sha256="a" * 64,
                requested_model="anthropic/claude-opus-4-6",
                current_boot_id="boot-after-reboot",
            )
        assert res_c1["generation"] == 3
        assert res_c1["cwd"] == str(cwd_c1)
        assert res_c1["effort"] == "high"
        assert res_c1["run_dir"] == str(run_c1)
        assert (Path(res_c1["run_dir"]) / "prompt.md").read_text(encoding="utf-8") == "manager c1 prompt"

        # 2. Witness-less Claude manager advances to generation 2 via cutover.boot_id != boot-after-reboot.
        with eng.write(engine_state.resume_write_modules()) as tx:
            res_c2 = session_writers.next_generation(
                tx,
                session="cc-10000000-0000-4000-8000-000000000002",
                expected_generation=1,
                boot_id="boot-after-reboot",
                binding_sha256="b" * 64,
                requested_model="anthropic/claude-opus-4-6",
                current_boot_id="boot-after-reboot",
            )
        assert res_c2["generation"] == 2
        assert res_c2["cwd"] == str(cwd_c2)
        assert res_c2["effort"] == "medium"
        assert (Path(res_c2["run_dir"]) / "prompt.md").read_text(encoding="utf-8") == "manager c2 prompt"

        # 3. Witnessed verified Neon worker advances to generation 4 WITHOUT explicit --model (uses carried model!).
        with eng.write(engine_state.resume_write_modules()) as tx:
            res_n1 = session_writers.next_generation(
                tx,
                session="agy-20000000-0000-4000-8000-000000000001",
                expected_generation=3,
                boot_id="boot-after-reboot",
                binding_sha256="c" * 64,
                current_boot_id="boot-after-reboot",
            )
        assert res_n1["generation"] == 4
        assert res_n1["requested_model"] == "antigravity/gemini-4-neon"
        assert res_n1["cwd"] == str(cwd_n1)
        assert res_n1["effort"] == "xhigh"
        assert res_n1["run_dir"] == str(run_n1)
        assert (Path(res_n1["run_dir"]) / "system-prompt.txt").read_text(encoding="utf-8") == "neon n1 prompt"

        # Verify persisted generation + fresh binding_sha256 in engine.sqlite3.
        updated = _read_session_map(eng)
        assert updated["cc-10000000-0000-4000-8000-000000000001"]["binding_sha256"] == "a" * 64
        assert updated["cc-10000000-0000-4000-8000-000000000002"]["binding_sha256"] == "b" * 64
        assert updated["agy-20000000-0000-4000-8000-000000000001"]["binding_sha256"] == "c" * 64

        # 4. Carried row lacking cwd refuses cwd_not_recorded honestly (zero synthetic default).
        with pytest.raises(StateRefused) as exc_cwd:
            with eng.write(engine_state.resume_write_modules()) as tx:
                session_writers.next_generation(
                    tx,
                    session="agy-20000000-0000-4000-8000-000000000002",
                    expected_generation=1,
                    boot_id="boot-after-reboot",
                    binding_sha256="d" * 64,
                    current_boot_id="boot-after-reboot",
                )
        assert exc_cwd.value.code == "cwd_not_recorded"

        # 5. Carried row lacking effort refuses effort_not_recorded honestly (zero synthetic default).
        with pytest.raises(StateRefused) as exc_eff:
            with eng.write(engine_state.resume_write_modules()) as tx:
                session_writers.next_generation(
                    tx,
                    session="agy-20000000-0000-4000-8000-000000000003",
                    expected_generation=1,
                    boot_id="boot-after-reboot",
                    binding_sha256="e" * 64,
                    current_boot_id="boot-after-reboot",
                )
        assert exc_eff.value.code == "effort_not_recorded"
    finally:
        eng.close()


def test_host_start_admission_preserves_legacy_tables_for_host_transfer(tmp_path: Path) -> None:
    """host_start.start_admission initializes restart_operations without dropping legacy tables before Host starts."""
    eng = _open_engine(tmp_path)
    root = tmp_path / "host-root"
    proc, boot_file = _fake_os(tmp_path, "boot-c7")

    conn = _create_legacy_host_db(root, all_27=True)
    try:
        conn.execute("INSERT INTO meta(key, value) VALUES ('store_epoch', 'pre-c7')")
        _insert_legacy_claude(
            conn,
            "88888888-8888-4888-8888-888888888888",
            {"role": "worker", "state": "ready", "owner": "host", "generation": 1, "requested_effort": "high"},
        )
        _insert_legacy_neon(
            conn,
            host_uuid="99999999-9999-4999-8999-999999999999",
            native_session_id="conv-admission",
            role="worker",
            state="closed",
            owner="gone",
            forgotten=1,
            body={"generation": 1},
        )
        conn.commit()
    finally:
        conn.close()

    with host_start.start_admission(root):
        # restart_operations is created AND all 27 legacy tables remain intact for Host.transfer_at_c7().
        with HostStore(root) as hs:
            assert set(KEPT_TABLES).issubset(_user_tables(hs.db))
            assert len(hs.present_legacy_tables()) == 27

        h = host_mod.Host(
            root=root,
            socket_path=tmp_path / "host.sock",
            engine_store=eng,
            proc=proc,
            boot_id_path=boot_file,
        )
        try:
            assert h.c7_transfer is not None
            assert h.c7_transfer["claude_inserted"] == 1
            assert h.c7_transfer["neon_closed_inserted"] == 1
            assert h.c7_transfer["legacy_tables_dropped"] == 27
            assert h.store.present_legacy_tables() == ()
            sessions = _read_session_map(eng)
            assert "cc-88888888-8888-4888-8888-888888888888" in sessions
            assert "agy-99999999-9999-4999-8999-999999999999" in sessions
        finally:
            h.close_stores()
    eng.close()
