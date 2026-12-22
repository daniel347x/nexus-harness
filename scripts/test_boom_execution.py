"""Boom execution contracts over real private Store, Room and Boom owners.

Native question execution and one-attempt failures are covered in the cleanup
contract tests; real child-lane and retained-generation sequences live there too.
No permissive Room or Boom replacement participates in these checks.
"""
from __future__ import annotations

import asyncio
import hashlib
import os
from pathlib import Path
import sqlite3
import threading
import time

import pytest

import oc_view_research as research
import oc_view_run as view_run
from engine.room import Room
from engine.state import (
    drain_write_modules,
    park_write_modules,
    resume_write_modules,
    sessions,
    start_write_modules,
)
from engine.state.process import capture_witness
from test_boom_cleanup_contract import NOW, PROGRAM, publish, request, world
from test_engine_login_f1 import _ok_preflight, _write_cfg
from test_engine_state_writers import _setup_cgroup
from test_lifecycle_core import _message, _primary
from test_u23_c2b_stop_and_room import _open_store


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


def test_retry_only_after_gone_or_stop() -> None:
    """Stage completion requires I-9 process gone or an OpenCode stopped row."""
    assert research._seat_terminal_end({"id": "cc-1", "engine": "claude", "process": "alive"}) is None
    assert research._seat_terminal_end({"id": "cc-2", "engine": "claude", "process": "not known"}) is None
    assert research._seat_terminal_end({"id": "cc-3", "engine": "claude", "process": "gone"}) == {
        "phase": "gone", "category": "process_gone",
    }
    assert research._seat_terminal_end({"id": "agy-1", "engine": "antigravity", "process": "alive"}) is None
    assert research._seat_terminal_end({"id": "agy-2", "engine": "antigravity", "process": "gone"}) == {
        "phase": "gone", "category": "process_gone",
    }
    # [ap:40QKKD] rev 5 §§2.1, 2.2, 4.1: OpenCode has running and stopped states, not park kinds.
    assert research._seat_terminal_end({
        "id": "ses_1", "engine": "opencode", "live_state": "running",
    }) is None
    assert research._seat_terminal_end({
        "id": "ses_2", "engine": "opencode", "live_state": "stopped",
    }) == {"phase": "stopped", "category": "stopped"}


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


# --------------------------------------------------------------------------- Stage-seat waiting & Core outcome proofs


_STAGE_BINDING = "stage-seat-test-binding"
_STAGE_BINDING_SHA = hashlib.sha256(_STAGE_BINDING.encode("utf-8")).hexdigest()


def _seat_env(engine: str, sid: str, *, generation: int = 1) -> dict[str, str]:
    if engine == "opencode":
        return {"OPENCODE_SESSION_ID": sid}
    prefix = "CC_CONTEXT" if engine == "claude" else "AGY_CONTEXT"
    return {
        f"{prefix}_EXECUTION_ID": sid,
        f"{prefix}_GENERATION": str(generation),
        f"{prefix}_BINDING": _STAGE_BINDING,
    }


def _open_stage_store(db_path: Path):
    store = _open_store(db_path)
    with store.write("neon_gate") as tx:
        tx.execute(
            "INSERT OR REPLACE INTO neon_gate (id, state, set_at, set_by, version) "
            "VALUES (1, 'open', '2026-12-21T00:00:00Z', 'test', 1)"
        )
    return store


def _start_stage_seat(store, tmp_path: Path, *, sid: str, engine: str, cfg: Path) -> dict[str, object]:
    witness = capture_witness(os.getpid())
    assert witness is not None
    core_row: dict[str, object] = {
        "id": sid,
        "engine": engine,
        "role": "worker",
        "program": None,
        "program_kind": "freestanding",
        "close_on_done": 1,
        "excluded_families": [],
        "requested_model": "antigravity/gemini-4-neon" if engine == "antigravity" else "anthropic/claude-opus-4-6",
    }
    if engine in ("claude", "antigravity"):
        core_row.update(
            generation=1,
            boot_id=witness["boot_id"],
            binding_sha256=_STAGE_BINDING_SHA,
            run_dir=str(tmp_path / f"run-{sid}"),
            cwd=str(tmp_path),
            effort="xhigh",
        )
    with store.write(start_write_modules()) as tx:
        sessions.start(
            tx,
            core_row=core_row,
            attested_peer="job:oc-boom",
            preflight=_ok_preflight(cfg) if engine == "claude" else None,
            now=NOW,
        )
    if engine in ("claude", "antigravity"):
        with store.write("state") as tx:
            sessions.confirm_model(
                tx,
                session=sid,
                generation=1,
                model=str(core_row["requested_model"]),
            )
            sessions.record_process(
                tx,
                session=sid,
                generation=1,
                pid=int(witness["pid"]),
                pid_start=int(witness["pid_start"]),
                spool=str(tmp_path / f"{sid}.spool"),
                run_scope=f"scope-{sid}" if engine == "antigravity" else None,
                now=NOW + 1,
            )
    return witness


def _pass_input(store, *, sid: str, seq: int, key: str, generation: int | None) -> int:
    with store.write("state") as tx:
        return _message(
            tx,
            key,
            sid,
            kind="steer" if seq == 1 else "answer",
            state="passed",
            passed_to=sid,
            passed_seq=seq,
            generation=generation,
            passed_at=NOW + seq,
        )


class _ObservingRoom(Room):
    """Real Room that records each live=False session projection without altering behavior."""

    def __init__(self, store) -> None:
        super().__init__(store)
        self._cond = threading.Condition()
        self.observed: list[dict[str, object]] = []

    def session(self, session_id: str, *, tx=None, live: bool = True) -> dict:
        ans = super().session(session_id, tx=tx, live=live)
        if tx is None and not live and ans.get("ok") and isinstance(ans.get("data"), dict):
            with self._cond:
                self.observed.append(dict(ans["data"]))
                self._cond.notify_all()
        return ans

    def wait_for(self, predicate, *, timeout: float = 5.0) -> bool:
        deadline = time.monotonic() + timeout
        with self._cond:
            while True:
                if any(predicate(row) for row in self.observed):
                    return True
                rem = deadline - time.monotonic()
                if rem <= 0:
                    return False
                self._cond.wait(timeout=rem)


@pytest.mark.parametrize("engine", ["claude", "antigravity", "opencode"])
def test_await_and_run_stage_seat_hold_across_waiting_pause_until_final_done(tmp_path: Path, engine: str) -> None:
    """Real Store + Room.open_state_watch: card --waiting holds await/run_stage_seat until final done."""
    cfg = _write_cfg(tmp_path)
    sid = f"stage-wait-{engine}"
    gen = None if engine == "opencode" else 1
    with _open_stage_store(tmp_path / f"{engine}-engine.sqlite3") as store:
        _start_stage_seat(store, tmp_path, sid=sid, engine=engine, cfg=cfg)
        m1 = _pass_input(store, sid=sid, seq=1, key=f"stage:{engine}:m1", generation=gen)

        scratch = tmp_path / f"scratch-{engine}"
        folder = research.attempt_folder(scratch, "answerer", 1)
        answer_path = folder / "answer.md"
        answer_path.write_text("early draft", encoding="utf-8")

        room = _ObservingRoom(store)
        run = {
            "runId": f"run-wait-{engine}",
            "programless": True,
            "exclusions": [],
            "scratch": str(scratch),
            "seats": {
                "answerer": [
                    {
                        "attempt": 1,
                        "attemptKey": research.attempt_key(f"run-wait-{engine}", "answerer", 1),
                        "attemptDir": str(folder),
                        "agent": "quick-neon-xhigh",
                        "model": "antigravity/gemini-4-neon",
                        "variant": "xhigh",
                        "session": sid,
                        "socket": "[ap:ANS001]",
                        "startedAt": NOW,
                        "end": None,
                        "deliverable": str(answer_path),
                        "reasons": [],
                    }
                ]
            },
        }
        checked = threading.Event()
        holder: dict[str, object] = {}

        async def _check(row: dict) -> str:
            checked.set()
            return Path(row["deliverable"]).read_text(encoding="utf-8")

        def _worker() -> None:
            try:
                holder["result"] = asyncio.run(
                    research.run_stage_seat(
                        run,
                        "answerer",
                        prepare=None,
                        start=None,
                        check=_check,
                        wf=None,
                        log=str(scratch / "stage.log"),
                        room=room,
                    )
                )
            except BaseException as exc:  # pragma: no cover - surfaced in assertion below
                holder["error"] = exc

        thread = threading.Thread(target=_worker, daemon=True)
        thread.start()

        assert room.wait_for(lambda r: r.get("stop_kind") is None), "waiter never completed initial Room.session read"

        # Seat pauses on a correlated ask with real sessions.stop(..., kind='waiting').
        sessions.stop(
            store,
            caller=sid,
            covers=m1,
            kind="waiting",
            env=_seat_env(engine, sid, generation=1),
            now=NOW + 10,
        )
        assert room.wait_for(lambda r: r.get("stop_kind") == "waiting"), "state.wake did not re-read waiting row"
        assert research._seat_terminal_end(room.session(sid, live=False)["data"]) is None

        # Confirm run_stage_seat stays parked rather than returning early with "early draft".
        thread.join(timeout=0.15)
        assert thread.is_alive(), f"run_stage_seat exited early on waiting: {holder!r}"
        assert not checked.is_set(), "check(row) must not read early draft while seat is waiting"

        # Correlated answer arrives (M2), answerer writes final answer and closes with kind='done'.
        m2 = _pass_input(store, sid=sid, seq=2, key=f"stage:{engine}:m2", generation=gen)
        answer_path.write_text("final answer after ask", encoding="utf-8")
        sessions.stop(
            store,
            caller=sid,
            covers=m2,
            kind="done",
            close=True,
            env=_seat_env(engine, sid, generation=1),
            now=NOW + 20,
        )

        thread.join(timeout=5.0)
        assert not thread.is_alive(), "run_stage_seat did not finish after kind='done'"
        assert "error" not in holder, f"unexpected error in run_stage_seat: {holder.get('error')!r}"
        row, value = holder["result"]
        assert row["end"] == {"phase": "done", "category": "done"}
        assert value == "final answer after ask"


@pytest.mark.parametrize("engine", ["antigravity", "opencode"])
def test_rule_c_idle_eviction_holds_waiting_seat_then_resumes_and_finishes(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    engine: str,
) -> None:
    """Rule C non-explicit act stop (explicit_closed IS NULL) holds await_stage_seat until due answer resumes it."""
    cfg = _write_cfg(tmp_path)
    sid = f"stage-rulec-{engine}"
    with _open_stage_store(tmp_path / f"rulec-{engine}.sqlite3") as store:
        witness = _start_stage_seat(store, tmp_path, sid=sid, engine=engine, cfg=cfg)
        m1 = _pass_input(store, sid=sid, seq=1, key=f"rulec:{engine}:m1", generation=None if engine == "opencode" else 1)
        sessions.stop(
            store,
            caller=sid,
            covers=m1,
            kind="waiting",
            env=_seat_env(engine, sid, generation=1),
            now=NOW + 10,
        )

        room = _ObservingRoom(store)
        holder: dict[str, object] = {}

        def _waiter() -> None:
            try:
                holder["end"] = research.await_stage_seat(sid, room=room)
            except BaseException as exc:  # pragma: no cover - surfaced in assertion below
                holder["error"] = exc

        thread = threading.Thread(target=_waiter, daemon=True)
        thread.start()
        assert room.wait_for(lambda r: r.get("stop_kind") == "waiting")
        thread.join(timeout=0.1)
        assert thread.is_alive(), f"await_stage_seat exited early on waiting before Rule C: {holder!r}"

        # Rule C idle eviction: cause='act', explicit_close=False.
        _setup_cgroup(tmp_path, monkeypatch, "oc-lifecycle")
        with store.write(park_write_modules()) as tx:
            sessions.mark_stopped(
                tx,
                session=sid,
                cause="act",
                explicit_close=False,
                actor="job:oc-lifecycle",
                env={},
                now=NOW + 910,
            )
        if engine == "antigravity":
            # Native Neon process exited and drained after Rule C stop: process == 'gone', ended_by_act == True.
            with store.write(drain_write_modules()) as tx:
                tx.execute(
                    "UPDATE sessions SET pid_start = ? WHERE id = ?",
                    (int(witness["pid_start"]) + 1, sid),
                )
                sessions.record_drained(tx, session=sid, generation=1, now=NOW + 911)

        assert room.wait_for(lambda r: r.get("ended_by_act") is True)
        evicted = room.session(sid, live=False)["data"]
        assert evicted["ended_by_act"] is True
        assert evicted["explicit_closed"] is None
        if engine == "antigravity":
            assert evicted["process"] == "gone"
        else:
            assert evicted["live_state"] == "stopped"
        assert research._seat_terminal_end(evicted) is None

        thread.join(timeout=0.15)
        assert thread.is_alive(), f"await_stage_seat exited early on Rule C idle eviction: {holder!r}"

        # Correlated answer arrives and ordinary wake resumes the seat (next_generation for Neon, mark_running for OpenCode).
        if engine == "antigravity":
            with store.write("state") as tx:
                due_m2 = _message(tx, f"rulec:{engine}:m2", sid, kind="answer", state="waiting", wake="now")
            with store.write(resume_write_modules()) as tx:
                sessions.next_generation(
                    tx,
                    session=sid,
                    expected_generation=1,
                    boot_id=str(witness["boot_id"]),
                    binding_sha256=_STAGE_BINDING_SHA,
                    attested_peer="job:oc-session-recover",
                    now=NOW + 920,
                )
            with store.write("state") as tx:
                sessions.record_process(
                    tx,
                    session=sid,
                    generation=2,
                    pid=int(witness["pid"]),
                    pid_start=int(witness["pid_start"]),
                    spool=str(tmp_path / f"{sid}-g2.spool"),
                    run_scope=f"scope-{sid}-g2",
                    now=NOW + 921,
                )
                tx.execute(
                    "UPDATE messages SET state='passed', passed_to=?, passed_seq=2, generation=2, passed_at=? WHERE id=?",
                    (sid, NOW + 922, due_m2),
                )
            m2 = due_m2
            done_gen = 2
        else:
            with store.write(resume_write_modules()) as tx:
                sessions.mark_running(tx, session=sid, now=NOW + 920)
            m2 = _pass_input(store, sid=sid, seq=2, key=f"rulec:{engine}:m2", generation=None)
            done_gen = 1

        resumed = room.session(sid, live=False)["data"]
        assert resumed["ended_by_act"] is False
        assert research._seat_terminal_end(resumed) is None

        sessions.stop(
            store,
            caller=sid,
            covers=m2,
            kind="done",
            close=True,
            env=_seat_env(engine, sid, generation=done_gen),
            now=NOW + 930,
        )
        thread.join(timeout=5.0)
        assert not thread.is_alive(), "await_stage_seat did not finish after resumed done"
        assert "error" not in holder, f"unexpected error: {holder.get('error')!r}"
        assert holder["end"] == {"phase": "done", "category": "done"}


@pytest.mark.parametrize("engine", ["claude", "antigravity", "opencode"])
@pytest.mark.parametrize("prior_stop_kind", [None, "waiting"])
def test_explicit_close_terminates_stage_seat_and_manual_resume_holds(
    tmp_path: Path,
    engine: str,
    prior_stop_kind: str | None,
) -> None:
    """Part C explicit close ends await_stage_seat as stopped/closed; manual resume with sticky flag holds."""
    cfg = _write_cfg(tmp_path)
    sid = f"stage-close-{engine}-{prior_stop_kind or 'none'}"
    gen = None if engine == "opencode" else 1
    with _open_stage_store(tmp_path / f"close-{engine}-{prior_stop_kind or 'none'}.sqlite3") as store:
        with store.write("state") as tx:
            _primary(tx)
        witness = _start_stage_seat(store, tmp_path, sid=sid, engine=engine, cfg=cfg)
        if prior_stop_kind == "waiting":
            m1 = _pass_input(store, sid=sid, seq=1, key=f"close:{sid}:m1", generation=gen)
            sessions.stop(
                store,
                caller=sid,
                covers=m1,
                kind="waiting",
                env=_seat_env(engine, sid, generation=1),
                now=NOW + 10,
            )

        with store.write(park_write_modules()) as tx:
            sessions.mark_stopped(
                tx,
                session=sid,
                cause="act",
                explicit_close=True,
                by="ses-primary",
                env={"OPENCODE_SESSION_ID": "ses-primary"},
                now=NOW + 20,
            )

        room = Room(store)
        closed = room.session(sid, live=False)["data"]
        assert closed["ended_by_act"] is True
        assert closed["explicit_closed"] == 1
        assert research._seat_terminal_end(closed) == {"phase": "stopped", "category": "closed"}

        # Manual resume clears ended_by_act while sticky explicit_closed=1 remains: projection must hold (None).
        if engine == "opencode":
            with store.write(resume_write_modules()) as tx:
                sessions.mark_running(tx, session=sid, now=NOW + 30)
        else:
            with store.write(drain_write_modules()) as tx:
                sessions.record_drained(tx, session=sid, generation=1, now=NOW + 25)
            with store.write(resume_write_modules()) as tx:
                sessions.next_generation(
                    tx,
                    session=sid,
                    expected_generation=1,
                    boot_id=str(witness["boot_id"]),
                    binding_sha256=_STAGE_BINDING_SHA,
                    preflight=_ok_preflight(cfg) if engine == "claude" else None,
                    now=NOW + 30,
                )
            with store.write("state") as tx:
                sessions.record_process(
                    tx,
                    session=sid,
                    generation=2,
                    pid=int(witness["pid"]),
                    pid_start=int(witness["pid_start"]),
                    spool=str(tmp_path / f"{sid}-g2.spool"),
                    run_scope=f"scope-{sid}-g2" if engine == "antigravity" else None,
                    now=NOW + 31,
                )

        resumed = room.session(sid, live=False)["data"]
        assert resumed["explicit_closed"] == 1
        assert resumed["ended_by_act"] is False
        assert research._seat_terminal_end(resumed) is None


def test_waiting_never_masks_crash_opencode_404_or_purge(tmp_path: Path) -> None:
    """stop_kind='waiting' never masks crash (process_gone), OpenCode non-act stopped, or purge (deleted)."""
    cfg = _write_cfg(tmp_path)
    with _open_stage_store(tmp_path / "masking.sqlite3") as store:
        room = Room(store)

        # 1. Claude & Neon crash while waiting (ended_by_act=False, process='gone').
        for engine in ("claude", "antigravity"):
            sid = f"crash-{engine}"
            witness = _start_stage_seat(store, tmp_path, sid=sid, engine=engine, cfg=cfg)
            m1 = _pass_input(store, sid=sid, seq=1, key=f"mask:{sid}:m1", generation=1)
            sessions.stop(
                store,
                caller=sid,
                covers=m1,
                kind="waiting",
                env=_seat_env(engine, sid, generation=1),
                now=NOW + 10,
            )
            with store.write("state") as tx:
                tx.execute(
                    "UPDATE sessions SET pid_start = ? WHERE id = ?",
                    (int(witness["pid_start"]) + 1, sid),
                )
            crashed = room.session(sid, live=False)["data"]
            assert crashed["stop_kind"] == "waiting"
            assert crashed["ended_by_act"] is False
            assert crashed["process"] == "gone"
            assert research._seat_terminal_end(crashed) == {"phase": "gone", "category": "process_gone"}

        # 2. OpenCode HTTP 404 / non-act stop while waiting (cause='gone' -> ended_by_act=False, live_state='stopped').
        oc_sid = "gone-opencode"
        _start_stage_seat(store, tmp_path, sid=oc_sid, engine="opencode", cfg=cfg)
        m_oc = _pass_input(store, sid=oc_sid, seq=1, key="mask:oc:m1", generation=None)
        sessions.stop(
            store,
            caller=oc_sid,
            covers=m_oc,
            kind="waiting",
            env=_seat_env("opencode", oc_sid),
            now=NOW + 10,
        )
        with store.write(park_write_modules()) as tx:
            sessions.mark_stopped(tx, session=oc_sid, cause="gone", actor="job:oc-lifecycle", now=NOW + 20)
        oc_stopped = room.session(oc_sid, live=False)["data"]
        assert oc_stopped["stop_kind"] == "waiting"
        assert oc_stopped["ended_by_act"] is False
        assert oc_stopped["live_state"] == "stopped"
        assert research._seat_terminal_end(oc_stopped) == {"phase": "stopped", "category": "stopped"}

        # 3. Purged while waiting (and while open with no stop_kind).
        for suffix, set_waiting in (("waiting", True), ("open", False)):
            p_sid = f"purged-{suffix}"
            _start_stage_seat(store, tmp_path, sid=p_sid, engine="antigravity", cfg=cfg)
            if set_waiting:
                m_p = _pass_input(store, sid=p_sid, seq=1, key=f"mask:{p_sid}:m1", generation=1)
                sessions.stop(
                    store,
                    caller=p_sid,
                    covers=m_p,
                    kind="waiting",
                    env=_seat_env("antigravity", p_sid, generation=1),
                    now=NOW + 10,
                )
            with store.write("purge") as tx:
                tx.execute(
                    "INSERT INTO purges (target, engine, state, members_json) VALUES (?, 'antigravity', 'purged', '[]')",
                    (p_sid,),
                )
            purged = room.session(p_sid, live=False)["data"]
            assert purged["purge_state"] == "purged"
            assert research._seat_terminal_end(purged) == {"phase": "gone", "category": "deleted"}


def test_genuine_stop_outcomes_and_dead_literals_removed() -> None:
    """All five genuine outcomes project accurately; waiting holds; dead pre-cutover literals are not done."""
    assert research._seat_terminal_end({"id": "s-done", "engine": "opencode", "stop_kind": "done"}) == {
        "phase": "done", "category": "done",
    }
    for kind in ("partial", "failed", "halted", "handoff"):
        assert research._seat_terminal_end({"id": f"s-{kind}", "engine": "opencode", "stop_kind": kind}) == {
            "phase": "attention", "category": kind,
        }
    for raw_waiting in ("waiting", " waiting "):
        assert research._seat_terminal_end(
            {"id": "s-wait", "engine": "claude", "process": "alive", "stop_kind": raw_waiting}
        ) is None
        assert research._seat_terminal_end(
            {"id": "s-wait-oc", "engine": "opencode", "live_state": "running", "stop_kind": raw_waiting}
        ) is None
    for dead_literal in ("completed", "ended", "idle"):
        end = research._seat_terminal_end({"id": f"s-{dead_literal}", "engine": "opencode", "stop_kind": dead_literal})
        assert end == {"phase": "attention", "category": dead_literal}


@pytest.mark.parametrize("engine", ["claude", "antigravity", "opencode"])
def test_rule_c_idle_eviction_terminates_stage_seat_when_stop_kind_is_none(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    engine: str,
) -> None:
    """Rule C non-explicit act stop (explicit_closed IS NULL) terminates await/run_stage_seat when stop_kind is None."""
    cfg = _write_cfg(tmp_path)
    sid = f"stage-rulec-nostop-{engine}"
    gen = None if engine == "opencode" else 1
    with _open_stage_store(tmp_path / f"rulec-nostop-{engine}.sqlite3") as store:
        _start_stage_seat(store, tmp_path, sid=sid, engine=engine, cfg=cfg)
        _pass_input(store, sid=sid, seq=1, key=f"rulec-nostop:{engine}:m1", generation=gen)

        scratch = tmp_path / f"scratch-rulec-nostop-{engine}"
        folder = research.attempt_folder(scratch, "answerer", 1)
        answer_path = folder / "answer.md"
        answer_path.write_text("written before idle eviction", encoding="utf-8")

        room = _ObservingRoom(store)
        run = {
            "runId": f"run-rulec-nostop-{engine}",
            "programless": True,
            "exclusions": [],
            "scratch": str(scratch),
            "seats": {
                "answerer": [
                    {
                        "attempt": 1,
                        "attemptKey": research.attempt_key(f"run-rulec-nostop-{engine}", "answerer", 1),
                        "attemptDir": str(folder),
                        "agent": "quick-opus55-xhigh",
                        "model": "anthropic/claude-opus-5-5",
                        "variant": "xhigh",
                        "session": sid,
                        "socket": "[ap:ANS002]",
                        "startedAt": NOW,
                        "end": None,
                        "deliverable": str(answer_path),
                        "reasons": [],
                    }
                ]
            },
        }
        checked = threading.Event()
        holder: dict[str, object] = {}

        async def _check(row: dict) -> str:
            checked.set()
            return Path(row["deliverable"]).read_text(encoding="utf-8")

        def _worker() -> None:
            try:
                holder["result"] = asyncio.run(
                    research.run_stage_seat(
                        run,
                        "answerer",
                        prepare=None,
                        start=None,
                        check=_check,
                        wf=None,
                        log=str(scratch / "stage.log"),
                        room=room,
                    )
                )
            except BaseException as exc:  # pragma: no cover - surfaced in assertion below
                holder["error"] = exc

        thread = threading.Thread(target=_worker, daemon=True)
        thread.start()

        assert room.wait_for(lambda r: r.get("stop_kind") is None), "waiter never completed initial Room.session read"
        thread.join(timeout=0.1)
        assert thread.is_alive(), f"run_stage_seat exited early before Rule C eviction: {holder!r}"
        assert not checked.is_set(), "check(row) must not run before a terminal Room fact"

        # Rule C idle eviction while stop_kind is None: cause='act', explicit_close=False.
        _setup_cgroup(tmp_path, monkeypatch, "oc-lifecycle")
        with store.write(park_write_modules()) as tx:
            sessions.mark_stopped(
                tx,
                session=sid,
                cause="act",
                explicit_close=False,
                actor="job:oc-lifecycle",
                env={},
                now=NOW + 10810,
            )

        assert room.wait_for(lambda r: r.get("ended_by_act") is True)
        evicted = room.session(sid, live=False)["data"]
        assert evicted["stop_kind"] is None
        assert evicted["ended_by_act"] is True
        assert evicted["explicit_closed"] is None
        assert research._seat_terminal_end(evicted) == {"phase": "stopped", "category": "stopped"}

        thread.join(timeout=5.0)
        assert not thread.is_alive(), f"run_stage_seat hung after Rule C idle eviction with stop_kind=None: {holder!r}"
        assert "error" not in holder, f"unexpected error in run_stage_seat: {holder.get('error')!r}"
        row, value = holder["result"]
        assert row["end"] == {"phase": "stopped", "category": "stopped"}
        assert value == "written before idle eviction"


def test_non_explicit_act_stop_without_waiting_terminates_including_close_failed_start() -> None:
    """Non-explicit act stops terminate as stopped/stopped unless stop_kind is waiting (incl. close_failed_start pid=None)."""
    for engine in ("claude", "antigravity", "opencode"):
        row = {
            "id": f"act-nostop-{engine}",
            "engine": engine,
            "stop_kind": None,
            "ended_by_act": True,
            "explicit_closed": None,
            "process": "not known" if engine != "opencode" else None,
            "live_state": "stopped",
        }
        assert research._seat_terminal_end(row) == {"phase": "stopped", "category": "stopped"}

    for raw_waiting in ("waiting", " waiting "):
        assert research._seat_terminal_end(
            {
                "id": "act-wait-claude",
                "engine": "claude",
                "stop_kind": raw_waiting,
                "ended_by_act": True,
                "explicit_closed": None,
                "process": "gone",
                "live_state": "stopped",
            }
        ) is None

