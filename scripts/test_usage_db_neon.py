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
    from engine.purge import ensure as ensure_purge
    ensure_purge(store)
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


def _user_row(step: int, stamp: float = NOW - 120, content: str = "prompt", *, source: str = "USER_EXPLICIT") -> dict[str, Any]:
    return {
        "type": "USER_INPUT",
        "source": source,
        "status": "DONE",
        "step_index": step,
        "created_at": stamp,
        "content": content,
    }


def _generic_row(step: int, status: str = "DONE", stamp: float = NOW - 90, content: str = "tool out") -> dict[str, Any]:
    return {
        "type": "GENERIC",
        "source": "MODEL",
        "status": status,
        "step_index": step,
        "created_at": stamp,
        "content": content,
    }


def _append_jsonl(path: Path, rows: list[dict[str, Any]]) -> None:
    with path.open("a", encoding="utf-8") as fh:
        for r in rows:
            fh.write(json.dumps(r) + "\n")


def _mark_tuple(db, sid: str = "agy-host-1") -> tuple[int | None, int | None, int | None, int | None]:
    row = db.execute(
        "SELECT dev, ino, byte_offset, last_step_index FROM ingest_sessions WHERE session_id=?",
        (sid,),
    ).fetchone()
    return (row["dev"], row["ino"], row["byte_offset"], row["last_step_index"])


def _seed_before_mark(
    db,
    native_path: Path,
    *,
    sid: str = "agy-host-1",
    native: str = "native-1",
    byte_offset: int,
    last_step_index: int,
    applied_planner_rows: list[dict[str, Any]],
) -> tuple[int, int]:
    """Seed the exact legal Before four-column mark + already-applied planner calls in isolated SQLite."""
    from usage_db_store import upsert_call, upsert_session

    st = os.stat(native_path)
    with db:
        upsert_session(
            db,
            {
                "id": sid,
                "backend": "antigravity",
                "provider": "antigravity",
                "program_root": PROG,
                "seat_role": "implementer",
                "native_id": native,
                "model": "gemini-4-neon",
            },
        )
        for prow in applied_planner_rows:
            step = prow["step_index"]
            fresh = prow["input_tokens"]
            cached = prow["cache_read_tokens"]
            out = prow["output_tokens"]
            upsert_call(
                db,
                {
                    "id": f"antigravity:{native}:{step}",
                    "session_id": sid,
                    "timestamp": prow["created_at"],
                    "step_index": step,
                    "provider": "antigravity",
                    "model": "gemini-4-neon",
                    "thinking_level": "xhigh",
                    "input_uncached": fresh,
                    "cache_read": cached,
                    "cache_write": 0,
                    "output": out,
                    "reasoning": None,
                    "context_tokens": fresh + cached,
                    "usage_known": 1,
                    "source": "antigravity",
                    "response_id": f"{native}:{step}",
                    "finish": "stop",
                    "error_code": None,
                    "billing_account": None,
                    "billing_evidence": "Native account identity was not recorded",
                    "file_path": str(native_path),
                    "call_kind": "planner",
                    "is_final": 1,
                    "order_closed": 1,
                    "final_reason": "neon_step",
                },
            )
        db.execute(
            """UPDATE ingest_sessions
               SET transcript_path=?, engine_session_id=?, dev=?, ino=?, byte_offset=?, last_step_index=?
               WHERE session_id=?""",
            (str(native_path), native, st.st_dev, st.st_ino, byte_offset, last_step_index, sid),
        )
    return st.st_dev, st.st_ino


def test_usage_db_neon_parallel_batch_mid_batch_eof_then_completion_and_later_planner(tmp_path: Path) -> None:
    """T8: Incremental ingest holds mid-batch EOF, completes batch cleanly, then resumes across trailing generic suffix."""
    import agy_records

    native_path = tmp_path / "transcript_full.jsonl"
    _write_jsonl(
        native_path,
        [
            _user_row(0, NOW - 120),
            _planner_row(1, NOW - 100, input_tokens=100, cache_read_tokens=900, output_tokens=20),
            _generic_row(4, "INVALID", NOW - 95),
        ],
    )
    end_of_step_1 = agy_records.read_transcript(native_path)[1][1]
    store, room = _make_neon_room(tmp_path, native_path)
    db = connect(tmp_path / "usage.sqlite")
    try:
        discover_sessions(db, room, until=NOW)

        # Tick 1: ingests planner 1 and holds before incomplete step 4.
        r1 = ingest.ingest_neon(db, room)
        assert r1["status"] == "ok" and r1["errors"] == [] and r1["warnings"] == []
        assert r1["calls"] == 1
        assert _mark_tuple(db)[2:] == (end_of_step_1, 1)

        # Tick 2: append step 2 (still missing 3) -> 0 calls, mark stays at (end_of_step_1, 1).
        _append_jsonl(native_path, [_generic_row(2, "ERROR", NOW - 90)])
        r2 = ingest.ingest_neon(db, room)
        assert r2["status"] == "ok" and r2["calls"] == 0 and r2["errors"] == [] and r2["warnings"] == []
        assert _mark_tuple(db)[2:] == (end_of_step_1, 1)

        # Tick 3: append step 3 (completes [2, 3, 4]!) -> 0 calls, mark advances to (end_of_step_3, 4).
        _append_jsonl(native_path, [_generic_row(3, "DONE", NOW - 85)])
        end_of_step_3 = native_path.stat().st_size
        r3 = ingest.ingest_neon(db, room)
        assert r3["status"] == "ok" and r3["calls"] == 0 and r3["errors"] == [] and r3["warnings"] == []
        assert _mark_tuple(db)[2:] == (end_of_step_3, 4)

        # Tick 4: append planner 5 -> same-file resume anchor (zero replacement warning!), ingests planner 5.
        _append_jsonl(native_path, [_planner_row(5, NOW - 50, input_tokens=200, cache_read_tokens=800, output_tokens=30)])
        end_of_step_5 = native_path.stat().st_size
        r4 = ingest.ingest_neon(db, room)
        assert r4["status"] == "ok" and r4["calls"] == 1 and r4["errors"] == [] and r4["warnings"] == []
        assert _mark_tuple(db)[2:] == (end_of_step_5, 5)
        ids = {r[0] for r in db.execute("SELECT id FROM calls").fetchall()}
        assert ids == {"antigravity:native-1:1", "antigravity:native-1:5"}
    finally:
        db.close()
        store.close()


def test_usage_db_neon_large_over_64k_trailing_parallel_batch_verifies_without_replacement(tmp_path: Path) -> None:
    """T9: >64 KiB trailing parallel GENERIC/MODEL line resumes same-file without replacement warning or re-read."""
    native_path = tmp_path / "large_batch.jsonl"
    _write_jsonl(
        native_path,
        [
            _user_row(0, NOW - 120),
            _planner_row(1, NOW - 100),
            _generic_row(3, "INVALID", NOW - 95, content="short"),
            _generic_row(2, "ERROR", NOW - 90, content="B" * 85_000),
        ],
    )
    end_of_step_2 = native_path.stat().st_size
    store, room = _make_neon_room(tmp_path, native_path)
    db = connect(tmp_path / "usage.sqlite")
    try:
        discover_sessions(db, room, until=NOW)
        r1 = ingest.ingest_neon(db, room)
        assert r1["status"] == "ok" and r1["calls"] == 1
        assert _mark_tuple(db)[2:] == (end_of_step_2, 3)

        # Delete step 1 from calls to prove Tick 2 does NOT re-read from byte 0.
        with db:
            db.execute("DELETE FROM calls WHERE id='antigravity:native-1:1'")

        _append_jsonl(native_path, [_planner_row(4, NOW - 50, input_tokens=300, cache_read_tokens=700, output_tokens=45)])
        r2 = ingest.ingest_neon(db, room)
        assert r2["status"] == "ok" and r2["errors"] == [] and r2["warnings"] == [] and r2["calls"] == 1
        assert [r[0] for r in db.execute("SELECT id FROM calls").fetchall()] == ["antigravity:native-1:4"]
    finally:
        db.close()
        store.close()


def test_usage_db_neon_replaced_file_unit_boundary_and_corrupt_rejection(tmp_path: Path) -> None:
    """T10: Replaced file validates whole transcript, skips containing unit cleanly, rejects corruption, warns on unmatched."""
    native_path = tmp_path / "replace_unit.jsonl"
    base_rows = [
        _user_row(0, NOW - 120),
        _planner_row(1, NOW - 100),
        _generic_row(3, "INVALID", NOW - 95),
        _generic_row(2, "ERROR", NOW - 90),
    ]
    _write_jsonl(native_path, base_rows)
    store, room = _make_neon_room(tmp_path, native_path)
    db = connect(tmp_path / "usage.sqlite")
    try:
        discover_sessions(db, room, until=NOW)
        r1 = ingest.ingest_neon(db, room)
        assert r1["status"] == "ok" and r1["calls"] == 1
        assert _mark_tuple(db)[3] == 3

        # Delete step 1 from calls to prove no re-read from byte 0 on replacement.
        with db:
            db.execute("DELETE FROM calls WHERE id='antigravity:native-1:1'")

        # Tick 2: atomic replace with completed unit + step 4 -> ONLY step 4 ingested, warnings == [].
        tmp2 = tmp_path / "replace_unit.jsonl.2"
        _write_jsonl(tmp2, [*base_rows, _planner_row(4, NOW - 50)])
        os.replace(tmp2, native_path)
        r2 = ingest.ingest_neon(db, room)
        assert r2["status"] == "ok" and r2["calls"] == 1 and r2["warnings"] == [] and r2["errors"] == []
        assert [r[0] for r in db.execute("SELECT id FROM calls").fetchall()] == ["antigravity:native-1:4"]
        mark_after_2 = _mark_tuple(db)
        assert mark_after_2[3] == 4

        # Tick 3: atomic replace with corrupt missing step 2 -> status == 'partial', step_order_invalid, mark unchanged!
        tmp3 = tmp_path / "replace_unit.jsonl.3"
        _write_jsonl(tmp3, [_user_row(0), _planner_row(1), _generic_row(3, "INVALID"), _planner_row(4)])
        os.replace(tmp3, native_path)
        r3 = ingest.ingest_neon(db, room)
        assert r3["status"] == "partial" and len(r3["errors"]) == 1
        assert "step_order_invalid" in r3["errors"][0]["error"]
        assert _mark_tuple(db) == mark_after_2

        # Tick 4: atomic replace with unrelated steps [10, 11] -> file_replaced_reanchored_at_eof warning, 0 calls.
        tmp4 = tmp_path / "replace_unit.jsonl.4"
        _write_jsonl(tmp4, [_planner_row(10, NOW - 20), _planner_row(11, NOW - 10)])
        os.replace(tmp4, native_path)
        r4 = ingest.ingest_neon(db, room)
        assert r4["status"] == "ok" and r4["calls"] == 0 and r4["errors"] == []
        assert len(r4["warnings"]) == 1
        warn = r4["warnings"][0]
        assert warn["code"] == "file_replaced_reanchored_at_eof"
        assert warn["previous_last_step_index"] == 4
        assert warn["reanchored_step_index"] == 11
        assert warn["byte_offset"] == native_path.stat().st_size
        assert _mark_tuple(db)[2:] == (native_path.stat().st_size, 11)
        assert [r[0] for r in db.execute("SELECT id FROM calls").fetchall()] == ["antigravity:native-1:4"]
    finally:
        db.close()
        store.close()


def test_usage_db_neon_single_ordering_owner_static_guard() -> None:
    """T11: Mechanically enforce deletion of duplicated usage readers/checks and direct agy_records.read_transcript_delta call."""
    import ast

    src = Path(inspect.getsourcefile(ingest)).read_text(encoding="utf-8")
    for forbidden in (
        "step_order_invalid",
        "_verify_step_before_offset",
        "_read_chunk_from",
        "_read_incremental_neon",
        "read_transcript(",
    ):
        assert forbidden not in src, f"usage_db_neon.py must not contain {forbidden!r}"

    tree = ast.parse(src)
    imported_names: set[str] = set()
    direct_delta_calls = 0
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                imported_names.add(alias.name.split(".")[0])
        elif isinstance(node, ast.ImportFrom) and node.module:
            imported_names.add(node.module.split(".")[0])
        elif (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and node.func.attr == "read_transcript_delta"
            and isinstance(node.func.value, ast.Name)
            and node.func.value.id == "agy_records"
        ):
            direct_delta_calls += 1
    assert direct_delta_calls == 1, "ingest_neon must directly call agy_records.read_transcript_delta"
    for removed_import in ("json", "os", "stat"):
        assert removed_import not in imported_names, f"unused import {removed_import!r} should be removed"


def test_old_legal_same_file_mark_enters_native_context_without_reset(tmp_path: Path) -> None:
    """T12: Legal Before mark (end(225), 225) enters native context without reset, holds, closes, and ingests 226/227."""
    import agy_records

    # Part A: Exact real ingest_neon transition starting from seeded legal Before mark (end(225), 225).
    p221 = _planner_row(221, NOW - 200, input_tokens=111, cache_read_tokens=222, output_tokens=33)
    native_path = tmp_path / "old_mark_225.jsonl"
    _write_jsonl(native_path, [p221, _generic_row(224, "INVALID", NOW - 190), _generic_row(225, "INVALID", NOW - 189)])
    end_225 = native_path.stat().st_size

    store, room = _make_neon_room(tmp_path, native_path)
    db = connect(tmp_path / "usage_t12.sqlite")
    try:
        discover_sessions(db, room, until=NOW)
        dev, ino = _seed_before_mark(db, native_path, byte_offset=end_225, last_step_index=225, applied_planner_rows=[p221])
        # Assert exact Before seed before first reader call.
        assert _mark_tuple(db) == (dev, ino, end_225, 225)
        assert [r[0] for r in db.execute("SELECT id FROM calls").fetchall()] == ["antigravity:native-1:221"]

        # Quiet EOF (twice): holds without warning, error, or mark change.
        for _ in range(2):
            rq = ingest.ingest_neon(db, room)
            assert rq["status"] == "ok" and rq["calls"] == 0 and rq["warnings"] == [] and rq["errors"] == []
            assert _mark_tuple(db) == (dev, ino, end_225, 225)

        # Append only 222: still held with zero entries, zero error, exact old mark unchanged.
        # (On Before code, this fails loudly with step_order_invalid inside ingest_neon!)
        _append_jsonl(native_path, [_generic_row(222, "ERROR", NOW - 180)])
        r222 = ingest.ingest_neon(db, room)
        assert r222["status"] == "ok" and r222["calls"] == 0 and r222["warnings"] == [] and r222["errors"] == []
        assert _mark_tuple(db) == (dev, ino, end_225, 225)

        # Append 223: closes run! Advances mark to (end(223), 225) with zero usage calls for tool rows.
        _append_jsonl(native_path, [_generic_row(223, "DONE", NOW - 170)])
        end_223 = native_path.stat().st_size
        r223 = ingest.ingest_neon(db, room)
        assert r223["status"] == "ok" and r223["calls"] == 0 and r223["warnings"] == [] and r223["errors"] == []
        assert _mark_tuple(db) == (dev, ino, end_223, 225)

        # Append completed planner 226 and checkpoint 227 -> ingested once with distinct kinds and null checkpoint model.
        _append_jsonl(
            native_path,
            [
                _planner_row(226, NOW - 100, input_tokens=400, cache_read_tokens=600, output_tokens=55),
                _checkpoint_row(227, NOW - 90, input_tokens=77, cache_read_tokens=88, output_tokens=9),
            ],
        )
        end_227 = native_path.stat().st_size
        r226 = ingest.ingest_neon(db, room)
        assert r226["status"] == "ok" and r226["calls"] == 2 and r226["planner_calls"] == 1
        assert r226["checkpoint_records"] == 1 and r226["warnings"] == [] and r226["errors"] == []
        assert _mark_tuple(db) == (dev, ino, end_227, 227)

        calls = {r["id"]: dict(r) for r in db.execute("SELECT * FROM calls").fetchall()}
        assert set(calls) == {"antigravity:native-1:221", "antigravity:native-1:226", "antigravity:native-1:227"}
        assert calls["antigravity:native-1:226"]["call_kind"] == "planner"
        assert calls["antigravity:native-1:226"]["input_uncached"] == 400
        assert calls["antigravity:native-1:227"]["call_kind"] == "checkpoint"
        assert calls["antigravity:native-1:227"]["model"] is None
        assert calls["antigravity:native-1:227"]["input_uncached"] == 77

        # Repeated tick is completely idempotent; planner 221 never re-emitted.
        r_rep = ingest.ingest_neon(db, room)
        assert r_rep["calls"] == 0 and r_rep["changed_calls"] == 0 and _mark_tuple(db) == (dev, ino, end_227, 227)
    finally:
        db.close()
        store.close()

    # Part A2: Direct read_transcript_delta check on exact equivalent fixture (incomplete_tail & physical-new [222, 223]).
    p_dir = tmp_path / "old_mark_225_direct.jsonl"
    _write_jsonl(p_dir, [p221, _generic_row(224, "INVALID", NOW - 190), _generic_row(225, "INVALID", NOW - 189)])
    st_dir = os.stat(p_dir)
    end_dir_225 = st_dir.st_size
    dq = agy_records.read_transcript_delta(p_dir, dev=st_dir.st_dev, ino=st_dir.st_ino, byte_offset=end_dir_225, last_step_index=225)
    assert dq.entries == [] and dq.incomplete_tail is True and dq.warning is None
    assert (dq.dev, dq.ino, dq.byte_offset, dq.last_step_index) == (st_dir.st_dev, st_dir.st_ino, end_dir_225, 225)
    _append_jsonl(p_dir, [_generic_row(222, "ERROR", NOW - 180)])
    d222 = agy_records.read_transcript_delta(p_dir, dev=st_dir.st_dev, ino=st_dir.st_ino, byte_offset=end_dir_225, last_step_index=225)
    assert d222.entries == [] and d222.incomplete_tail is True and d222.warning is None
    assert (d222.byte_offset, d222.last_step_index) == (end_dir_225, 225)
    _append_jsonl(p_dir, [_generic_row(223, "DONE", NOW - 170)])
    d223 = agy_records.read_transcript_delta(p_dir, dev=st_dir.st_dev, ino=st_dir.st_ino, byte_offset=end_dir_225, last_step_index=225)
    assert [obj["step_index"] for _, _, _, obj in d223.entries] == [222, 223]
    assert d223.incomplete_tail is False and d223.warning is None
    assert (d223.byte_offset, d223.last_step_index) == (p_dir.stat().st_size, 225)

    # Part B: Variant with old fence after 224 only -> append 225 still holds -> 222/223 closes emitting [222, 223, 225].
    p_224 = tmp_path / "old_mark_224.jsonl"
    _write_jsonl(p_224, [p221, _generic_row(224, "INVALID", NOW - 190)])
    st_224 = os.stat(p_224)
    end_224 = st_224.st_size
    _append_jsonl(p_224, [_generic_row(225, "INVALID", NOW - 189)])
    d_hold = agy_records.read_transcript_delta(p_224, dev=st_224.st_dev, ino=st_224.st_ino, byte_offset=end_224, last_step_index=224)
    assert d_hold.entries == [] and d_hold.incomplete_tail is True and (d_hold.byte_offset, d_hold.last_step_index) == (end_224, 224)
    _append_jsonl(p_224, [_generic_row(222, "ERROR", NOW - 180), _generic_row(223, "DONE", NOW - 170)])
    d_close = agy_records.read_transcript_delta(p_224, dev=st_224.st_dev, ino=st_224.st_ino, byte_offset=end_224, last_step_index=224)
    assert [obj["step_index"] for _, _, _, obj in d_close.entries] == [222, 223, 225]
    assert d_close.incomplete_tail is False and d_close.warning is None
    assert (d_close.byte_offset, d_close.last_step_index) == (p_224.stat().st_size, 225)

    # Part C: Already completed generic run whose last physical generic step (223) is below its maximum (225)
    # works for BOTH Before last-physical marker 223 AND new completed-unit marker 225.
    p_closed = tmp_path / "closed_phys_below_max.jsonl"
    _write_jsonl(p_closed, [p221, _generic_row(224, "INVALID"), _generic_row(225, "INVALID"), _generic_row(222, "ERROR"), _generic_row(223, "DONE")])
    st_c = os.stat(p_closed)
    end_c = st_c.st_size
    _append_jsonl(p_closed, [_planner_row(226, NOW - 80)])
    for saved_marker in (223, 225):
        dc = agy_records.read_transcript_delta(
            p_closed, dev=st_c.st_dev, ino=st_c.st_ino, byte_offset=end_c, last_step_index=saved_marker
        )
        assert [obj["step_index"] for _, _, _, obj in dc.entries] == [226]
        assert dc.warning is None and dc.incomplete_tail is False
        assert (dc.byte_offset, dc.last_step_index) == (p_closed.stat().st_size, 226)


def test_old_marks_all_six_shapes_long_lines_and_replacement_anchor(tmp_path: Path) -> None:
    """T13: All 6 observed shapes from every Before-legal prefix, >198,395B reverse chunk, no-newline fence, os.replace."""
    import agy_records

    six_shapes: dict[str, tuple[list[dict[str, Any]], list[dict[str, Any]]]] = {
        "case1": (
            [_planner_row(304, NOW - 200), *[_generic_row(s, "INVALID") for s in range(306, 314)]],
            [_generic_row(305, "ERROR"), _generic_row(314, "DONE"), _planner_row(315, NOW - 50)],
        ),
        "case2": (
            [_planner_row(253, NOW - 200), *[_generic_row(s, "INVALID") for s in range(255, 259)]],
            [_generic_row(254, "ERROR"), _planner_row(259, NOW - 50)],
        ),
        "case3": (
            [_planner_row(87, NOW - 200), _generic_row(89, "INVALID")],
            [_generic_row(88, "ERROR"), _user_row(90, NOW - 60, source="SYSTEM_SDK"), _planner_row(91, NOW - 50)],
        ),
        "case4": (
            [_planner_row(92, NOW - 200), _generic_row(98, "INVALID")],
            [*[_generic_row(s, "DONE") for s in range(93, 98)], _generic_row(99, "DONE"), _planner_row(100, NOW - 50)],
        ),
        "case5": (
            [_planner_row(221, NOW - 200), _generic_row(224, "INVALID"), _generic_row(225, "INVALID")],
            [_generic_row(222, "ERROR"), _generic_row(223, "DONE"), _planner_row(226, NOW - 50)],
        ),
        "case6": (
            [_planner_row(218, NOW - 200), _generic_row(220, "INVALID"), _generic_row(221, "INVALID")],
            [_generic_row(219, "ERROR"), *[_generic_row(s, "DONE") for s in range(222, 233)], _planner_row(233, NOW - 50)],
        ),
    }

    # 1. Every increasing physical prefix of all 6 shapes continues without wedge, warning, loss, or double count.
    for shape_name, (inc_prefix, rest) in six_shapes.items():
        later_planner = rest[-1]
        for cut in range(2, len(inc_prefix) + 1):
            sub_prefix = inc_prefix[:cut]
            remaining = inc_prefix[cut:] + rest
            p = tmp_path / f"{shape_name}_cut{cut}.jsonl"
            _write_jsonl(p, sub_prefix)
            old_off = p.stat().st_size
            old_step = sub_prefix[-1]["step_index"]
            store, room = _make_neon_room(tmp_path, p, sid=f"agy-{shape_name}-{cut}", native=f"nat-{shape_name}-{cut}")
            db = connect(tmp_path / f"db_{shape_name}_{cut}.sqlite")
            try:
                discover_sessions(db, room, until=NOW)
                _seed_before_mark(
                    db, p, sid=f"agy-{shape_name}-{cut}", native=f"nat-{shape_name}-{cut}",
                    byte_offset=old_off, last_step_index=old_step, applied_planner_rows=[inc_prefix[0]],
                )
                _append_jsonl(p, remaining)
                res = ingest.ingest_neon(db, room)
                assert res["status"] == "ok" and res["errors"] == [] and res["warnings"] == [], (shape_name, cut, res)
                assert res["calls"] == 1, (shape_name, cut, res)
                ids = {r[0] for r in db.execute("SELECT id FROM calls").fetchall()}
                assert ids == {
                    f"antigravity:nat-{shape_name}-{cut}:{inc_prefix[0]['step_index']}",
                    f"antigravity:nat-{shape_name}-{cut}:{later_planner['step_index']}",
                }
            finally:
                db.close()
                store.close()

    # 2. >198,395-byte line across reverse-read chunk boundaries finds actual preceding non-tool anchor.
    p_long = tmp_path / "long_210k.jsonl"
    _write_jsonl(
        p_long,
        [
            _planner_row(221, NOW - 200),
            _generic_row(224, "INVALID", content="L" * 210_000),
            _generic_row(225, "INVALID", content="tail"),
        ],
    )
    st_long = os.stat(p_long)
    end_long = st_long.st_size
    assert end_long > 198_395
    _append_jsonl(p_long, [_generic_row(222, "ERROR"), _generic_row(223, "DONE"), _planner_row(226, NOW - 50)])
    d_long = agy_records.read_transcript_delta(
        p_long, dev=st_long.st_dev, ino=st_long.st_ino, byte_offset=end_long, last_step_index=225
    )
    assert [obj["step_index"] for _, _, _, obj in d_long.entries] == [222, 223, 226]
    assert d_long.warning is None and d_long.incomplete_tail is False
    assert (d_long.byte_offset, d_long.last_step_index) == (p_long.stat().st_size, 226)

    # 3. Preserved complete last JSON record without trailing newline, followed by newline + remaining results.
    p_nonl = tmp_path / "no_newline_old.jsonl"
    p_nonl.write_text(
        json.dumps(_planner_row(221, NOW - 200)) + "\n"
        + json.dumps(_generic_row(224, "INVALID")) + "\n"
        + json.dumps(_generic_row(225, "INVALID")),  # no trailing newline!
        encoding="utf-8",
    )
    st_nonl = os.stat(p_nonl)
    end_nonl = st_nonl.st_size
    d_nonl_quiet = agy_records.read_transcript_delta(
        p_nonl, dev=st_nonl.st_dev, ino=st_nonl.st_ino, byte_offset=end_nonl, last_step_index=225
    )
    assert d_nonl_quiet.entries == [] and d_nonl_quiet.incomplete_tail is True and d_nonl_quiet.warning is None
    assert (d_nonl_quiet.byte_offset, d_nonl_quiet.last_step_index) == (end_nonl, 225)
    with p_nonl.open("a", encoding="utf-8") as fh:
        fh.write("\n" + json.dumps(_generic_row(222, "ERROR")) + "\n"
                 + json.dumps(_generic_row(223, "DONE")) + "\n"
                 + json.dumps(_planner_row(226, NOW - 50)) + "\n")
    d_nonl_done = agy_records.read_transcript_delta(
        p_nonl, dev=st_nonl.st_dev, ino=st_nonl.st_ino, byte_offset=end_nonl, last_step_index=225
    )
    assert [obj["step_index"] for _, _, _, obj in d_nonl_done.entries] == [222, 223, 226]
    assert d_nonl_done.warning is None and d_nonl_done.incomplete_tail is False

    # 4. Real os.replace variants: (a) generic anchor inside completed unit (non-max step 222 from Before raw replacement),
    #    (b) generic anchor in valid held suffix, (c) unmatched replacement EOF warning, (d) corruption errors.
    p_rep = tmp_path / "rep_variants.jsonl"
    _write_jsonl(p_rep, [_planner_row(221, NOW - 200), _generic_row(224, "INVALID"), _generic_row(225, "INVALID")])
    st_old = os.stat(p_rep)

    # (a) Saved generic step 222 (not unit max!) inside completed unit [222..225] -> skips unit, emits only 226.
    p_rep_a = tmp_path / "rep_a.tmp"
    _write_jsonl(
        p_rep_a,
        [_planner_row(221, NOW - 200), _generic_row(224, "INVALID"), _generic_row(225, "INVALID"),
         _generic_row(222, "ERROR"), _generic_row(223, "DONE"), _planner_row(226, NOW - 50)],
    )
    os.replace(p_rep_a, p_rep)
    da = agy_records.read_transcript_delta(
        p_rep, dev=st_old.st_dev, ino=st_old.st_ino, byte_offset=st_old.st_size, last_step_index=222
    )
    assert [obj["step_index"] for _, _, _, obj in da.entries] == [226]
    assert da.warning is None and da.incomplete_tail is False
    assert (da.byte_offset, da.last_step_index) == (p_rep.stat().st_size, 226)

    # (b) Saved generic step 225 in valid held trailing suffix of replacement -> prior committed mark (end(221), 221).
    # Create p_rep_b while p_rep (da.ino) is still alive so os.replace guarantees a distinct new inode.
    p_rep_b = tmp_path / "rep_b.tmp"
    _write_jsonl(p_rep_b, [_planner_row(221, NOW - 200), _generic_row(224, "INVALID"), _generic_row(225, "INVALID")])
    end_221_b = agy_records.read_transcript(p_rep_b)[0][1]
    assert os.stat(p_rep_b).st_ino != da.ino
    os.replace(p_rep_b, p_rep)
    db_res = agy_records.read_transcript_delta(
        p_rep, dev=da.dev, ino=da.ino, byte_offset=da.byte_offset, last_step_index=225
    )
    assert db_res.entries == [] and db_res.incomplete_tail is True and db_res.warning is None
    assert (db_res.byte_offset, db_res.last_step_index) == (end_221_b, 221)
    # Completion on the replacement resumes normally!
    _append_jsonl(p_rep, [_generic_row(222, "ERROR"), _generic_row(223, "DONE"), _planner_row(226, NOW - 40)])
    db_next = agy_records.read_transcript_delta(
        p_rep, dev=db_res.dev, ino=db_res.ino, byte_offset=db_res.byte_offset, last_step_index=db_res.last_step_index
    )
    assert [obj["step_index"] for _, _, _, obj in db_next.entries] == [222, 223, 224, 225, 226]
    assert db_next.warning is None and db_next.incomplete_tail is False

    # (c) Unmatched replacement emits file_replaced_reanchored_at_eof.
    p_rep_c = tmp_path / "rep_c.tmp"
    _write_jsonl(p_rep_c, [_planner_row(500, NOW - 10)])
    os.replace(p_rep_c, p_rep)
    dc_res = agy_records.read_transcript_delta(
        p_rep, dev=db_next.dev, ino=db_next.ino, byte_offset=db_next.byte_offset, last_step_index=226
    )
    assert dc_res.entries == [] and dc_res.warning is not None
    assert dc_res.warning["code"] == "file_replaced_reanchored_at_eof"
    assert dc_res.warning["reanchored_step_index"] == 500

    # (d) Duplicate, regression, and non-tool interruption still raise step_order_invalid with mark unchanged.
    for bad_name, bad_rows in (
        ("dup", [_planner_row(221), _generic_row(224), _generic_row(224)]),
        ("regress", [_planner_row(221), _generic_row(224), _generic_row(220)]),
        ("interrupted", [_planner_row(221), _generic_row(224), _planner_row(225)]),
    ):
        p_bad = tmp_path / f"bad_{bad_name}.jsonl"
        _write_jsonl(p_bad, bad_rows)
        with pytest.raises(agy_records.AgyReadError) as exc_info:
            agy_records.read_transcript_delta(p_bad)
        assert exc_info.value.code == "step_order_invalid", bad_name


def test_old_mark_transition_crash_before_commit_and_lost_ack_after_commit(tmp_path: Path) -> None:
    """T14: Real child-process os._exit pre-commit rolls back call+mark; post-commit lost-ack preserves both + idempotent replay."""
    import subprocess
    import sys

    scripts_dir = str(Path(__file__).resolve().parent)
    p221 = _planner_row(221, NOW - 200, input_tokens=100, cache_read_tokens=900, output_tokens=20)

    def _setup_case(name: str) -> tuple[Path, Path, int, int, int]:
        db_path = tmp_path / f"{name}_usage.sqlite"
        tpath = tmp_path / f"{name}_transcript.jsonl"
        _write_jsonl(tpath, [p221, _generic_row(224, "INVALID"), _generic_row(225, "INVALID")])
        end_225 = tpath.stat().st_size
        store, room = _make_neon_room(tmp_path, tpath)
        db = connect(db_path)
        try:
            discover_sessions(db, room, until=NOW)
            dev, ino = _seed_before_mark(db, tpath, byte_offset=end_225, last_step_index=225, applied_planner_rows=[p221])
        finally:
            db.close()
            store.close()
        _append_jsonl(tpath, [_generic_row(222, "ERROR"), _generic_row(223, "DONE"), _planner_row(226, NOW - 50, input_tokens=321, cache_read_tokens=654, output_tokens=42)])
        return db_path, tpath, dev, ino, end_225

    # Scenario 1: Real child process calls real upsert_call inside with db: transaction, then os._exit(91) BEFORE commit.
    db_pre, tp_pre, dev_pre, ino_pre, end_225_pre = _setup_case("pre_commit")
    pre_code = f"""
import os, sys
sys.path.insert(0, {scripts_dir!r})
from pathlib import Path
import usage_db_neon as ingest
import usage_db_store as store_mod

class _Room:
    def session(self, sid, *, live=False):
        return {{"ok": True, "data": {{"id": sid, "transcript_path": {str(tp_pre)!r}, "engine_session_id": "native-1", "program": {PROG!r}, "role": "implementer", "model": "gemini-4-neon"}}}}

real_upsert = ingest.upsert_call
def _crash_after_upsert(db, call):
    res = real_upsert(db, call)
    os._exit(91)
    return res

ingest.upsert_call = _crash_after_upsert
db = store_mod.connect(Path({str(db_pre)!r}))
ingest.ingest_neon(db, _Room())
"""
    proc_pre = subprocess.run([sys.executable, "-c", pre_code], capture_output=True, text=True, check=False)
    assert proc_pre.returncode == 91, (proc_pre.returncode, proc_pre.stderr)

    # Parent reopens: call 226 is ABSENT and mark is STILL old (end_225_pre, 225)!
    store1, room1 = _make_neon_room(tmp_path, tp_pre)
    db1 = connect(db_pre)
    try:
        assert [r[0] for r in db1.execute("SELECT id FROM calls ORDER BY id").fetchall()] == ["antigravity:native-1:221"]
        assert _mark_tuple(db1) == (dev_pre, ino_pre, end_225_pre, 225)
        # Restart real ingest_neon -> commits 226 once and advances mark!
        r_rec = ingest.ingest_neon(db1, room1)
        assert r_rec["status"] == "ok" and r_rec["calls"] == 1 and r_rec["errors"] == []
        assert [r[0] for r in db1.execute("SELECT id FROM calls ORDER BY id").fetchall()] == [
            "antigravity:native-1:221",
            "antigravity:native-1:226",
        ]
        assert _mark_tuple(db1)[2:] == (tp_pre.stat().st_size, 226)
    finally:
        db1.close()
        store1.close()

    # Scenario 2: Real child process completes real ingest_neon (commits!), then os._exit(92) BEFORE ack file write.
    db_post, tp_post, dev_post, ino_post, _ = _setup_case("post_commit")
    ack_file = tmp_path / "lost.ack"
    post_code = f"""
import os, sys
sys.path.insert(0, {scripts_dir!r})
from pathlib import Path
import usage_db_neon as ingest
import usage_db_store as store_mod

class _Room:
    def session(self, sid, *, live=False):
        return {{"ok": True, "data": {{"id": sid, "transcript_path": {str(tp_post)!r}, "engine_session_id": "native-1", "program": {PROG!r}, "role": "implementer", "model": "gemini-4-neon"}}}}

db = store_mod.connect(Path({str(db_post)!r}))
receipt = ingest.ingest_neon(db, _Room())
assert receipt["status"] == "ok" and receipt["calls"] == 1, receipt
os._exit(92)
Path({str(ack_file)!r}).write_text("acked", encoding="utf-8")
"""
    proc_post = subprocess.run([sys.executable, "-c", post_code], capture_output=True, text=True, check=False)
    assert proc_post.returncode == 92, (proc_post.returncode, proc_post.stderr)
    assert not ack_file.exists()

    # Parent reopens: BOTH call 226 and advanced mark survive; replay writes zero duplicates.
    store2, room2 = _make_neon_room(tmp_path, tp_post)
    db2 = connect(db_post)
    try:
        assert [r[0] for r in db2.execute("SELECT id FROM calls ORDER BY id").fetchall()] == [
            "antigravity:native-1:221",
            "antigravity:native-1:226",
        ]
        assert _mark_tuple(db2) == (dev_post, ino_post, tp_post.stat().st_size, 226)
        r_replay = ingest.ingest_neon(db2, room2)
        assert r_replay["status"] == "ok" and r_replay["calls"] == 0 and r_replay["changed_calls"] == 0
        assert db2.execute("SELECT COUNT(*) FROM calls WHERE id='antigravity:native-1:226'").fetchone()[0] == 1
    finally:
        db2.close()
        store2.close()


def test_old_mark_replay_does_not_readmit_folded_planner_and_required_fields_have_one_owner(tmp_path: Path) -> None:
    """T16: Folded aged planner 221 is never re-admitted on old-mark continuation; AST enforces single owner & required fields."""
    import ast
    import agy_records
    import oc_history
    import usage_db_horizon as horizon_mod

    DAY = 86400
    old_ts = NOW - 40 * DAY
    p221 = _planner_row(221, old_ts, input_tokens=500, cache_read_tokens=100, output_tokens=50)
    native_path = tmp_path / "folded_old_mark.jsonl"
    _write_jsonl(native_path, [p221, _generic_row(224, "INVALID", old_ts + 1), _generic_row(225, "INVALID", old_ts + 2)])
    end_225 = native_path.stat().st_size

    store, room = _make_neon_room(tmp_path, native_path)
    db = connect(tmp_path / "folded_usage.sqlite")
    try:
        discover_sessions(db, room, until=NOW)
        dev, ino = _seed_before_mark(db, native_path, byte_offset=end_225, last_step_index=225, applied_planner_rows=[p221])

        # Fold aged planner 221 through real horizon path; verify removed from calls and tallied in daily.
        fold_res = horizon_mod.fold(db, now=NOW, apply=True)
        assert fold_res["rows_folded"] == 1
        assert db.execute("SELECT COUNT(*) FROM calls").fetchone()[0] == 0
        daily_before = [dict(r) for r in db.execute("SELECT calls, input_uncached, output FROM daily").fetchall()]
        assert daily_before == [{"calls": 1, "input_uncached": 500, "output": 50}]
        assert _mark_tuple(db) == (dev, ino, end_225, 225)

        # Complete trailing generic run + append newer planner 226 -> 221 NOT re-admitted, daily unchanged, 226 ingested once.
        _append_jsonl(
            native_path,
            [
                _generic_row(222, "ERROR", NOW - 30),
                _generic_row(223, "DONE", NOW - 20),
                _planner_row(226, NOW - 10, input_tokens=250, cache_read_tokens=750, output_tokens=30),
            ],
        )
        r1 = ingest.ingest_neon(db, room)
        assert r1["status"] == "ok" and r1["calls"] == 1 and r1["warnings"] == [] and r1["errors"] == []
        assert [r[0] for r in db.execute("SELECT id FROM calls").fetchall()] == ["antigravity:native-1:226"]
        daily_after = [dict(r) for r in db.execute("SELECT calls, input_uncached, output FROM daily").fetchall()]
        assert daily_after == daily_before

        # Replay remains idempotent.
        r2 = ingest.ingest_neon(db, room)
        assert r2["calls"] == 0 and r2["changed_calls"] == 0
        assert [r[0] for r in db.execute("SELECT id FROM calls").fetchall()] == ["antigravity:native-1:226"]
    finally:
        db.close()
        store.close()

    # Static/AST ownership checks across agy_records, usage_db_neon, and oc_history.reduce_antigravity.
    ar_src = Path(inspect.getsourcefile(agy_records)).read_text(encoding="utf-8")
    assert "_verify_frontier_before_offset" not in ar_src
    assert hasattr(agy_records, "_resume_anchor_before_offset")
    assert hasattr(agy_records, "read_transcript_delta")

    red_src = inspect.getsource(oc_history.reduce_antigravity)
    red_tree = ast.parse(red_src)
    subscripts: set[str] = set()
    get_calls: set[str] = set()
    has_max_call = False
    for node in ast.walk(red_tree):
        if (
            isinstance(node, ast.Subscript)
            and isinstance(node.value, ast.Name)
            and node.value.id == "decoded"
            and isinstance(node.slice, ast.Constant)
            and isinstance(node.slice.value, str)
        ):
            subscripts.add(node.slice.value)
        elif (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and node.func.attr == "get"
            and isinstance(node.func.value, ast.Name)
            and node.func.value.id == "decoded"
            and node.args
            and isinstance(node.args[0], ast.Constant)
            and isinstance(node.args[0].value, str)
        ):
            get_calls.add(node.args[0].value)
        elif isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "max":
            has_max_call = True
    assert "committed_end" in subscripts and "incomplete_tail" in subscripts
    assert "committed_end" not in get_calls and "incomplete_tail" not in get_calls
    assert not has_max_call
    assert "decoded['rows'][-1]['end']" not in red_src and 'decoded["rows"][-1]["end"]' not in red_src
