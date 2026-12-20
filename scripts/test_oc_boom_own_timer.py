"""Locked Destination 2 Unit 8 O3 tests for Boom's single-owner queued/owner-fenced run authority,
post-COMMIT ``boom.wake``, detail retention, I-9 process liveness, and ``oc.sh boom step``.

Implements all 17 locked test IDs from ``common-base-r19/15-s15-FFE6L8.md:321, 328, 330`` plus
config refusal, no-swallow reclaim, CLI, and real-store ``oc_view_run`` integration checks.
Strictly uses ``tmp_path`` and ``Store.memory()`` — zero live stores, services, Workflowy calls,
or fake repository modules in ``sys.modules``.
"""
from __future__ import annotations

import ast
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import tomllib
from typing import Any

import pytest

SCRIPTS = Path(__file__).resolve().parent
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import engine.prog as prog_pkg
import engine.prog.boom as boom_mod
from engine.prog.boom import (
    BOOM_DDL,
    BOOM_INDEX_DDL,
    IDLE_SWEEP_SECONDS,
    OC_SH,
    RUN_RETENTION_SECONDS,
    SCHEMA_NAME,
    WORKING_STATES,
    Boom,
    BoomAnswerError,
    BoomConfigError,
    BoomConflictError,
    BoomError,
    BoomWakeSignalError,
    load_boom_config,
    request_sha256,
)
from engine.state.process import capture_witness
from engine.store import SCHEMA_CODE_VERSIONS, StaleBuildError, Store
import oc_boom
import oc_view_cache
import oc_view_run as view_run

PROG_UUID = "11111111-2222-3333-4444-555555555555"
PROG_HANDLE = "[ap:BOOM01]"
W1 = {"pid": 1001, "pid_start": 50001, "boot_id": "boot-alpha"}
W2 = {"pid": 2002, "pid_start": 60002, "boot_id": "boot-alpha"}


def _make_v3_store(path: Path | None = None) -> tuple[Store, Boom]:
    store = Store.memory() if path is None else Store.open(path, create=True)
    assert Boom.ensure(store) == 4
    boom = Boom(store, clock=lambda: 10_000.0)
    boom.register_program(PROG_UUID, PROG_HANDLE, now=10_000.0)
    return store, boom


def _write_boom_config(tmp_path: Path, retention_s: Any = 86400) -> Path:
    cfg = tmp_path / "boom.json"
    cfg.write_text(json.dumps({"boom_detail_retention_s": retention_s}), encoding="utf-8")
    return cfg


def _enqueue_basic(
    boom: Boom,
    *,
    run_id: str,
    account_key: str = "standing",
    is_standing: bool = True,
    mode: str = "summary",
    kind: str = "full",
    config_model: str = "gpt-5",
    config_effort: str = "high",
    config_policy: str = "standard",
    now: float = 10_000.0,
    detail: dict[str, Any] | None = None,
    operation_id: str | None = None,
    hint: str | None = None,
    record_id: str | None = None,
    room: Any = None,
    no_chinese: bool = False,
    caller_session: str | None = None,
    program: str = PROG_HANDLE,
    program_uuid: str = PROG_UUID,
) -> dict[str, Any]:
    return boom.enqueue_run(
        program_uuid=program_uuid,
        program=program,
        account_key=account_key,
        is_standing=is_standing,
        mode=mode,
        kind=kind,
        config_model=config_model,
        config_effort=config_effort,
        config_policy=config_policy,
        detail=detail,
        run_id=run_id,
        now=now,
        operation_id=operation_id,
        hint=hint,
        record_id=record_id,
        room=room,
        no_chinese=no_chinese,
        caller_session=caller_session,
    )


# ------------------------------------------------------------------ Locked IDs (:321 — 1..8)


def test_queued_or_owned_check():
    """Working states require non-null (owner_pid, owner_start, owner_boot_id); queued requires all three NULL."""
    store, _boom = _make_v3_store()
    try:
        # queued with NULL owner succeeds
        with store.write("prog") as tx:
            tx.execute(
                "INSERT INTO prog_boom_runs("
                "run_id, program_uuid, program, account_key, is_standing, request_sha256, mode, kind, "
                "state, config_model, config_effort, config_policy, owner_pid, owner_start, owner_boot_id, "
                "started_at, updated_at) "
                "VALUES ('q-ok', ?, ?, 'a0', 1, 'sha', 'summary', 'full', 'queued', 'm', 'e', 'p', NULL, NULL, NULL, 1.0, 1.0)",
                (PROG_UUID, PROG_HANDLE),
            )

        # queued with ANY non-null owner field fails CHECK
        for idx, (pid, start, boot) in enumerate([(10, "20", "b"), (10, None, None), (None, "20", None), (None, None, "b")]):
            with pytest.raises(sqlite3.IntegrityError):
                with store.write("prog") as tx:
                    tx.execute(
                        "INSERT INTO prog_boom_runs("
                        "run_id, program_uuid, program, account_key, is_standing, request_sha256, mode, kind, "
                        "state, config_model, config_effort, config_policy, owner_pid, owner_start, owner_boot_id, "
                        "started_at, updated_at) "
                        "VALUES (?, ?, ?, ?, 0, 'sha', 'summary', 'full', 'queued', 'm', 'e', 'p', ?, ?, ?, 1.0, 1.0)",
                        (f"q-bad-{idx}", PROG_UUID, PROG_HANDLE, f"aq{idx}", pid, start, boot),
                    )

        # Every working state fails with NULL or partial owner, succeeds with complete witness
        for idx, state in enumerate(sorted(WORKING_STATES)):
            for p_idx, (pid, start, boot) in enumerate([(None, None, None), (10, "20", None), (10, None, "b"), (None, "20", "b")]):
                with pytest.raises(sqlite3.IntegrityError):
                    with store.write("prog") as tx:
                        tx.execute(
                            "INSERT INTO prog_boom_runs("
                            "run_id, program_uuid, program, account_key, is_standing, request_sha256, mode, kind, "
                            "state, config_model, config_effort, config_policy, owner_pid, owner_start, owner_boot_id, "
                            "started_at, updated_at) "
                            "VALUES (?, ?, ?, ?, 0, 'sha', 'summary', 'full', ?, 'm', 'e', 'p', ?, ?, ?, 1.0, 1.0)",
                            (f"w-bad-{idx}-{p_idx}", PROG_UUID, PROG_HANDLE, f"awb{idx}_{p_idx}", state, pid, start, boot),
                        )
            with store.write("prog") as tx:
                tx.execute(
                    "INSERT INTO prog_boom_runs("
                    "run_id, program_uuid, program, account_key, is_standing, request_sha256, mode, kind, "
                    "state, config_model, config_effort, config_policy, owner_pid, owner_start, owner_boot_id, "
                    "started_at, updated_at) "
                    "VALUES (?, ?, ?, ?, 0, 'sha', 'summary', 'full', ?, 'm', 'e', 'p', 77, '88', 'boot-1', 1.0, 1.0)",
                    (f"w-ok-{idx}", PROG_UUID, PROG_HANDLE, f"awo{idx}", state),
                )
    finally:
        store.close()


def test_attach_owner_deleted_no_handover():
    """attach_owner, OWNER_START_GRACE_S, and parent-to-child handover are deleted whole."""
    assert not hasattr(Boom, "attach_owner")
    assert not hasattr(boom_mod, "OWNER_START_GRACE_S")
    assert not hasattr(boom_mod, "RECLAIM_COMMAND")
    source = (SCRIPTS / "engine" / "prog" / "boom.py").read_text(encoding="utf-8")
    for forbidden in ("attach_owner", "OWNER_START_GRACE_S", "start_new_session", "_spawn_reclaim_if_queued"):
        assert forbidden not in source, f"forbidden token {forbidden!r} still in boom.py"

    # Claiming directly writes the claimer's own witness in one UPDATE (refusing None witness)
    store, boom = _make_v3_store()
    try:
        _enqueue_basic(boom, run_id="r-no-handover")
        with pytest.raises(ValueError, match="owner_witness_required"):
            boom.claim_run("r-no-handover", None)
        claimed = boom.claim_run("r-no-handover", W1, now=10_005.0)
        assert claimed["status"] == "claimed"
        assert claimed["form"] == "execute"
        assert claimed["run"]["state"] == "launching"
        assert claimed["run"]["owner_pid"] == W1["pid"]
        assert claimed["run"]["owner_start"] == str(W1["pid_start"])
        assert claimed["run"]["owner_boot_id"] == W1["boot_id"]
    finally:
        store.close()


def test_drive_step_waits_its_workers_no_detach(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """drive_step starts oc.sh view_run --run <id> for queued and recover_publish runs and awaits every child without detaching."""
    db_path = tmp_path / "engine.sqlite3"
    cfg = _write_boom_config(tmp_path, 86400)
    store, boom = _make_v3_store(db_path)
    try:
        # 1. Queued run
        _enqueue_basic(boom, run_id="r-queued", account_key="a-queued", is_standing=False, now=10_000.0)
        # 2. Failed completed-writer pending-pub run eligible for recover_publish
        _enqueue_basic(boom, run_id="r-recover", account_key="a-recover", is_standing=False, now=10_001.0)
        assert boom.claim_run("r-recover", W1, now=10_002.0)["status"] == "claimed"
        assert boom.record_stage(
            "r-recover",
            owner_witness=W1,
            state="publishing",
            writer_state="completed",
            generation_path=str(tmp_path / "draft.json"),
            generation_sha256="deadbeef" * 8,
            now=10_003.0,
        )["status"] == "ok"
        assert boom.fail_run(
            "r-recover",
            owner_witness=W1,
            failed_stage="owner",
            error_code="owner_died",
            error_detail="owner died",
            set_cooldown=False,
            now=10_004.0,
        )["status"] == "ok"

        popen_calls: list[dict[str, Any]] = []
        awaited: list[str] = []

        class _FakeProc:
            def __init__(self, cmd: list[str], kwargs: dict[str, Any]):
                self.cmd = list(cmd)
                self.kwargs = dict(kwargs)
                self.waited = False

            def wait(self) -> int:
                # Verify drive_step did NOT pre-claim the run under its own PID!
                rid = self.cmd[-1]
                row = Boom.read_run(store, rid)
                assert row is not None
                if rid == "r-queued":
                    assert row["state"] == "queued" and row["owner_pid"] is None
                else:
                    assert row["state"] == "failed" and row["publication_state"] == "pending"
                self.waited = True
                awaited.append(rid)
                return 0

        def _fake_popen(cmd: list[str], **kwargs: Any) -> _FakeProc:
            assert "start_new_session" not in kwargs or not kwargs["start_new_session"]
            assert "timeout" not in kwargs
            popen_calls.append({"cmd": list(cmd), "kwargs": dict(kwargs)})
            return _FakeProc(cmd, kwargs)

        monkeypatch.setattr(subprocess, "Popen", _fake_popen)
        res = boom.drive_step(now=10_010.0, config_path=cfg, root=tmp_path / "root", scratch=tmp_path / "scratch")
        assert res["ok"] is True
        assert awaited == ["r-queued", "r-recover"]
        assert [c["cmd"] for c in popen_calls] == [
            ["bash", str(OC_SH), "view_run", "--run", "r-queued"],
            ["bash", str(OC_SH), "view_run", "--run", "r-recover"],
        ]
        assert [w["form"] for w in res["workers"]] == ["execute", "recover_publish"]
    finally:
        store.close()


def test_recover_publish_claim_writes_new_owner_witness():
    """Form 2 CAS claims failed/completed/pending/generation_sha256 -> publishing with new owner witness, keeping publication_state='pending'."""
    store, boom = _make_v3_store()
    try:
        _enqueue_basic(boom, run_id="r-pub-rec", now=10_000.0)
        assert boom.claim_run("r-pub-rec", W1, now=10_001.0)["status"] == "claimed"
        assert boom.record_stage(
            "r-pub-rec",
            owner_witness=W1,
            state="publishing",
            writer_state="completed",
            generation_sha256="ab" * 32,
            now=10_002.0,
        )["status"] == "ok"
        assert boom.fail_run(
            "r-pub-rec",
            owner_witness=W1,
            failed_stage="owner",
            error_code="owner_died",
            error_detail="owner died mid-publish",
            set_cooldown=False,
            now=10_003.0,
        )["status"] == "ok"

        claimed = boom.claim_run("r-pub-rec", W2, now=10_004.0)
        assert claimed["status"] == "claimed"
        assert claimed["form"] == "recover_publish"
        run = claimed["run"]
        assert run["state"] == "publishing"
        assert run["publication_state"] == "pending"
        assert run["owner_pid"] == W2["pid"]
        assert run["owner_start"] == str(W2["pid_start"])
        assert run["owner_boot_id"] == W2["boot_id"]
        assert run["publish_retries"] == 1
        assert run["error_code"] is None
    finally:
        store.close()


def test_effects_refuse_owner_lost(tmp_path: Path):
    """record_stage, publish_account, finish_no_generation, and fail_run/record_failure refuse wrong owner with zero writes and zero wake; cancel_run stays unfenced."""
    db_path = tmp_path / "engine.sqlite3"
    wake_path = tmp_path / "boom.wake"
    store, boom = _make_v3_store(db_path)
    try:
        _enqueue_basic(boom, run_id="r-fence", now=10_000.0)
        enqueue_wake = wake_path.stat().st_mtime_ns
        assert boom.claim_run("r-fence", W1, now=10_001.0)["status"] == "claimed"
        before = Boom.read_run(store, "r-fence")

        # All four owner-fenced mutations refuse W2 with owner_lost and zero writes
        assert boom.record_stage("r-fence", owner_witness=W2, state="gathering")["status"] == "owner_lost"
        assert boom.publish_account(
            "r-fence", owner_witness=W2, body_path=str(tmp_path / "b.md"), body_sha256="aa" * 32
        )["status"] == "owner_lost"
        assert boom.finish_no_generation("r-fence", owner_witness=W2, reason="unchanged")["status"] == "owner_lost"
        assert boom.fail_run(
            "r-fence", owner_witness=W2, failed_stage="writer", error_code="err", error_detail="bad"
        )["status"] == "owner_lost"
        assert boom.record_failure(
            "r-fence", owner_witness=W2, failed_stage="writer", error_code="err", error_detail="bad"
        )["status"] == "owner_lost"

        after = Boom.read_run(store, "r-fence")
        assert after == before
        assert wake_path.stat().st_mtime_ns == enqueue_wake

        # Unfenced cancel_run succeeds without a worker witness and rings boom.wake
        cancelled = boom.cancel_run("r-fence", reason="operator_cancel", now=10_005.0)
        assert cancelled["status"] == "ok" and cancelled["run"]["state"] == "cancelled"
        assert wake_path.exists()

        # Once terminal, even original owner W1 is refused already_terminal
        assert boom.record_stage("r-fence", owner_witness=W1, state="rendering")["status"] == "already_terminal"
        assert boom.publish_account(
            "r-fence", owner_witness=W1, body_path=str(tmp_path / "b.md"), body_sha256="aa" * 32
        )["status"] == "already_terminal"
        assert boom.finish_no_generation("r-fence", owner_witness=W1)["status"] == "already_terminal"
        assert boom.fail_run(
            "r-fence", owner_witness=W1, failed_stage="writer", error_code="late", error_detail="late"
        )["status"] == "already_terminal"
        assert boom.cancel_run("r-fence")["status"] == "already_terminal"
    finally:
        store.close()


def test_owner_died_only_on_gone_holds_unknown(tmp_path: Path):
    """drive_step holds alive and not known owners; marks failed (owner_died, preserving publication_state='pending') ONLY on gone."""
    db_path = tmp_path / "engine.sqlite3"
    cfg = _write_boom_config(tmp_path, 86400)
    store, boom = _make_v3_store(db_path)
    try:
        w_alive = {"pid": 11, "pid_start": 101, "boot_id": "boot-x"}
        w_unknown = {"pid": 22, "pid_start": 202, "boot_id": "boot-x"}
        w_gone = {"pid": 33, "pid_start": 303, "boot_id": "boot-x"}
        states_by_pid = {11: "alive", 22: "not known", 33: "gone"}

        for rid, acct, w in [("r-alive", "a1", w_alive), ("r-unknown", "a2", w_unknown), ("r-gone", "a3", w_gone)]:
            _enqueue_basic(boom, run_id=rid, account_key=acct, is_standing=False, now=10_000.0)
            assert boom.claim_run(rid, w, now=10_001.0)["status"] == "claimed"

        # Put r-gone into publishing with completed writer & pending publication
        assert boom.record_stage(
            "r-gone",
            owner_witness=w_gone,
            state="publishing",
            writer_state="completed",
            generation_sha256="cc" * 32,
            now=10_002.0,
        )["status"] == "ok"

        spawned: list[list[str]] = []
        res = boom.drive_step(
            now=10_010.0,
            config_path=cfg,
            process_reader=lambda pid, start, boot: states_by_pid[pid],
            worker_runner=lambda cmd: spawned.append(cmd) or 0,
            root=tmp_path / "root",
            scratch=tmp_path / "scratch",
        )
        assert res["ok"] is True
        assert res["failed_dead_owners"] == ["r-gone"]
        assert {item["run_id"]: item["process"] for item in res["held_owners"]} == {
            "r-alive": "alive",
            "r-unknown": "not known",
        }

        assert Boom.read_run(store, "r-alive")["state"] == "launching"
        assert Boom.read_run(store, "r-unknown")["state"] == "launching"
        gone_row = Boom.read_run(store, "r-gone")
        assert gone_row["state"] == "failed"
        assert gone_row["failed_stage"] == "owner"
        assert gone_row["error_code"] == "owner_died"
        assert gone_row["writer_state"] == "completed"
        assert gone_row["publication_state"] == "pending"
        assert gone_row["generation_sha256"] == "cc" * 32
        # Because publication_state stayed 'pending', Phase 2 spawned recover_publish worker for r-gone
        assert spawned == [["bash", str(OC_SH), "view_run", "--run", "r-gone"]]
    finally:
        store.close()


def test_sweep_idle_blobs_own_stamps_only(tmp_path: Path):
    """sweep_idle_blobs uses Boom's own 7-day stamps only, skips standing/fresh/active accounts, and queues only local cache files."""
    store, boom = _make_v3_store()
    boom._root = tmp_path / "root"
    try:
        base_t = 1_000_000.0
        old_t = base_t - IDLE_SWEEP_SECONDS - 60.0
        fresh_t = base_t - IDLE_SWEEP_SECONDS + 60.0

        # Standing account (old) -> NEVER swept
        _enqueue_basic(boom, run_id="r-stand", account_key="standing", is_standing=True, now=old_t)
        assert boom.claim_run("r-stand", W1, now=old_t)["status"] == "claimed"
        assert boom.publish_account(
            "r-stand", owner_witness=W1, body_path=str(tmp_path / "root" / "stand.md"), body_sha256="11" * 32, now=old_t
        )["status"] == "ok"

        # Non-standing idle account -> SWEPT
        _enqueue_basic(boom, run_id="r-idle", account_key="q-idle", is_standing=False, now=old_t)
        assert boom.claim_run("r-idle", W1, now=old_t)["status"] == "claimed"
        assert boom.publish_account(
            "r-idle",
            owner_witness=W1,
            body_path=str(tmp_path / "root" / PROG_UUID / "accounts" / "q-idle.md"),
            body_sha256="22" * 32,
            now=old_t,
        )["status"] == "ok"
        Boom(store, clock=lambda: old_t).touch(PROG_UUID, "q-idle")

        # Non-standing fresh account -> KEPT
        _enqueue_basic(boom, run_id="r-fresh", account_key="q-fresh", is_standing=False, now=fresh_t)
        assert boom.claim_run("r-fresh", W1, now=fresh_t)["status"] == "claimed"
        assert boom.publish_account(
            "r-fresh",
            owner_witness=W1,
            body_path=str(tmp_path / "root" / PROG_UUID / "accounts" / "q-fresh.md"),
            body_sha256="33" * 32,
            now=fresh_t,
        )["status"] == "ok"

        res = boom.sweep_idle_blobs(now=base_t, process_reader=lambda *_: "gone")
        assert res["done"] is True
        queued = [dict(r) for r in store.read("SELECT * FROM prog_boom_reclaim ORDER BY kind, path")]
        acct_reclaims = [r for r in queued if r["kind"] == "account_idle"]
        gath_reclaims = [r for r in queued if r["kind"] == "gathering"]
        assert [r["account_key"] for r in acct_reclaims] == ["q-idle"]
        assert sorted(Path(r["path"]).name for r in gath_reclaims) == [
            "gathering.json",
            "gathering.md",
            "threads.json",
        ]
        assert [Path(r["path"]).name for r in queued if r["kind"] == "scratch"] == ["cuts"]
    finally:
        store.close()


def test_no_chinese_dropped_room_exclusions():
    """no_chinese column & index column are dropped; exclusions come from Room.program/session; freestanding no_chinese without session exclusions refuses."""
    store, boom = _make_v3_store()
    try:
        cols = {row["name"] for row in store.read("PRAGMA table_info(prog_boom_runs)")}
        assert "no_chinese" not in cols
        assert "attempt_key" in cols
        assert "detail_dropped_at" in cols

        idx_cols = [row["name"] for row in store.read("PRAGMA index_info(prog_boom_runs_one_active)")]
        assert idx_cols == ["program_uuid", "account_key", "config_model", "config_effort", "config_policy"]

        # request_sha256 no longer accepts no_chinese
        with pytest.raises(TypeError):
            request_sha256(
                program_uuid=PROG_UUID,
                account_key="acct",
                mode="summary",
                config_model="m",
                config_effort="e",
                config_policy="p",
                no_chinese=True,  # type: ignore[call-arg]
            )

        class _RoomDouble:
            def program(self, handle: str, *, live: bool = True) -> dict[str, Any]:
                del live
                if handle == PROG_HANDLE:
                    return {"ok": True, "data": {"id": PROG_HANDLE, "excluded_families": ["deepseek", "qwen"]}}
                return {"ok": False, "error": {"code": "not_found", "message": handle}}

            def session(self, sid: str, *, live: bool = True) -> dict[str, Any]:
                del live
                if sid == "ses-with-excl":
                    return {"ok": True, "data": {"id": sid, "excluded_families": ["deepseek"]}}
                return {"ok": True, "data": {"id": sid, "excluded_families": None}}

        room = _RoomDouble()

        # Program exclusions come from Room.program(P)
        enq_prog = _enqueue_basic(boom, run_id="r-prog-excl", account_key="a-prog", is_standing=False, room=room)
        assert enq_prog["exclusions"] == ["deepseek", "qwen"]
        assert json.loads(enq_prog["run"]["detail_json"])["exclusions"] == ["deepseek", "qwen"]

        # Freestanding programless run with session excluded_families works
        free_uuid = "99999999-9999-9999-9999-999999999999"
        boom.register_program(free_uuid, "programless")
        enq_free = _enqueue_basic(
            boom,
            run_id="r-free-ok",
            program="programless",
            program_uuid=free_uuid,
            account_key="a-free",
            is_standing=False,
            caller_session="ses-with-excl",
            no_chinese=True,
            room=room,
        )
        assert enq_free["exclusions"] == ["deepseek"]

        # Freestanding no_chinese without declared session excluded_families refuses exclusions_require_program
        with pytest.raises(BoomError) as exc_info:
            _enqueue_basic(
                boom,
                run_id="r-free-refused",
                program="programless",
                program_uuid=free_uuid,
                account_key="a-free-2",
                is_standing=False,
                caller_session="ses-no-excl",
                no_chinese=True,
                room=room,
            )
        assert getattr(exc_info.value, "code", None) == "exclusions_require_program"
    finally:
        store.close()


# ------------------------------------------------------------------ Locked IDs (:328 — 9..15)


def test_claim_refuses_already_claimed_never_joins():
    """A second worker claiming a working run gets already_claimed (never joins); enqueue_run refuses active_run_exists."""
    store, boom = _make_v3_store()
    try:
        _enqueue_basic(boom, run_id="r-single", now=10_000.0)
        first = boom.claim_run("r-single", W1, now=10_001.0)
        assert first["status"] == "claimed" and first["form"] == "execute"

        second = boom.claim_run("r-single", W2, now=10_002.0)
        assert second["status"] == "already_claimed"
        assert second["run"]["owner_pid"] == W1["pid"]

        # Enqueueing another run for the same active slot raises BoomConflictError (never joins)
        with pytest.raises(BoomConflictError) as exc_info:
            _enqueue_basic(boom, run_id="r-dup", now=10_003.0)
        assert getattr(exc_info.value, "code", None) == "active_run_exists"
    finally:
        store.close()


def test_cutover_fails_nonterminal_null_owner_rows(capsys: pytest.CaptureFixture[str]):
    """Step 3 FK-safe rebuild fails pre-C7 non-terminal null-owner rows (owner/cutover) preserving pub metadata, FKs, and cohort count."""
    store = Store.memory()
    try:
        assert store.schema(SCHEMA_NAME, [BOOM_DDL, BOOM_INDEX_DDL]) == 2
        with store.write("prog") as tx:
            tx.execute(
                "INSERT INTO prog_boom_programs(program_uuid, program, updated_at) VALUES (?, ?, 100.0)",
                (PROG_UUID, PROG_HANDLE),
            )
            # 1. Pre-C7 null-owner publishing run with completed writer & pending pub -> cutover failed, recoverable!
            tx.execute(
                "INSERT INTO prog_boom_runs("
                "run_id, program_uuid, program, account_key, is_standing, request_sha256, mode, kind, state, "
                "config_model, config_effort, config_policy, no_chinese, writer_state, publication_state, "
                "generation_sha256, started_at, updated_at) "
                "VALUES ('r-cut-pub', ?, ?, 'a-pub', 1, 's1', 'summary', 'full', 'publishing', 'm', 'e', 'p', 1, "
                "'completed', 'pending', 'gen123', 100.0, 105.0)",
                (PROG_UUID, PROG_HANDLE),
            )
            # 2. Pre-C7 null-owner launching run -> cutover failed
            tx.execute(
                "INSERT INTO prog_boom_runs("
                "run_id, program_uuid, program, account_key, is_standing, request_sha256, mode, kind, state, "
                "config_model, config_effort, config_policy, no_chinese, started_at, updated_at) "
                "VALUES ('r-cut-launch', ?, ?, 'a-launch', 0, 's2', 'tools', 'focus', 'launching', 'm', 'e', 'p', 0, 101.0, 106.0)",
                (PROG_UUID, PROG_HANDLE),
            )
            # 3. Pre-C7 owned working run -> stays gathering
            tx.execute(
                "INSERT INTO prog_boom_runs("
                "run_id, program_uuid, program, account_key, is_standing, request_sha256, mode, kind, state, "
                "config_model, config_effort, config_policy, no_chinese, owner_pid, owner_start, owner_boot_id, "
                "started_at, updated_at) "
                "VALUES ('r-owned', ?, ?, 'a-owned', 0, 's3', 'summary', 'delta', 'gathering', 'm', 'e', 'p', 0, "
                "555, '666', 'boot-old', 102.0, 107.0)",
                (PROG_UUID, PROG_HANDLE),
            )
            tx.execute(
                "INSERT INTO prog_boom_accounts(program_uuid, program, account_key, is_standing, last_attempt_run_id) "
                "VALUES (?, ?, 'a-pub', 1, 'r-cut-pub')",
                (PROG_UUID, PROG_HANDLE),
            )
            tx.execute(
                "INSERT INTO prog_boom_operations(operation_id, run_id, program, request_sha256, created_at) "
                "VALUES ('op-cut', 'r-cut-pub', ?, 's1', 100.0)",
                (PROG_HANDLE,),
            )
            tx.execute(
                "INSERT INTO prog_boom_waiters(run_id, pid, start_token, boot_id, registered_at) "
                "VALUES ('r-owned', 999, '777', 'boot-old', 102.0)",
            )

        report = Boom.ensure_with_report(store)
        captured = capsys.readouterr()
        assert report == {"version": 4, "cutover_failed_null_owner_runs": 2}
        assert "failed 2 pre-C7 non-terminal null-owner run(s)" in captured.err

        schema_row = store.read(
            "SELECT version, min_writer_version, min_reader_version FROM engine_schema WHERE name = ?",
            (SCHEMA_NAME,),
        )[0]
        assert (schema_row["version"], schema_row["min_writer_version"], schema_row["min_reader_version"]) == (4, 4, 4)
        assert SCHEMA_CODE_VERSIONS["prog.boom"] == (4, "kept")

        r_pub = Boom.read_run(store, "r-cut-pub")
        assert r_pub["state"] == "failed"
        assert r_pub["failed_stage"] == "owner"
        assert r_pub["error_code"] == "cutover"
        assert r_pub["writer_state"] == "completed"
        assert r_pub["publication_state"] == "pending"
        assert r_pub["generation_sha256"] == "gen123"
        assert r_pub["owner_pid"] is None

        r_launch = Boom.read_run(store, "r-cut-launch")
        assert r_launch["state"] == "failed" and r_launch["error_code"] == "cutover"

        r_owned = Boom.read_run(store, "r-owned")
        assert r_owned["state"] == "gathering" and r_owned["owner_pid"] == 555

        # FKs & child rows intact, staging tables dropped
        assert store.read("SELECT last_attempt_run_id FROM prog_boom_accounts WHERE account_key='a-pub'")[0][0] == "r-cut-pub"
        assert len(store.read("SELECT * FROM prog_boom_operations")) == 1
        assert len(store.read("SELECT * FROM prog_boom_waiters")) == 1
        assert store._run("PRAGMA foreign_key_check").fetchall() == []
        for bak in ("prog_boom_runs_v3_bak", "prog_boom_accounts_refs_v3_bak", "prog_boom_waiters_v3_bak", "prog_boom_operations_v3_bak"):
            assert store.read(f"PRAGMA table_info({bak})") == []

        # Cutover-failed completed-writer run is immediately claimable by Form 2 recover_publish!
        boom = Boom(store, clock=lambda: 200.0)
        rec = boom.claim_run("r-cut-pub", W2, now=200.0)
        assert rec["status"] == "claimed" and rec["form"] == "recover_publish"
    finally:
        store.close()


def test_working_states_only_check_preserves_terminal_null_owner_cohorts():
    """Pre-C7 terminal null-owner rows (ready, failed, cancelled) stay untouched across Step 3 and remain valid under v3 CHECK."""
    store = Store.memory()
    try:
        assert store.schema(SCHEMA_NAME, [BOOM_DDL, BOOM_INDEX_DDL]) == 2
        with store.write("prog") as tx:
            tx.execute(
                "INSERT INTO prog_boom_programs(program_uuid, program, updated_at) VALUES (?, ?, 100.0)",
                (PROG_UUID, PROG_HANDLE),
            )
            for rid, state, pub_state in [
                ("r-hist-ready", "ready", "published"),
                ("r-hist-failed", "failed", "failed"),
                ("r-hist-cancelled", "cancelled", "pending"),
            ]:
                tx.execute(
                    "INSERT INTO prog_boom_runs("
                    "run_id, program_uuid, program, account_key, is_standing, request_sha256, mode, kind, state, "
                    "config_model, config_effort, config_policy, no_chinese, publication_state, "
                    "started_at, updated_at, finished_at) "
                    "VALUES (?, ?, ?, 'acct', 0, 's', 'summary', 'full', ?, 'm', 'e', 'p', 0, ?, 50.0, 55.0, 55.0)",
                    (rid, PROG_UUID, PROG_HANDLE, state, pub_state),
                )

        report = Boom.ensure_with_report(store)
        assert report == {"version": 4, "cutover_failed_null_owner_runs": 0}
        for rid, state in [("r-hist-ready", "ready"), ("r-hist-failed", "failed"), ("r-hist-cancelled", "cancelled")]:
            row = Boom.read_run(store, rid)
            assert row["state"] == state
            assert row["owner_pid"] is None
            assert row["error_code"] is None
            assert row["version"] == 1
    finally:
        store.close()


def test_publication_recorded_after_external_write_repeat_converges(tmp_path: Path):
    """Crash in publishing after external write -> drive_step owner_died -> recover_publish repeats write -> converges cleanly."""
    db_path = tmp_path / "engine.sqlite3"
    cfg = _write_boom_config(tmp_path, 86400)
    store, boom = _make_v3_store(db_path)
    try:
        _enqueue_basic(boom, run_id="r-conv", now=10_000.0)
        assert boom.claim_run("r-conv", W1, now=10_001.0)["status"] == "claimed"
        assert boom.record_stage(
            "r-conv",
            owner_witness=W1,
            state="publishing",
            writer_state="completed",
            generation_sha256="dd" * 32,
            now=10_002.0,
        )["status"] == "ok"

        # Worker 1 wrote local blob externally, then died BEFORE publish_account committed
        body_file = tmp_path / "body.md"
        body_file.write_text("# Published Body\n", encoding="utf-8")
        body_sha = hashlib.sha256(body_file.read_bytes()).hexdigest()

        # drive_step detects W1 gone, marks failed/owner_died preserving publication_state='pending', and invokes worker
        def _recover_worker(cmd: list[str]) -> int:
            rid = cmd[-1]
            c = boom.claim_run(rid, W2, now=10_011.0)
            assert c["status"] == "claimed" and c["form"] == "recover_publish"
            # Repeat external write idempotently, then commit publish_account under W2
            body_file.write_text("# Published Body\n", encoding="utf-8")
            pub = boom.publish_account(
                rid,
                owner_witness=W2,
                body_path=str(body_file),
                body_sha256=body_sha,
                published_model="gpt-5",
                now=10_012.0,
            )
            assert pub["status"] == "ok" and pub["published"] is True
            return 0

        step = boom.drive_step(
            now=10_010.0,
            config_path=cfg,
            process_reader=lambda *_: "gone",
            worker_runner=_recover_worker,
            root=tmp_path / "root",
            scratch=tmp_path / "scratch",
        )
        assert step["ok"] is True
        assert step["failed_dead_owners"] == ["r-conv"]
        assert step["workers"][0]["form"] == "recover_publish"

        final_run = Boom.read_run(store, "r-conv")
        assert final_run["state"] == "ready"
        assert final_run["publication_state"] == "published"
        assert final_run["error_code"] is None
        assert final_run["owner_pid"] == W2["pid"]
        from engine.room import Room
        assert Room(store).boom(PROG_UUID, account_key="standing")["data"]["account"]["published_run_id"] == "r-conv"

        # Late Worker 1 attempt is refused already_terminal
        late = boom.publish_account(
            "r-conv", owner_witness=W1, body_path=str(body_file), body_sha256=body_sha, now=10_015.0
        )
        assert late["status"] == "already_terminal"
    finally:
        store.close()


def test_terminal_transitions_touch_boom_wake_after_commit(tmp_path: Path):
    """Every terminal transition touches 0-byte boom.wake strictly AFTER SQLite COMMIT is visible to another reader."""
    db_path = tmp_path / "engine.sqlite3"
    wake_path = tmp_path / "boom.wake"
    cfg = _write_boom_config(tmp_path, 86400)
    store = Store.open(db_path, create=True)
    try:
        assert Boom.ensure(store) == 4
        observed_states_at_wake: list[tuple[str, str]] = []
        expected_run_id = [""]

        def _verify_post_commit_wake(store_path: Path | None) -> None:
            assert store_path == db_path
            # Open a SEPARATE read-only connection inside the wake hook to prove COMMIT already happened!
            with Store.reader(db_path) as reader:
                row = Boom.read_run(reader, expected_run_id[0])
                assert row is not None
                assert row["state"] in boom_mod.TERMINAL_STATES | {"queued"}
                observed_states_at_wake.append((expected_run_id[0], row["state"]))
            # Perform the real 0-byte touch too
            fd = os.open(wake_path, os.O_CREAT | os.O_WRONLY | os.O_CLOEXEC, 0o644)
            try:
                os.utime(fd, None)
            finally:
                os.close(fd)

        boom = Boom(store, clock=lambda: 10_000.0, wake_hook=_verify_post_commit_wake)
        boom.register_program(PROG_UUID, PROG_HANDLE)

        # Enqueue rings after COMMIT; claim and ordinary progress do not ring.
        expected_run_id[0] = "r-pub"
        _enqueue_basic(boom, run_id="r-pub", account_key="a1", is_standing=False)
        enqueue_wake = wake_path.stat().st_mtime_ns
        assert boom.claim_run("r-pub", W1)["status"] == "claimed"
        assert boom.record_stage("r-pub", owner_witness=W1, state="publishing")["status"] == "ok"
        assert observed_states_at_wake == [("r-pub", "queued")]
        assert wake_path.stat().st_mtime_ns == enqueue_wake

        # 1. publish_account -> ready
        expected_run_id[0] = "r-pub"
        assert boom.publish_account(
            "r-pub", owner_witness=W1, body_path=str(tmp_path / "b.md"), body_sha256="aa" * 32
        )["status"] == "ok"

        # 2. finish_no_generation -> ready
        expected_run_id[0] = "r-nogen"
        _enqueue_basic(boom, run_id="r-nogen", account_key="a2", is_standing=False)
        assert boom.claim_run("r-nogen", W1)["status"] == "claimed"
        expected_run_id[0] = "r-nogen"
        assert boom.finish_no_generation("r-nogen", owner_witness=W1, reason="unchanged")["status"] == "ok"

        # 3. fail_run -> failed
        expected_run_id[0] = "r-fail"
        _enqueue_basic(boom, run_id="r-fail", account_key="a3", is_standing=False)
        assert boom.claim_run("r-fail", W1)["status"] == "claimed"
        expected_run_id[0] = "r-fail"
        assert boom.fail_run(
            "r-fail", owner_witness=W1, failed_stage="writer", error_code="err", error_detail="boom"
        )["status"] == "ok"

        # 4. cancel_run -> cancelled
        expected_run_id[0] = "r-cancel"
        _enqueue_basic(boom, run_id="r-cancel", account_key="a4", is_standing=False)
        expected_run_id[0] = "r-cancel"
        assert boom.cancel_run("r-cancel", reason="stop")["status"] == "ok"

        # 5. drive_step dead owner -> failed
        expected_run_id[0] = "r-dead"
        _enqueue_basic(boom, run_id="r-dead", account_key="a5", is_standing=False)
        assert boom.claim_run("r-dead", W1)["status"] == "claimed"
        expected_run_id[0] = "r-dead"
        boom.drive_step(
            now=10_050.0,
            config_path=cfg,
            process_reader=lambda *_: "gone",
            worker_runner=lambda cmd: 0,
            root=tmp_path / "root",
            scratch=tmp_path / "scratch",
        )

        assert observed_states_at_wake == [
            ("r-pub", "queued"),
            ("r-pub", "ready"),
            ("r-nogen", "queued"),
            ("r-nogen", "ready"),
            ("r-fail", "queued"),
            ("r-fail", "failed"),
            ("r-cancel", "queued"),
            ("r-cancel", "cancelled"),
            ("r-dead", "queued"),
            ("r-dead", "failed"),
        ]
        assert wake_path.exists() and wake_path.stat().st_size == 0
    finally:
        store.close()


def test_boom_wake_touch_oserror_keeps_commit_raises_wake_signal_error_exits_nonzero(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch,
):
    """When touching boom.wake fails with OSError, SQLite keeps the committed terminal row, Boom raises BoomWakeSignalError, and oc_boom exits non-zero."""
    db_path = tmp_path / "engine.sqlite3"
    cfg = _write_boom_config(tmp_path, 86400)
    store, boom = _make_v3_store(db_path)
    try:
        # Part A: direct fail_run raises BoomWakeSignalError while keeping SQLite commit durable
        _enqueue_basic(boom, run_id="r-wake-err-1", account_key="a1", is_standing=False, now=10_000.0)
        assert boom.claim_run("r-wake-err-1", W1, now=10_001.0)["status"] == "claimed"
        # Break the real doorbell only after enqueue has committed and rung.
        (tmp_path / "boom.wake").unlink()
        (tmp_path / "boom.wake").mkdir()
        with pytest.raises(BoomWakeSignalError) as exc_info:
            boom.fail_run(
                "r-wake-err-1",
                owner_witness=W1,
                failed_stage="writer",
                error_code="writer_err",
                error_detail="detail",
                now=10_002.0,
            )
        err = exc_info.value
        assert isinstance(err, BoomError) and isinstance(err, OSError)
        assert err.code == "boom_wake_signal_failed"
        with Store.reader(db_path) as reader:
            committed = Boom.read_run(reader, "r-wake-err-1")
            assert committed is not None and committed["state"] == "failed" and committed["error_code"] == "writer_err"

        # Part B: oc_boom step hits BoomWakeSignalError on dead owner -> keeps commit, prints visibly, exits 1
        (tmp_path / "boom.wake").rmdir()
        _enqueue_basic(boom, run_id="r-wake-err-2", account_key="a2", is_standing=False, now=10_003.0)
        assert boom.claim_run("r-wake-err-2", W1, now=10_004.0)["status"] == "claimed"
    finally:
        store.close()

    original_touch = Boom._touch_boom_wake

    def break_after_commit(authority):
        # The actual watch has armed before this post-COMMIT effect.
        (tmp_path / "boom.wake").unlink()
        (tmp_path / "boom.wake").mkdir()
        original_touch(authority)

    monkeypatch.setattr(Boom, "_touch_boom_wake", break_after_commit)
    rc = oc_boom.main(
        ["step", "--config", str(cfg), "--root", str(tmp_path / "root"), "--scratch", str(tmp_path / "scratch")],
        store_factory=lambda: Store.open(db_path),
        process_reader=lambda *_: "gone",
        worker_runner=lambda cmd: 0,
    )
    captured = capsys.readouterr()
    assert rc == 1
    assert "boom_wake_signal_failed" in captured.err
    with Store.reader(db_path) as reader:
        row2 = Boom.read_run(reader, "r-wake-err-2")
        assert row2 is not None and row2["state"] == "failed" and row2["error_code"] == "owner_died"


def test_detail_retention_keeps_published_and_newest(tmp_path: Path):
    """drop_expired_details clears expired terminal detail_json/coverage_detail_json (setting detail_dropped_at, preserving attempt_key) while keeping newest published run AND newest run."""
    cfg = _write_boom_config(tmp_path, 3600)
    store, boom = _make_v3_store()
    try:
        # Four old runs on one account (all finished_at < now - 3600):
        # 1. r-old-pub: published at t=1000 -> DROPPED (superseded by r-new-pub)
        # 2. r-old-fail: failed at t=2000 -> DROPPED (not published, not newest)
        # 3. r-new-pub: published at t=3000 -> KEPT (newest published run!)
        # 4. r-newest-fail: failed at t=4000 -> KEPT (newest run overall!)
        for rid, t, outcome in [
            ("r-old-pub", 1000.0, "pub"),
            ("r-old-fail", 2000.0, "fail"),
            ("r-new-pub", 3000.0, "pub"),
            ("r-newest-fail", 4000.0, "fail"),
        ]:
            _enqueue_basic(
                boom,
                run_id=rid,
                account_key="acct-ret",
                is_standing=True,
                now=t,
                detail={"blob": f"heavy-{rid}"},
            )
            assert boom.claim_run(rid, W1, now=t + 1)["status"] == "claimed"
            assert boom.record_stage(
                rid,
                owner_witness=W1,
                state="publishing",
                attempt_key=f"boom:{rid}:write:1",
                coverage_detail={"sections": [rid]},
                now=t + 2,
            )["status"] == "ok"
            if outcome == "pub":
                assert boom.publish_account(
                    rid,
                    owner_witness=W1,
                    body_path=str(tmp_path / f"{rid}.md"),
                    body_sha256="ee" * 32,
                    now=t + 3,
                )["status"] == "ok"
            else:
                assert boom.fail_run(
                    rid,
                    owner_witness=W1,
                    failed_stage="writer",
                    error_code="err",
                    error_detail="failed",
                    set_cooldown=False,
                    now=t + 3,
                )["status"] == "ok"

        now_ts = 20_000.0
        res = boom.drop_expired_details(now=now_ts, config_path=cfg)
        assert res["examined"] == 4
        assert res["dropped"] == 2
        assert res["kept_protected"] == 2

        for dropped_id in ("r-old-pub", "r-old-fail"):
            row = Boom.read_run(store, dropped_id)
            assert row["detail_json"] == "{}"
            assert row["coverage_detail_json"] is None
            assert row["detail_dropped_at"] == now_ts
            # Typed top-level attempt_key MUST survive detail retention!
            assert row["attempt_key"] == f"boom:{dropped_id}:write:1"

        for kept_id in ("r-new-pub", "r-newest-fail"):
            row = Boom.read_run(store, kept_id)
            assert json.loads(row["detail_json"])["blob"] == f"heavy-{kept_id}"
            assert json.loads(row["coverage_detail_json"]) == {"sections": [kept_id]}
            assert row["detail_dropped_at"] is None
    finally:
        store.close()


# ------------------------------------------------------------------ Locked IDs (:330 — 16..17)


def test_retention_methods_read_i9_no_proc_witness(tmp_path: Path):
    """boom.py imports engine.state.process.read_process (zero proc_witness); prune_runs_step, sweep_idle_blobs, and _account_idle_eligible delete waiters ONLY on 'gone' and hold 'alive' and 'not known'."""
    source = (SCRIPTS / "engine" / "prog" / "boom.py").read_text(encoding="utf-8")
    assert "proc_witness" not in source
    assert "witness_matches" not in source
    tree = ast.parse(source)
    imported_modules = {
        node.module for node in ast.walk(tree) if isinstance(node, ast.ImportFrom) and node.module
    }
    assert "state.process" in imported_modules

    store, boom = _make_v3_store()
    boom._root = tmp_path / "root"
    try:
        old_t = 1_000.0
        now_t = old_t + RUN_RETENTION_SECONDS + 3600.0

        for rid, acct, pid in [("r-w-alive", "a-alive", 101), ("r-w-unk", "a-unk", 202), ("r-w-gone", "a-gone", 303)]:
            _enqueue_basic(boom, run_id=rid, account_key=acct, is_standing=False, now=old_t)
            assert boom.claim_run(rid, W1, now=old_t + 1)["status"] == "claimed"
            assert boom.fail_run(
                rid, owner_witness=W1, failed_stage="writer", error_code="err", error_detail="old",
                set_cooldown=False, now=old_t + 2,
            )["status"] == "ok"
            # Unlink account's last_attempt_run_id so prune_runs_step can examine the old run
            with store.write("prog") as tx:
                tx.execute(
                    "UPDATE prog_boom_accounts SET last_attempt_run_id = NULL WHERE program_uuid=? AND account_key=?",
                    (PROG_UUID, acct),
                )
            boom.register_waiter(rid, pid, "1000", "boot-1", now=old_t + 3)

        states = {101: "alive", 202: "not known", 303: "gone"}
        reader = lambda pid, start, boot: states[pid]

        # 1. _account_idle_eligible holds alive & not known, allows gone (pruning gone waiter)
        acct_alive = store.read("SELECT * FROM prog_boom_accounts WHERE account_key='a-alive'")[0]
        acct_unk = store.read("SELECT * FROM prog_boom_accounts WHERE account_key='a-unk'")[0]
        acct_gone = store.read("SELECT * FROM prog_boom_accounts WHERE account_key='a-gone'")[0]
        assert boom._account_idle_eligible(dict(acct_alive), now_t, process_reader=reader) is False
        assert boom._account_idle_eligible(dict(acct_unk), now_t, process_reader=reader) is False
        assert boom._account_idle_eligible(dict(acct_gone), now_t, process_reader=reader) is True
        # Waiters for alive & unknown remain intact; gone waiter was deleted
        waiter_pids = {r["pid"] for r in store.read("SELECT pid FROM prog_boom_waiters")}
        assert waiter_pids == {101, 202}

        # Re-register gone waiter to verify sweep_idle_blobs & prune_runs_step independently
        boom.register_waiter("r-w-gone", 303, "1000", "boot-1", now=old_t + 3)
        sweep = boom.sweep_idle_blobs(now=now_t, process_reader=reader)
        assert any("a-gone" in item for item in sweep["did"])
        assert not any("a-alive" in item or "a-unk" in item for item in sweep["did"])
        assert {r["pid"] for r in store.read("SELECT pid FROM prog_boom_waiters")} == {101, 202}

        boom.register_waiter("r-w-gone", 303, "1000", "boot-1", now=old_t + 3)
        pruned = boom.prune_runs_step(now=now_t, process_reader=reader)
        assert pruned.deleted == 1
        assert Boom.read_run(store, "r-w-gone") is None
        assert Boom.read_run(store, "r-w-alive") is not None
        assert Boom.read_run(store, "r-w-unk") is not None
        assert {r["pid"] for r in store.read("SELECT pid FROM prog_boom_waiters")} == {101, 202}
    finally:
        store.close()


def test_step_and_current_boot_id_deleted():
    """Boom.step, Boom._current_boot_id, BoomNotMigrated, boom_migrate.py, and oc.sh boom migrate are deleted."""
    assert not hasattr(Boom, "step")
    assert not hasattr(Boom, "_current_boot_id")
    assert not hasattr(Boom, "is_migrated")
    assert not hasattr(Boom, "require_migrated")
    assert not hasattr(Boom, "mark_migrated")
    assert not hasattr(boom_mod, "BoomNotMigrated")
    assert not hasattr(prog_pkg, "BoomNotMigrated")
    assert hasattr(prog_pkg, "BoomWakeSignalError")
    assert not (SCRIPTS / "engine" / "prog" / "boom_migrate.py").exists()
    assert not (SCRIPTS / "test_w4c_boom_migrate_reclaim.py").exists()
    with pytest.raises(SystemExit) as exc_info:
        oc_boom.main(["migrate"])
    assert exc_info.value.code != 0


# ------------------------------------------------------------------ Additional contract & integration checks


def test_missing_or_invalid_boom_config_refuses_no_default(tmp_path: Path):
    """Missing config/boom.json or missing/invalid boom_detail_retention_s refuses loudly with zero code default."""
    with pytest.raises(BoomConfigError) as missing_exc:
        load_boom_config(tmp_path / "does-not-exist.json")
    assert missing_exc.value.code == "boom_retention_unconfigured"

    empty_obj = tmp_path / "empty.json"
    empty_obj.write_text("{}", encoding="utf-8")
    with pytest.raises(BoomConfigError) as nokey_exc:
        load_boom_config(empty_obj)
    assert nokey_exc.value.code == "boom_retention_unconfigured"

    for idx, bad_val in enumerate([0, -10, True, "86400", None, []]):
        p = tmp_path / f"bad-{idx}.json"
        p.write_text(json.dumps({"boom_detail_retention_s": bad_val}), encoding="utf-8")
        with pytest.raises(BoomConfigError):
            load_boom_config(p)

    # drive_step refuses loudly when config is missing
    store, boom = _make_v3_store()
    try:
        with pytest.raises(BoomConfigError):
            boom.drive_step(now=10_000.0, config_path=tmp_path / "absent.json")
    finally:
        store.close()


def test_question_ready_and_write_question_no_swallow(tmp_path: Path):
    """_question_ready returns False ONLY on FileNotFoundError (raising on corrupt JSON); _write_question never coerces unreadable body_path to ''."""
    missing = tmp_path / "missing.json"
    assert Boom._question_ready(missing) is False

    corrupt = tmp_path / "corrupt.json"
    corrupt.write_text("{not valid json", encoding="utf-8")
    with pytest.raises(ValueError):
        Boom._question_ready(corrupt)

    malformed = tmp_path / "malformed.json"
    malformed.write_text(json.dumps({"question": "q"}), encoding="utf-8")
    with pytest.raises(BoomAnswerError):
        Boom._question_ready(malformed)

    store, boom = _make_v3_store()
    try:
        bad_account = {
            "program_uuid": PROG_UUID,
            "program": PROG_HANDLE,
            "account_key": "q1",
            "hint": "What changed?",
            "body_path": str(tmp_path / "missing-body.md"),
            "published_at": 100.0,
            "is_partial": 0,
            "detail_json": "{}",
        }
        with pytest.raises(FileNotFoundError):
            boom._write_question(tmp_path / "out.json", bad_account, "rec123")
    finally:
        store.close()


def test_real_store_oc_view_run_integration(tmp_path: Path):
    """End-to-end real Store + real Boom passed directly into Unit 9 9b oc_view_run.claim_and_run (recover_publish + post-COMMIT boom.wake)."""
    db_path = tmp_path / "engine.sqlite3"
    root = tmp_path / "view-summaries"
    scratch = tmp_path / "boom-scratch"
    store, boom = _make_v3_store(db_path)
    try:
        cache = oc_view_cache.Cache(PROG_UUID, root=root, scratch=scratch)
        run_id = "r-real-9b"
        _enqueue_basic(
            boom,
            run_id=run_id,
            account_key="standing",
            is_standing=True,
            mode="summary",
            kind="full",
            now=10_000.0,
            detail={
                "configuration": {"model": "gpt-5", "effort": "high", "policy": "standard"},
                "scratch": str(scratch / run_id),
            },
        )
        assert boom.claim_run(run_id, W1, now=10_001.0)["status"] == "claimed"

        run_scratch = scratch / run_id
        run_scratch.mkdir(parents=True, exist_ok=True)
        draft_path = run_scratch / "generation.json"
        draft_payload = {
            "account": {
                "status": "ready",
                "text": "# Real Store Integration Account\n\nVerified end-to-end.\n",
                "model": "gpt-5",
                "effort": "high",
                "seconds": 4.2,
                "at": 10_002.0,
            },
            "bundle": {"coverage": {"status": "complete"}},
            "packet": None,
            "base": None,
        }
        draft_bytes = json.dumps(draft_payload).encode("utf-8")
        draft_path.write_bytes(draft_bytes)
        draft_sha = hashlib.sha256(draft_bytes).hexdigest()

        assert boom.record_stage(
            run_id,
            owner_witness=W1,
            state="publishing",
            attempt_key=f"boom:{run_id}:write:1",
            writer_state="completed",
            generation_path=str(draft_path),
            generation_sha256=draft_sha,
            now=10_002.0,
        )["status"] == "ok"
        assert boom.fail_run(
            run_id,
            owner_witness=W1,
            failed_stage="owner",
            error_code="owner_died",
            error_detail="owner exited before commit",
            set_cooldown=False,
            now=10_003.0,
        )["status"] == "ok"

        my_witness = capture_witness(os.getpid())
        assert my_witness is not None

        from engine.room import Room
        outcome = view_run.claim_and_run(
            run_id,
            cache=cache,
            root=root,
            scratch=scratch,
            boom=boom,
            room=Room(store),
            witness=my_witness,
            clock=lambda: 10_010.0,
        )
        assert outcome["status"] == "claimed"
        assert outcome["form"] == "recover_publish"
        assert outcome["exit_code"] == 0

        final_row = Boom.read_run(store, run_id)
        assert final_row["state"] == "ready"
        assert final_row["publication_state"] == "published"
        assert final_row["owner_pid"] == my_witness["pid"]
        assert final_row["attempt_key"] == f"boom:{run_id}:write:1"
        assert (tmp_path / "boom.wake").exists()
        from engine.room import Room
        assert Room(store).boom(PROG_UUID, account_key="standing")["data"]["account"]["published_run_id"] == run_id
    finally:
        store.close()


def test_oc_boom_cli_step_and_reclaim(tmp_path: Path, capsys: pytest.CaptureFixture[str]):
    """oc_boom.main supports step --json, reclaim --json, and exits 75 on StaleBuildError."""
    db_path = tmp_path / "engine.sqlite3"
    cfg = _write_boom_config(tmp_path, 86400)
    store, _boom = _make_v3_store(db_path)
    store.close()

    rc_step = oc_boom.main(
        ["step", "--config", str(cfg), "--root", str(tmp_path / "r"), "--scratch", str(tmp_path / "s"), "--json"],
        store_factory=lambda: Store.open(db_path),
    )
    out_step = json.loads(capsys.readouterr().out)
    assert rc_step == 0 and out_step["ok"] is True

    rc_reclaim = oc_boom.main(
        ["reclaim", "--root", str(tmp_path / "r"), "--scratch", str(tmp_path / "s"), "--json"],
        store_factory=lambda: Store.open(db_path),
    )
    out_reclaim = json.loads(capsys.readouterr().out)
    assert rc_reclaim == 0 and out_reclaim["ok"] is True

    def _stale_open() -> Store:
        raise StaleBuildError("prog.boom", 99, 3)

    rc_stale = oc_boom.main(["step", "--config", str(cfg), "--json"], store_factory=_stale_open)
    out_stale = json.loads(capsys.readouterr().out)
    assert rc_stale == 75 and out_stale["code"] == "stale_build"


# ------------------------------------------------------------------ C4 config, systemd unit pair, and registry checks


def test_committed_boom_config_valid_and_matches_contract():
    """Committed config/boom.json loads via default load_boom_config() with exact Desk D-779 value 86400."""
    cfg_path = SCRIPTS.parent / "config" / "boom.json"
    assert cfg_path.is_file()
    raw = json.loads(cfg_path.read_text(encoding="utf-8"))
    assert raw == {"boom_detail_retention_s": 86400}
    loaded = load_boom_config()
    assert loaded["boom_detail_retention_s"] == 86400.0
    assert Path(loaded["config_path"]).resolve() == cfg_path.resolve()


def test_oc_boom_systemd_unit_pair_and_registry():
    """oc-boom.{service,timer} carry locked U8-P1/U8-P14 directives, exact CQ-O3-2 literal/basis, and ONE field_ownership.toml [[units]] row."""
    service_path = SCRIPTS / "systemd" / "oc-boom.service"
    timer_path = SCRIPTS / "systemd" / "oc-boom.timer"
    registry_path = SCRIPTS.parent / "config" / "field_ownership.toml"

    service_text = service_path.read_text(encoding="utf-8")
    service_lines = [line.strip() for line in service_text.splitlines()]
    for required in (
        "ConditionPathExists=!/var/lib/oc-tripwire/halt.lock",
        "Type=oneshot",
        "User=@USER@",
        "Group=@USER@",
        "KillMode=control-group",
        'ExecStart=/bin/bash "@OC_SH@" boom step',
        'ExecStopPost=/bin/bash "@OC_SH@" engine stopped',
        "TimeoutStartSec=21540",
        "TimeoutStopSec=21540",
    ):
        assert required in service_lines, f"missing required directive {required!r} in oc-boom.service"
    assert "PYTHONPATH" not in service_text
    assert "infinity" not in service_text.lower()

    expected_basis = (
        "# 478 ready Boom runs; 4 excluded as not healthy execution "
        "(b046994f 152755.7 s, a5e3e0c1 53834.0 s, 5a6b80cd 50068.4 s, 576b7be1 41583.7 s: waiting, not running; Desk D-782); "
        "longest healthy 10769.9 s (run 01715cc3, 2026-12-05 00:58 UTC); twice that, 21540 s > 3600 s floor; U8-P14"
    )
    timeout_start_idx = service_lines.index("TimeoutStartSec=21540")
    assert timeout_start_idx > 0 and service_lines[timeout_start_idx - 1] == expected_basis
    assert service_lines[timeout_start_idx + 1] == "TimeoutStopSec=21540"

    timer_text = timer_path.read_text(encoding="utf-8")
    timer_lines = [line.strip() for line in timer_text.splitlines()]
    for required in (
        "OnBootSec=1min",
        "OnUnitActiveSec=1min",
        "Persistent=false",
        "WantedBy=timers.target",
    ):
        assert required in timer_lines, f"missing required directive {required!r} in oc-boom.timer"

    registry = tomllib.loads(registry_path.read_text(encoding="utf-8"))
    boom_units = [row for row in registry.get("units", []) if row.get("unit") == "oc-boom.service"]
    assert boom_units == [
        {
            "unit": "oc-boom.service",
            "owner_unit": "unit8",
            "manager": "system",
            "class": "timer_job",
            "timer": "oc-boom.timer",
            "halt_class": "pause",
        }
    ]
    boom_actors = [row for row in registry.get("non_session_actors", []) if row.get("id") == "job:oc-boom"]
    assert len(boom_actors) == 1 and boom_actors[0]["unit"] == "oc-boom.service"
