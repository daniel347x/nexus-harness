"""First-class Antigravity/Neon usage ledger tests (Room + agy_records, zero host.sqlite3 or scalar cache).

Includes locked L355 tests from 16-s16-X4XSGN.md:355:
- test_usage_db_neon_counts_from_planner_and_checkpoint_rows
- test_no_host_db_or_scalar_cache
"""
from __future__ import annotations

import inspect
import json
import os
from pathlib import Path
from typing import Any

import pytest

from engine.room import Room
from engine.state.schema import ensure as ensure_state
from engine.store import Store
import usage_db_neon as ingest
from usage_db_prices import price_calls, seed_prices
from usage_db_sources import classify_sessions, discover_sessions
from usage_db_store import connect, update_session_bounds

NOW = 1_800_000_000.0
PROG = "[ap:AAAAAA]"


def _planner_row(step: int = 1, stamp: float = NOW - 100, **changes: Any) -> dict[str, Any]:
    return {
        "type": "PLANNER_RESPONSE",
        "source": "MODEL",
        "status": "DONE",
        "step_index": step,
        "model": "gemini-4-neon-xhigh",
        "created_at": stamp,
        "input_tokens": 100,
        "cache_read_tokens": 900,
        "output_tokens": 20,
        **changes,
    }


def _checkpoint_row(step: int = 2, stamp: float = NOW - 50, **changes: Any) -> dict[str, Any]:
    return {
        "type": "CHECKPOINT",
        "source": "SYSTEM",
        "status": "DONE",
        "step_index": step,
        "created_at": stamp,
        "input_tokens": 500,
        "cache_read_tokens": 200,
        "output_tokens": 40,
        **changes,
    }


def _make_neon_room(tmp_path: Path, native_path: Path, *, sid: str = "agy-host-1", native: str = "native-1") -> tuple[Store, Room]:
    store = Store.memory()
    ensure_state(store)
    with store.write("state") as tx:
        tx.execute(
            "INSERT INTO programs (id, kind, title, started_at) VALUES (?,?,?,?)",
            (PROG, "full", "Neon program", NOW - 300),
        )
        tx.execute(
            """INSERT INTO sessions
               (id, engine, program, socket, parent, role, holds_seat, covered_seq, close_on_done, model, requested_model, started_at, transcript_path, engine_session_id, row)
               VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (
                sid,
                "antigravity",
                PROG,
                "[ap:BBBBBB]",
                "ses_parent",
                "implementer",
                0,
                0,
                0,
                "gemini-4-neon",
                "gemini-4-neon-xhigh",
                NOW - 200,
                str(native_path),
                native,
                "IMPL.primary",
            ),
        )
    return store, Room.over(store)


def _write_jsonl(path: Path, rows: list[dict[str, Any]]) -> None:
    path.write_text("".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8")


def test_usage_db_neon_counts_from_planner_and_checkpoint_rows(tmp_path: Path) -> None:
    """Neon ingests PLANNER_RESPONSE/MODEL (DONE + ERROR) and CHECKPOINT/SYSTEM (model=None) rows from transcript_full.jsonl."""
    native_path = tmp_path / "transcript_full.jsonl"
    _write_jsonl(
        native_path,
        [
            _planner_row(1, NOW - 100),
            _checkpoint_row(2, NOW - 50),
            _planner_row(3, NOW - 20, status="ERROR", input_tokens=50, cache_read_tokens=10, output_tokens=0),
            _planner_row(4, NOW - 10, status="RUNNING", input_tokens=10, cache_read_tokens=0, output_tokens=0),
        ],
    )
    store, room = _make_neon_room(tmp_path, native_path)
    db = connect(tmp_path / "usage.sqlite")
    try:
        discover_sessions(db, room, until=NOW)
        receipt = ingest.ingest_neon(db, room)
        classify_sessions(db, room)
        update_session_bounds(db)

        assert receipt["status"] == "ok"
        assert receipt["sessions"] == 1
        assert receipt["calls"] == 3  # RUNNING row is skipped
        assert receipt["planner_calls"] == 2
        assert receipt["errored_calls"] == 1
        assert receipt["checkpoint_records"] == 1

        calls = {r["id"]: dict(r) for r in db.execute("SELECT * FROM calls").fetchall()}
        assert set(calls) == {"antigravity:native-1:1", "antigravity:native-1:2", "antigravity:native-1:3"}

        c1 = calls["antigravity:native-1:1"]
        assert c1["model"] == "gemini-4-neon" and c1["thinking_level"] == "xhigh"
        assert c1["call_kind"] == "planner"
        assert c1["input_uncached"] == 100 and c1["cache_read"] == 900 and c1["output"] == 20
        assert c1["cache_write"] == 0 and c1["reasoning"] is None and c1["context_tokens"] == 1000
        assert c1["billing_account"] is None and c1["finish"] == "stop"

        c2 = calls["antigravity:native-1:2"]
        assert c2["model"] is None  # CHECKPOINT keeps null model so pricing never guesses a model
        assert c2["call_kind"] == "checkpoint"
        assert c2["finish"] == "checkpoint"
        assert c2["input_uncached"] == 500 and c2["cache_read"] == 200 and c2["output"] == 40

        c3 = calls["antigravity:native-1:3"]
        assert c3["finish"] == "error" and c3["error_code"] == "native_error"

        sess = dict(db.execute("SELECT * FROM sessions WHERE id='agy-host-1'").fetchone())
        assert sess["program_root"] == PROG and sess["seat_role"] == "implementer"
        assert sess["socket"] == "[ap:BBBBBB]" and sess["parent_session"] == "ses_parent"
        assert sess["backend"] == "antigravity" and sess["native_id"] == "native-1"

        # Pricing applies cleanly to planner rows and leaves null-model checkpoint unpriced.
        seed_prices(db, catalog={})
        price_calls(db)
        assert db.execute("SELECT api_proxy_usd FROM calls WHERE id='antigravity:native-1:2'").fetchone()[0] is None
        assert db.execute("SELECT api_proxy_usd FROM calls WHERE id='antigravity:native-1:1'").fetchone()[0] == pytest.approx(
            (100 * 3 + 900 * 0.15 + 20 * 15) / 1_000_000
        )
    finally:
        db.close()
        store.close()


def test_no_host_db_or_scalar_cache() -> None:
    """usage_db_neon drops oc_usage_neon, HOST_DB, host.sqlite3, and neon-native-scalars caches."""
    src = inspect.getsource(ingest)
    for forbidden in ("oc_usage_neon", "HOST_DB", "host.sqlite3", "neon-native-scalars", "cache_dir"):
        assert forbidden not in src


def test_neon_read_mark_is_incremental_and_replacement_never_rereads_zero(tmp_path: Path) -> None:
    """Repeated builds advance (dev, ino, byte_offset, last_step_index) and replaced files continue strictly after last_step_index."""
    native_path = tmp_path / "transcript_full.jsonl"
    _write_jsonl(native_path, [_planner_row(1, NOW - 100)])
    store, room = _make_neon_room(tmp_path, native_path)
    db = connect(tmp_path / "usage.sqlite")
    try:
        discover_sessions(db, room, until=NOW)
        r1 = ingest.ingest_neon(db, room)
        assert r1["calls"] == 1
        # Quiet second pass reads zero new calls.
        r2 = ingest.ingest_neon(db, room)
        assert r2["calls"] == 0 and r2["changed_calls"] == 0

        # Delete step 1 from calls and atomically replace transcript with steps 1 + 2.
        with db:
            db.execute("DELETE FROM calls WHERE id='antigravity:native-1:1'")
        tmp_new = tmp_path / "transcript_full.jsonl.new"
        _write_jsonl(tmp_new, [_planner_row(1, NOW - 100), _planner_row(2, NOW - 10)])
        os.replace(tmp_new, native_path)

        r3 = ingest.ingest_neon(db, room)
        assert r3["calls"] == 1 and r3["warnings"] == []
        ids = [r[0] for r in db.execute("SELECT id FROM calls").fetchall()]
        assert ids == ["antigravity:native-1:2"]  # step 1 was NOT re-admitted from byte 0
    finally:
        db.close()
        store.close()


def test_neon_missing_transcript_and_invalid_model_report_loudly(tmp_path: Path) -> None:
    """Missing transcript lands in unavailable; unknown model or truncated row lands in errors without advancing marks."""
    native_path = tmp_path / "transcript_full.jsonl"
    store, room = _make_neon_room(tmp_path, native_path)
    db = connect(tmp_path / "usage.sqlite")
    try:
        discover_sessions(db, room, until=NOW)
        r_missing = ingest.ingest_neon(db, room)
        assert r_missing["unavailable"] == ["agy-host-1"]
        assert r_missing["calls"] == 0

        # Unknown model fails loudly into errors with zero writes.
        _write_jsonl(native_path, [_planner_row(1, NOW - 100, model="made-up-model")])
        r_bad = ingest.ingest_neon(db, room)
        assert r_bad["status"] == "partial" and len(r_bad["errors"]) == 1
        assert db.execute("SELECT COUNT(*) FROM calls").fetchone()[0] == 0

        # Truncated flag also fails loudly.
        _write_jsonl(native_path, [_planner_row(1, NOW - 100, truncated=True)])
        r_trunc = ingest.ingest_neon(db, room)
        assert r_trunc["status"] == "partial" and len(r_trunc["errors"]) == 1
    finally:
        db.close()
        store.close()
