"""Boom execution contracts over real private Store, Room and Boom owners.

Native question execution and one-attempt failures are covered in the cleanup
contract tests; real child-lane and retained-generation sequences live there too.
No permissive Room or Boom replacement participates in these checks.
"""
from __future__ import annotations

import asyncio
import os
import sqlite3

import pytest

import oc_view_research as research
import oc_view_run as view_run
from engine.state.process import capture_witness
from test_boom_cleanup_contract import NOW, PROGRAM, publish, request, world


def test_enqueue_queued_no_spawn(world, monkeypatch):
    import oc_client

    monkeypatch.setattr(
        oc_client, "oc_create_session",
        lambda **kwargs: pytest.fail("Enqueue must not start native work"),
    )
    monkeypatch.setenv("OPENCODE_SESSION_ID", "ses_boom_caller")
    run = request(world, hint="Exact queued question")
    actual = world.room.boom_run(run["runId"])["data"]
    assert actual["state"] == "queued"
    assert (actual["owner_pid"], actual["owner_start"], actual["owner_boot_id"]) == (None, None, None)
    assert actual["kind"] == "full" and actual["is_standing"] is False
    assert world.store.read("SELECT COUNT(*) AS n FROM sessions")[0]["n"] == 1


def test_owner_fence_refuses_late_writer(world):
    run = request(world)
    witness = capture_witness(os.getpid())
    assert world.boom.claim_run(run["runId"], witness)["status"] == "claimed"
    wrong = {**witness, "pid_start": str(int(witness["pid_start"]) + 1)}
    before = dict(world.store.read("SELECT * FROM prog_boom_runs")[0])
    with pytest.raises(view_run.OwnerLostError):
        view_run._stage(world.cache, run, witness=wrong, boom=world.boom, state="gathering")
    assert dict(world.store.read("SELECT * FROM prog_boom_runs")[0]) == before
    view_run._stage(world.cache, run, witness=witness, boom=world.boom, state="gathering")
    assert world.room.boom_run(run["runId"])["data"]["state"] == "gathering"


def test_dead_owner_publishing_recovers_and_converges(world, monkeypatch):
    monkeypatch.setenv("OPENCODE_SESSION_ID", "ses_boom_caller")
    run = request(world, hint="Recover exactly once")
    witness = capture_witness(os.getpid())
    assert world.boom.claim_run(run["runId"], witness)["status"] == "claimed"
    run = view_run._read_run_view(world.cache, run["runId"], room=world.room)
    scratch = world.tmp / "retained"
    scratch.mkdir()
    account = {
        "status": "ready", "text": "Retained exact answer.", "at": NOW,
        "model": None, "effort": None, "usage": {},
    }
    path, checksum = view_run._write_draft(scratch, account, {"coverage": {"status": "complete"}})
    view_run._stage(
        world.cache, run, witness=witness, boom=world.boom, state="generated",
        writer_state="completed", generation_path=path, generation_sha256=checksum,
    )
    world.boom.fail_run(
        run["runId"], owner_witness=witness, failed_stage="owner", error_code="owner_died",
        error_detail="Controlled owner loss after retained generation", now=NOW,
    )
    claim = world.boom.claim_run(run["runId"], witness)
    assert claim["status"] == "claimed" and claim["form"] == "recover_publish"
    result = asyncio.run(view_run.publish_claimed_run(
        run["runId"], witness, cache=world.cache, wf=None, boom=world.boom, room=world.room,
    ))
    assert result["state"] == "ready" and result["publicationState"] == "published"
    assert world.room.boom_answer(PROGRAM, run["runId"], root=world.cache.root)["data"]["record"]["answer"] == account["text"]
    before = dict(world.store.read("SELECT * FROM prog_boom_accounts")[0])
    assert world.boom.claim_run(run["runId"], witness)["status"] == "not_claimable"
    assert dict(world.store.read("SELECT * FROM prog_boom_accounts")[0]) == before


def test_retry_only_after_gone_or_close() -> None:
    """Stage completion requires I-9 process gone or an OpenCode closed row (flag or everyday park)."""
    assert research._seat_terminal_end({"id": "cc-1", "engine": "claude", "process": "alive"}) is None
    assert research._seat_terminal_end({"id": "cc-2", "engine": "claude", "process": "not known"}) is None
    assert research._seat_terminal_end({"id": "cc-3", "engine": "claude", "process": "gone"}) == {
        "phase": "gone", "category": "process_gone",
    }
    assert research._seat_terminal_end({"id": "agy-1", "engine": "antigravity", "process": "alive"}) is None
    assert research._seat_terminal_end({"id": "agy-2", "engine": "antigravity", "process": "gone"}) == {
        "phase": "gone", "category": "process_gone",
    }
    assert research._seat_terminal_end({
        "id": "ses_1", "engine": "opencode", "close_requested_at": None, "parked_reason": None,
    }) is None
    assert research._seat_terminal_end({
        "id": "ses_1i", "engine": "opencode", "close_requested_at": None, "parked_reason": "idle",
    }) is None
    assert research._seat_terminal_end({
        "id": "ses_2", "engine": "opencode", "close_requested_at": 1_700_000_500.0, "parked_reason": None,
    }) == {"phase": "gone", "category": "close_requested"}
    assert research._seat_terminal_end({
        "id": "ses_3", "engine": "opencode", "close_requested_at": None, "parked_reason": "everyday",
    }) == {"phase": "gone", "category": "parked_everyday"}


def test_working_states_only_check_accepts_terminal_null_owner_cohorts(world):
    queued = request(world)
    with pytest.raises(sqlite3.IntegrityError):
        with world.store.write("prog") as tx:
            tx.execute("UPDATE prog_boom_runs SET state='launching' WHERE run_id=?", (queued["runId"],))
    with pytest.raises(sqlite3.IntegrityError):
        with world.store.write("prog") as tx:
            tx.execute("UPDATE prog_boom_runs SET owner_pid=123 WHERE run_id=?", (queued["runId"],))
    publish(world, queued, "Actual published standing body")
    for terminal in ("ready", "failed", "cancelled"):
        with world.store.write("prog") as tx:
            tx.execute(
                "UPDATE prog_boom_runs SET state=?, owner_pid=NULL, owner_start=NULL, owner_boot_id=NULL "
                "WHERE run_id=?", (terminal, queued["runId"]),
            )
        actual = world.room.boom_run(queued["runId"])["data"]
        assert actual["state"] == terminal and actual["owner_pid"] is None
