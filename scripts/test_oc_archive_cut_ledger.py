"""Unit 7 tests for U7-P3 strict fail-closed cuts.jsonl ledger (ledger_read / ledger_append)."""
from __future__ import annotations

import asyncio
import hashlib
import json
import os
from pathlib import Path
from typing import Any

import pytest

from engine.room import Room
from engine.state import schema as state_schema
from engine.store import Store
import oc_archive_cut as C


PROG = "[ap:PROG01]"


def run(coro):
    return asyncio.run(coro)


def _open_store(tmp_path: Path) -> Store:
    store = Store.open(tmp_path / "engine.sqlite3", create=True)
    state_schema.ensure(store)
    return store


def _seed_primary(store: Store, sid: str = "cc-22222222-2222-2222-2222-222222222221") -> dict[str, str]:
    secret = "primary-secret"
    sha = hashlib.sha256(secret.encode("utf-8")).hexdigest()
    with store.write("state") as tx:
        tx.execute(
            """INSERT INTO programs (
                id, kind, title, started_at, started_by, excluded_families,
                paused_until, stance, stance_note, stance_until, stance_at, stance_by,
                lifecycle, sealed_at, sealed_by, pause_why, pause_ref,
                notes_ap, skyview, brief, project_map
            ) VALUES (
                ?, 'full', 'Demo', 100.0, 'ses_init', NULL,
                NULL, NULL, NULL, NULL, NULL, NULL,
                'open', NULL, NULL, NULL, NULL,
                NULL, NULL, NULL, NULL
            )""",
            (PROG,),
        )
        tx.execute(
            """INSERT INTO sessions (
                id, engine, program, socket, parent, role,
                model, requested_model, requested_ladder, requested_rung,
                generation, pid, pid_start, boot_id, binding_sha256,
                spool, read_offset, seat, seat_number, holds_seat, seat_input,
                covered_seq, stop_kind, stopped_at,
                context_tokens, context_window, context_at,
                started_at, started_by_job, close_requested_at, close_requested_by,
                engine_session_id, program_kind, transcript_path, run_dir, run_scope,
                drained_generation, close_on_done, label, excluded_families, prompt_source
            ) VALUES (
                ?, 'claude', NULL, NULL, NULL, 'manager',
                'm', NULL, NULL, NULL,
                1, 100, 200, 'boot-1', ?,
                NULL, NULL, 'role:primary', 1, 1, NULL,
                0, NULL, NULL,
                NULL, NULL, NULL,
                100.0, NULL, NULL, NULL,
                NULL, NULL, NULL, NULL, NULL,
                NULL, 0, NULL, NULL, NULL
            )""",
            (sid, sha),
        )
    return {
        "CC_CONTEXT_EXECUTION_ID": sid,
        "CC_CONTEXT_GENERATION": "1",
        "CC_CONTEXT_BINDING": secret,
    }


class FakeWF:
    def __init__(self, handlers: dict[tuple[str, str], Any]) -> None:
        self.handlers = handlers
        self.calls: list[tuple[str, str, dict[str, Any]]] = []

    async def call(self, family: str, verb: str, params: dict[str, Any]) -> str:
        self.calls.append((family, verb, dict(params)))
        spec = self.handlers.get((family, verb))
        if callable(spec):
            spec = spec(params)
        if isinstance(spec, Exception):
            raise spec
        return json.dumps(spec if spec is not None else {"success": True})


def test_append_is_one_fsynced_line(tmp_path: Path, monkeypatch) -> None:
    ledger = tmp_path / "cuts.jsonl"
    writes: list[bytes] = []
    fsynced: list[int] = []

    orig_write = os.write
    orig_fsync = os.fsync

    def spy_write(fd, data):
        writes.append(bytes(data))
        return orig_write(fd, data)

    def spy_fsync(fd):
        fsynced.append(fd)
        return orig_fsync(fd)

    monkeypatch.setattr(os, "write", spy_write)
    monkeypatch.setattr(os, "fsync", spy_fsync)

    rec = C.ledger_append({"event": "cut", "dock": "u-d1", "frozen_roots": ["u-r1"]}, path=ledger)
    assert len(writes) == 1
    assert writes[0].endswith(b"\n")
    assert writes[0].count(b"\n") == 1
    assert len(fsynced) == 1
    assert json.loads(writes[0].decode("utf-8"))["dock"] == "u-d1"
    assert rec["event"] == "cut"


def test_absent_ledger_is_zero_receipts_and_oserror_is_loud(tmp_path: Path) -> None:
    missing = tmp_path / "does-not-exist.jsonl"
    assert C.ledger_read(missing) == []

    # A directory where a file is expected raises OSError loudly (never coerced to []).
    as_dir = tmp_path / "a-dir"
    as_dir.mkdir()
    with pytest.raises(OSError):
        C.ledger_read(as_dir)


def test_malformed_line_refuses_ledger_malformed(tmp_path: Path) -> None:
    ledger = tmp_path / "cuts.jsonl"
    line1 = b'{"event":"cut","dock":"d1"}\n'
    bad = b'["not-an-object"]\n'
    ledger.write_bytes(line1 + bad)

    with pytest.raises(C.LedgerMalformedError) as exc:
        C.ledger_read(ledger)
    assert exc.value.code == "ledger_malformed"
    assert exc.value.line == 2
    assert exc.value.offset == len(line1)


def test_torn_tail_refuses_ledger_torn_tail(tmp_path: Path) -> None:
    ledger = tmp_path / "cuts.jsonl"
    line1 = b'{"event":"cut","dock":"d1"}\n'
    torn = b'{"event":"cut","dock":"d2"'
    ledger.write_bytes(line1 + torn)

    with pytest.raises(C.LedgerTornTailError) as exc:
        C.ledger_read(ledger)
    assert exc.value.code == "ledger_torn_tail"
    assert exc.value.offset == len(line1)


def test_append_refuses_when_last_byte_is_not_newline(tmp_path: Path) -> None:
    ledger = tmp_path / "cuts.jsonl"
    before = b'{"event":"cut","dock":"d1"}'
    ledger.write_bytes(before)

    with pytest.raises(C.LedgerTornTailError) as exc:
        C.ledger_append({"event": "delete", "dock": "d1"}, path=ledger)
    assert exc.value.code == "ledger_torn_tail"
    assert ledger.read_bytes() == before


def test_append_bearing_acts_refuse_damage_before_any_effect(tmp_path: Path) -> None:
    store = _open_store(tmp_path)
    try:
        env = _seed_primary(store)
        room = Room.over(store)
        ledger = tmp_path / "cuts.jsonl"
        ledger.write_bytes(b'{"event":"cut"}\nbroken-json\n')

        wf = FakeWF({})
        # 1) apply_cut --apply refuses before any Workflowy call.
        with pytest.raises(C.LedgerMalformedError):
            run(C.apply_cut(
                wf, PROG, ["[ap:P1]"], target="u-dock",
                apply=True, room=room, store=store, env=env, ledger=ledger,
            ))
        assert wf.calls == []

        # 2) export_cut_dock --apply refuses before any Workflowy call.
        with pytest.raises(C.LedgerMalformedError):
            run(C.export_cut_dock(wf, "u-dock", apply=True, store=store, env=env, ledger=ledger))
        assert wf.calls == []

        # 3) run_attestation refuses on damaged ledger.
        class Args:
            program = PROG
            attest_dock = "u-dock"
            attest_snapshot = str(tmp_path / "snap.json")
            attest_apply = True

        with pytest.raises(C.LedgerMalformedError):
            C.run_attestation(Args, ledger=ledger)
    finally:
        store.close()


def test_no_working_lane_and_no_tmp_lock() -> None:
    source = Path(C.__file__).read_text(encoding="utf-8")
    assert "working_lane" not in source
    assert "oc_archive_cut.lock" not in source
    assert "fcntl" not in source
