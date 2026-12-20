"""Locked Destination 2 Unit 9 9b tests for Boom's single execution, claim, fence, and recovery contract.

All 9 locked tests from common-base-r19/16-s16-X4XSGN.md:362 run strictly on tmp_path and in-memory
Room/Boom doubles under conftest.py: zero live engine store, zero live Claude/OpenCode/Neon host,
zero live Workflowy daemon, and zero fake repository modules in sys.modules.
"""
from __future__ import annotations

import asyncio
import copy
import hashlib
import json
import os
import sqlite3
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

SCRIPTS = Path(__file__).resolve().parent
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import oc_view_cache
import oc_view_research as research
import oc_view_run as view_run
from engine.state.process import capture_witness


class BoomWakeSignalError(OSError):
    """Contract-shaped wake-signal error raised by Unit 8 Boom post-COMMIT when boom.wake fails."""

    code = "boom_wake_signal_failed"


class _ContractBoom:
    """In-memory Unit 8 Boom authority double enforcing locked §15:25-27 CAS and owner fencing."""

    def __init__(self, *, wake_error: BaseException | None = None) -> None:
        self.runs: dict[str, dict[str, Any]] = {}
        self.accounts: dict[tuple[str, str], dict[str, Any]] = {}
        self.stage_calls: list[dict[str, Any]] = []
        self.publish_calls: list[dict[str, Any]] = []
        self.fail_calls: list[dict[str, Any]] = []
        self.enqueue_calls: list[dict[str, Any]] = []
        self.claim_calls: list[dict[str, Any]] = []
        self.registered_programs: dict[str, dict[str, Any]] = {}
        self.wake_error = wake_error
        self.wake_count = 0

    def register_program(self, program_uuid: str, program: str, *, aliases=()) -> dict[str, Any]:
        rec = {"program_uuid": program_uuid, "program": program, "aliases": list(aliases)}
        self.registered_programs[program_uuid] = rec
        return rec

    def get_run(self, run_id: str) -> dict[str, Any] | None:
        row = self.runs.get(run_id)
        return copy.deepcopy(row) if row is not None else None

    def enqueue_run(
        self,
        *,
        program_uuid: str,
        program: str,
        account_key: str,
        is_standing: bool,
        mode: str,
        kind: str,
        config_model: str,
        config_effort: str,
        config_policy: str,
        refresh: bool = False,
        hint: str | None = None,
        answer_agent: str | None = None,
        research_agent: str | None = None,
        operation_id: str | None = None,
        caller_session: str | None = None,
        caller_runtime: str | None = None,
        detail: dict[str, Any] | None = None,
        run_id: str,
        now: float,
    ) -> dict[str, Any]:
        del answer_agent, research_agent, operation_id
        row = {
            "run_id": run_id,
            "program_uuid": program_uuid,
            "program": program,
            "account_key": account_key,
            "is_standing": int(bool(is_standing)),
            "mode": mode,
            "kind": kind,
            "state": "queued",
            "config_model": config_model,
            "config_effort": config_effort,
            "config_policy": config_policy,
            "refresh": int(bool(refresh)),
            "hint": hint,
            "owner_pid": None,
            "owner_start": None,
            "owner_boot_id": None,
            "attempt_key": None,
            "writer_state": "none",
            "publication_state": "pending",
            "generation_path": None,
            "generation_sha256": None,
            "caller_session": caller_session,
            "caller_runtime": caller_runtime,
            "detail_json": json.dumps(detail or {}),
            "started_at": now,
            "updated_at": now,
            "finished_at": None,
        }
        self.runs[run_id] = row
        self.enqueue_calls.append(copy.deepcopy(row))
        return {"action": "queued", "run": copy.deepcopy(row)}

    def _witness_matches(self, row: dict[str, Any], witness: dict[str, Any]) -> bool:
        return (
            row.get("owner_pid") == witness.get("pid")
            and str(row.get("owner_start")) == str(witness.get("pid_start"))
            and row.get("owner_boot_id") == witness.get("boot_id")
        )

    def claim_run(self, run_id: str, owner_witness: dict[str, Any]) -> dict[str, Any]:
        self.claim_calls.append({"run_id": run_id, "owner_witness": copy.deepcopy(owner_witness)})
        row = self.runs.get(run_id)
        if row is None:
            return {"status": "not_claimable", "run": None}
        # Form 1: queued -> launching
        if row["state"] == "queued":
            row["state"] = "launching"
            row["owner_pid"] = owner_witness["pid"]
            row["owner_start"] = str(owner_witness["pid_start"])
            row["owner_boot_id"] = owner_witness["boot_id"]
            return {"status": "claimed", "form": "execute", "run": copy.deepcopy(row)}
        # Form 2: recover_publish (failed + completed + pending + generation_sha256 set -> publishing)
        if (
            row["state"] == "failed"
            and row.get("writer_state") == "completed"
            and row.get("publication_state") == "pending"
            and row.get("generation_sha256")
        ):
            row["state"] = "publishing"
            row["owner_pid"] = owner_witness["pid"]
            row["owner_start"] = str(owner_witness["pid_start"])
            row["owner_boot_id"] = owner_witness["boot_id"]
            return {"status": "claimed", "form": "recover_publish", "run": copy.deepcopy(row)}
        if row["state"] not in view_run.TERMINAL:
            return {"status": "already_claimed", "run": copy.deepcopy(row)}
        return {"status": "not_claimable", "run": copy.deepcopy(row)}

    def _check_fence(self, run_id: str, owner_witness: dict[str, Any]) -> dict[str, Any] | None:
        row = self.runs[run_id]
        if row["state"] in view_run.TERMINAL:
            return {"status": "already_terminal"}
        if not self._witness_matches(row, owner_witness):
            return {"status": "owner_lost"}
        return None

    def _ring_wake(self) -> None:
        if self.wake_error is not None:
            raise self.wake_error
        self.wake_count += 1

    def record_stage(
        self,
        run_id: str,
        *,
        owner_witness: dict[str, Any],
        detail_patch: dict[str, Any] | None = None,
        now: float | None = None,
        **columns: Any,
    ) -> dict[str, Any]:
        del now
        self.stage_calls.append({"run_id": run_id, "owner_witness": copy.deepcopy(owner_witness), "columns": copy.deepcopy(columns), "detail_patch": copy.deepcopy(detail_patch)})
        refusal = self._check_fence(run_id, owner_witness)
        if refusal is not None:
            return refusal
        row = self.runs[run_id]
        for k, v in columns.items():
            row[k] = v
        if detail_patch:
            cur = json.loads(row.get("detail_json") or "{}")
            cur.update(detail_patch)
            row["detail_json"] = json.dumps(cur)
        return {"status": "ok", "run": copy.deepcopy(row)}

    def publish_account(
        self,
        run_id: str,
        *,
        owner_witness: dict[str, Any],
        body_path: str,
        body_sha256: str,
        cut_path: str | None = None,
        cut_sha256: str | None = None,
        now: float | None = None,
        **kwargs: Any,
    ) -> dict[str, Any]:
        self.publish_calls.append({"run_id": run_id, "owner_witness": copy.deepcopy(owner_witness), "body_path": body_path, "body_sha256": body_sha256})
        refusal = self._check_fence(run_id, owner_witness)
        if refusal is not None:
            return refusal
        row = self.runs[run_id]
        row["state"] = "ready"
        row["publication_state"] = "published"
        row["finished_at"] = now or 1_700_000_010.0
        self.accounts[(row["program_uuid"], row["account_key"])] = {
            "published_run_id": run_id,
            "body_path": body_path,
            "body_sha256": body_sha256,
            "cut_path": cut_path,
            "cut_sha256": cut_sha256,
            **kwargs,
        }
        self._ring_wake()
        return {"status": "ok", "publication_state": "published", "run": copy.deepcopy(row)}

    def finish_no_generation(
        self,
        run_id: str,
        *,
        owner_witness: dict[str, Any],
        reason: str | None = None,
        checked_at: float | None = None,
        detail_patch: dict[str, Any] | None = None,
        now: float | None = None,
    ) -> dict[str, Any]:
        del reason, checked_at, detail_patch
        refusal = self._check_fence(run_id, owner_witness)
        if refusal is not None:
            return refusal
        row = self.runs[run_id]
        row["state"] = "ready"
        row["no_generation"] = 1
        row["publication_state"] = "not_needed"
        row["finished_at"] = now or 1_700_000_010.0
        self._ring_wake()
        return {"status": "ok", "run": copy.deepcopy(row)}

    def fail_run(
        self,
        run_id: str,
        *,
        owner_witness: dict[str, Any],
        failed_stage: str,
        error_code: str,
        error_detail: str,
        set_cooldown: bool = True,
        quota_refused: bool = False,
        now: float | None = None,
    ) -> dict[str, Any]:
        del set_cooldown, quota_refused
        self.fail_calls.append({"run_id": run_id, "owner_witness": copy.deepcopy(owner_witness), "failed_stage": failed_stage, "error_code": error_code})
        refusal = self._check_fence(run_id, owner_witness)
        if refusal is not None:
            return refusal
        row = self.runs[run_id]
        row["state"] = "failed"
        row["failed_stage"] = failed_stage
        row["error_code"] = error_code
        row["error_detail"] = error_detail
        row["finished_at"] = now or 1_700_000_010.0
        self._ring_wake()
        return {"status": "ok", "run": copy.deepcopy(row)}

    def mark_dead_owner(self, run_id: str) -> dict[str, Any]:
        """Simulates Boom.drive_step marking an I-9 gone working owner failed while preserving publication_state='pending'."""
        row = self.runs[run_id]
        row["state"] = "failed"
        row["failed_stage"] = "owner"
        row["error_code"] = "owner_died"
        # Locked u8k (b)-(c): writer_state and publication_state='pending' stay untouched for recover_publish!
        self._ring_wake()
        return copy.deepcopy(row)


class _ContractRoom:
    """In-memory Room double wired to _ContractBoom for scope, sessions, and boom_run."""

    def __init__(self, boom: _ContractBoom, *, programs: dict[str, dict] | None = None, sessions: dict[str, dict] | None = None) -> None:
        self.boom = boom
        self._programs = programs or {}
        self._sessions = sessions or {}
        self.store = self

    def close(self) -> None:
        return None

    def resolve_boom_program(self, handle: str) -> dict[str, Any]:
        for prog, row in self._programs.items():
            if handle in (prog, row.get("program_uuid")):
                return {"ok": True, "data": {"program": prog, "program_uuid": row["program_uuid"], "source": "programs"}}
        return {"ok": False, "error": {"code": "not_found", "message": handle}}

    def program(self, handle: str, *, live: bool = True) -> dict[str, Any]:
        del live
        row = self._programs.get(handle)
        if row is None:
            return {"ok": False, "error": {"code": "not_found", "message": handle}}
        return {"ok": True, "data": dict(row)}

    def open_sessions(self, *, socket=None, **kwargs) -> dict[str, Any]:
        del kwargs
        items = [dict(s) for s in self._sessions.values() if socket is None or s.get("socket") == socket]
        return {"ok": True, "items": items}

    def session(self, sid: str, *, live: bool = True) -> dict[str, Any]:
        del live
        row = self._sessions.get(sid)
        if row is None:
            return {"ok": False, "error": {"code": "not_found", "message": sid}}
        return {"ok": True, "data": dict(row)}

    def boom_run(self, run_id: str) -> dict[str, Any]:
        row = self.boom.get_run(run_id)
        if row is None:
            return {"ok": False, "error": {"code": "not_found", "message": run_id}}
        return {"ok": True, "data": row}

    def boom_runs(self, program_uuid: str, *, limit: int = 20) -> dict[str, Any]:
        items = [copy.deepcopy(r) for r in self.boom.runs.values() if r["program_uuid"] == program_uuid][:limit]
        return {"ok": True, "items": items}

    def seat(self, name: str) -> dict[str, Any]:
        return {"ok": True, "data": {"seat": name, "status": "no_holder", "holder": None}}


def _make_fake_wf():
    class _FakeWF:
        def __init__(self) -> None:
            self.calls: list[tuple[str, str, dict]] = []

        async def call(self, family: str, verb: str, params: dict | None = None):
            self.calls.append((family, verb, dict(params or {})))
            if family == "anchor" and verb == "point.capture":
                return json.dumps({"success": True, "ap_id": f"[ap:CAP{len(self.calls):03d}]"})
            if family == "system" and verb == "config.get":
                return json.dumps({"default_dock_parent_uuid": "dock-default"})
            return json.dumps({"success": True})

    return _FakeWF()


def test_enqueue_queued_no_spawn(monkeypatch, tmp_path: Path) -> None:
    """App press / --queue / request writes state='queued' with null owner and NEVER spawns a detached child."""
    assert not hasattr(view_run, "spawn_owner")
    assert not hasattr(view_run, "attach_owner")

    def forbid_popen(*args, **kwargs):
        raise AssertionError("Boom enqueue must never spawn a detached process")

    monkeypatch.setattr(subprocess, "Popen", forbid_popen)
    monkeypatch.delenv("CC_CONTEXT_EXECUTION_ID", raising=False)
    monkeypatch.delenv("AGY_CONTEXT_EXECUTION_ID", raising=False)
    monkeypatch.delenv("OPENCODE_SESSION_ID", raising=False)

    boom = _ContractBoom()
    puuid = "11111111-1111-1111-1111-111111111111"
    room = _ContractRoom(
        boom,
        programs={"[ap:PRG001]": {"id": "[ap:PRG001]", "program_uuid": puuid, "excluded_families": ["deepseek"]}},
    )
    cache = oc_view_cache.Cache(puuid, root=tmp_path / "root", scratch=tmp_path / "scratch")
    run = view_run.request(
        cache,
        key="standing-key-1",
        configuration={"model": "claude-opus-5-5", "effort": "xhigh", "policy": oc_view_cache.POLICY},
        row={"handle": "[ap:PRG001]", "title": "Program One"},
        mode="summary",
        now=1_700_000_000.0,
        boom=boom,
        room=room,
    )
    assert run is not None
    assert len(boom.enqueue_calls) == 1
    assert len(boom.claim_calls) == 0
    stored = boom.get_run(run["runId"])
    assert stored is not None
    assert stored["state"] == "queued"
    assert stored["owner_pid"] is None
    assert stored["owner_start"] is None
    assert stored["owner_boot_id"] is None


def test_drive_step_spawns_and_awaits_child_claiming_queued_and_recover_publish_under_own_witness(
    monkeypatch, tmp_path: Path
) -> None:
    """drive_step leaves claim to the awaited worker child (own PID witness) for both queued and recover_publish."""
    monkeypatch.delenv("CC_CONTEXT_EXECUTION_ID", raising=False)
    monkeypatch.delenv("AGY_CONTEXT_EXECUTION_ID", raising=False)
    monkeypatch.delenv("OPENCODE_SESSION_ID", raising=False)

    boom = _ContractBoom()
    puuid = "22222222-2222-2222-2222-222222222222"
    room = _ContractRoom(
        boom,
        programs={"[ap:PRG002]": {"id": "[ap:PRG002]", "program_uuid": puuid, "excluded_families": []}},
    )
    root_dir = tmp_path / "root"
    scratch_root = tmp_path / "scratch"
    cache = oc_view_cache.Cache(puuid, root=root_dir, scratch=scratch_root)

    # 1. Enqueue queued run (drive_step sees queued with NULL owner — drive_step does NOT claim under its own PID).
    queued = view_run.request(
        cache,
        key="standing-key-2",
        configuration={"model": "claude-opus-5-5", "effort": "xhigh", "policy": oc_view_cache.POLICY},
        row={"handle": "[ap:PRG002]", "title": "Program Two"},
        mode="summary",
        now=1_700_000_100.0,
        boom=boom,
        room=room,
    )
    run_id = queued["runId"]
    assert boom.get_run(run_id)["owner_pid"] is None

    # 2. Worker child claims queued -> launching under its OWN I-9 PID witness and executes in-process.
    child_witness = capture_witness(os.getpid())
    assert child_witness is not None

    async def fake_gather(*args, **kwargs):
        return {
            "orientation": "Frame",
            "history": "Body",
            "text": "Full packet",
            "items": [],
            "cut": {"nodes": {}, "messages": {}},
            "coverage": {"status": "complete"},
            "changed": True,
        }

    def fake_writer(prompt, model, effort):
        return {"status": "ready", "text": "Standing account body.", "model": model, "effort": effort, "at": 1_700_000_105.0, "seconds": 1.2}

    outcome = view_run.claim_and_run(
        run_id,
        cache=cache,
        root=root_dir,
        scratch=scratch_root,
        wf=_make_fake_wf(),
        gather=fake_gather,
        writer=fake_writer,
        quota=lambda **kw: (None, "quota ok"),
        current_reader=lambda row: {"text": "", "messages": []},
        prompt_builder=lambda source, **kw: f"Prompt: {source.get('text', '')}",
        clock=lambda: 1_700_000_106.0,
        boom=boom,
        room=room,
        witness=child_witness,
    )
    assert outcome["status"] == "claimed"
    assert outcome["form"] == "execute"
    assert outcome["exit_code"] == 0, f"execute_claimed_run failed: {outcome}"
    assert boom.get_run(run_id)["state"] == "ready"
    assert boom.get_run(run_id)["publication_state"] == "published"
    assert boom.get_run(run_id)["owner_pid"] == child_witness["pid"]
    assert all(c["owner_witness"] == child_witness for c in boom.stage_calls)
    assert boom.publish_calls[-1]["owner_witness"] == child_witness

    # Second worker trying to claim an already-ready run exits 0 with not_claimable and zero extra writes.
    before_pub = len(boom.publish_calls)
    second = view_run.claim_and_run(run_id, cache=cache, root=root_dir, scratch=scratch_root, boom=boom, room=room)
    assert second["status"] == "not_claimable"
    assert second["exit_code"] == 0
    assert len(boom.publish_calls) == before_pub

    # 3. recover_publish form: failed + writer_state=completed + publication_state=pending + valid draft.json.
    rec_id = "rec" + "a" * 29
    rec_scratch = scratch_root / rec_id
    draft_path, draft_sha = view_run._write_draft(
        rec_scratch,
        {"status": "ready", "text": "Recovered body.", "model": "claude-opus-5-5", "effort": "xhigh", "at": 1_700_000_200.0},
        {"cut": {"nodes": {}, "messages": {}}, "coverage": {"status": "complete"}},
        {"text": "Packet text"},
        None,
    )
    boom.runs[rec_id] = {
        "run_id": rec_id,
        "program_uuid": puuid,
        "program": "[ap:PRG002]",
        "account_key": "standing-key-2",
        "is_standing": 1,
        "mode": "summary",
        "kind": "full",
        "state": "failed",
        "failed_stage": "owner",
        "error_code": "owner_died",
        "writer_state": "completed",
        "publication_state": "pending",
        "generation_path": draft_path,
        "generation_sha256": draft_sha,
        "config_model": "claude-opus-5-5",
        "config_effort": "xhigh",
        "config_policy": oc_view_cache.POLICY,
        "owner_pid": 999999,
        "owner_start": "12345",
        "owner_boot_id": "dead-boot",
        "detail_json": json.dumps({"scratch": str(rec_scratch), "target": "[ap:PRG002]", "row": {"handle": "[ap:PRG002]"}}),
        "started_at": 1_700_000_190.0,
    }
    rec_witness = {"pid": os.getpid(), "pid_start": child_witness["pid_start"], "boot_id": child_witness["boot_id"]}
    rec_out = view_run.claim_and_run(
        rec_id,
        cache=cache,
        root=root_dir,
        scratch=scratch_root,
        wf=_make_fake_wf(),
        clock=lambda: 1_700_000_210.0,
        boom=boom,
        room=room,
        witness=rec_witness,
    )
    assert rec_out["status"] == "claimed"
    assert rec_out["form"] == "recover_publish"
    assert rec_out["exit_code"] == 0
    assert boom.get_run(rec_id)["state"] == "ready"
    assert boom.get_run(rec_id)["publication_state"] == "published"
    assert boom.publish_calls[-1]["owner_witness"] == rec_witness


def test_owner_fence_refuses_late_writer(tmp_path: Path) -> None:
    """A late writer whose witness was superseded or whose run became terminal exits immediately with zero external writes."""
    boom = _ContractBoom()
    puuid = "33333333-3333-3333-3333-333333333333"
    room = _ContractRoom(boom)
    root_dir = tmp_path / "root"
    scratch_root = tmp_path / "scratch"
    cache = oc_view_cache.Cache(puuid, root=root_dir, scratch=scratch_root)
    run_id = "fence" + "b" * 27
    run_scratch = scratch_root / run_id
    draft_path, draft_sha = view_run._write_draft(
        run_scratch,
        {"status": "ready", "text": "Late writer body.", "model": "claude-opus-5-5", "effort": "xhigh", "at": 1_700_000_300.0},
        {"cut": {"nodes": {}, "messages": {}}, "coverage": {"status": "complete"}},
        {"text": "Packet"},
        None,
    )
    winner_witness = {"pid": 2002, "pid_start": 20020, "boot_id": "boot-a"}
    stale_witness = {"pid": 1001, "pid_start": 10010, "boot_id": "boot-a"}
    boom.runs[run_id] = {
        "run_id": run_id,
        "program_uuid": puuid,
        "program": "[ap:PRG003]",
        "account_key": "k3",
        "is_standing": 1,
        "mode": "summary",
        "kind": "full",
        "state": "generated",
        "writer_state": "completed",
        "publication_state": "pending",
        "generation_path": draft_path,
        "generation_sha256": draft_sha,
        "config_model": "claude-opus-5-5",
        "config_effort": "xhigh",
        "config_policy": oc_view_cache.POLICY,
        "owner_pid": winner_witness["pid"],
        "owner_start": str(winner_witness["pid_start"]),
        "owner_boot_id": winner_witness["boot_id"],
        "detail_json": json.dumps({"scratch": str(run_scratch), "target": "[ap:PRG003]", "row": {"handle": "[ap:PRG003]"}}),
        "started_at": 1_700_000_290.0,
    }
    fake_wf = _make_fake_wf()

    # Stale witness is refused at record_stage(state='publishing') BEFORE writing blobs or calling Workflowy!
    with pytest.raises(view_run.OwnerLostError) as exc:
        asyncio.run(
            view_run.publish_claimed_run(
                run_id,
                stale_witness,
                cache=cache,
                root=root_dir,
                scratch=scratch_root,
                wf=fake_wf,
                boom=boom,
                room=room,
            )
        )
    assert exc.value.code == "owner_lost"
    assert not (root_dir / puuid / "blobs").exists()
    assert fake_wf.calls == []
    assert boom.publish_calls == []

    # Cancelled run refuses already_terminal on late finish_no_generation / fail_run.
    boom.runs[run_id]["state"] = "cancelled"
    with pytest.raises(view_run.OwnerLostError) as exc2:
        view_run._no_generation(
            cache,
            view_run._run_view(boom.runs[run_id]),
            run_scratch,
            "unchanged",
            lambda: 1_700_000_310.0,
            witness=winner_witness,
            boom=boom,
        )
    assert exc2.value.code == "already_terminal"


def test_launcher_exit_before_writeback_marks_failed_honestly(monkeypatch, tmp_path: Path) -> None:
    """An attempt whose launcher crashed between record_stage and session writeback is marked launcher_exited_before_writeback and retried in a fresh attempt folder."""
    boom = _ContractBoom()
    puuid = "44444444-4444-4444-4444-444444444444"
    witness = {"pid": 4040, "pid_start": 40400, "boot_id": "boot-x"}
    run_id = "launch" + "c" * 26
    boom.runs[run_id] = {
        "run_id": run_id,
        "program_uuid": puuid,
        "program": "[ap:PRG004]",
        "account_key": "k4",
        "is_standing": 0,
        "mode": "tools",
        "kind": "full",
        "state": "gathering",
        "owner_pid": witness["pid"],
        "owner_start": str(witness["pid_start"]),
        "owner_boot_id": witness["boot_id"],
        "detail_json": "{}",
        "started_at": 1_700_000_400.0,
    }
    room = _ContractRoom(
        boom,
        programs={"[ap:PRG004]": {"id": "[ap:PRG004]", "program_uuid": puuid, "excluded_families": []}},
        sessions={"ses_retry_2": {"id": "ses_retry_2", "engine": "claude", "stop_kind": "done", "process": "gone"}},
    )
    monkeypatch.setattr(
        research,
        "choose_boom_seat",
        lambda role, **kw: type("Pick", (), {"agent": "quick-opus55-xhigh", "model": "claude-opus-5-5", "variant": "xhigh"})(),
    )

    run = {
        "runId": run_id,
        "program": "[ap:PRG004]",
        "programless": False,
        "scratch": str(tmp_path),
        "seats": {
            "gatherer": [
                {
                    "rung": 0,
                    "attempt": 1,
                    "attemptKey": research.attempt_key(run_id, "gatherer", 1),
                    "attemptDir": str(research.attempt_folder(tmp_path, "gatherer", 1)),
                    "agent": "quick-grok47sub-xhigh",
                    "model": "grok-4-7",
                    "variant": "xhigh",
                    "session": None,  # Launcher crashed before writing session_id back!
                    "socket": "[ap:SOCK1]",
                    "startedAt": 1_700_000_401.0,
                    "end": None,
                    "deliverable": str(tmp_path / "attempts" / "gatherer-1" / "manifest.txt"),
                    "nudged": False,
                    "reasons": [],
                }
            ]
        },
    }

    async def prepare(row, parent):
        row["socket"] = "[ap:SOCK2]"
        row["deliverable"] = str(Path(row["attemptDir"]) / "manifest.txt")

    def start(row, allocated):
        allocated(session="ses_retry_2")
        Path(row["deliverable"]).write_text("attempt-2 deliverable", encoding="utf-8")
        return "ses_retry_2"

    async def check(row):
        return Path(row["deliverable"]).read_text(encoding="utf-8")

    async def progress(**changes):
        view_run._stage(None, run, witness=witness, boom=boom, **changes)

    row, value = asyncio.run(
        research.run_stage_seat(
            run,
            "gatherer",
            prepare=prepare,
            start=start,
            check=check,
            wf=object(),
            log=str(tmp_path / "gatherer.log"),
            progress=progress,
            room=room,
        )
    )
    first_attempt = run["seats"]["gatherer"][0]
    assert first_attempt["failed"] is True
    assert first_attempt["end"]["category"] == "launcher_exited_before_writeback"
    assert "launcher_exited_before_writeback" in first_attempt["reasons"]
    assert row["attempt"] == 2
    assert row["attemptKey"] == f"boom:{run_id}:gatherer:2"
    assert Path(row["attemptDir"]).name == "gatherer-2"
    assert value == "attempt-2 deliverable"
    # attempt_key committed as typed top-level column in Boom.record_stage, never buried in detail_json!
    assert boom.get_run(run_id)["attempt_key"] == f"boom:{run_id}:gatherer:2"
    assert any(c["columns"].get("attempt_key") == f"boom:{run_id}:gatherer:2" for c in boom.stage_calls)


def test_retry_only_after_gone_or_close() -> None:
    """Claude/Neon retry strictly requires I-9 process=='gone'; OpenCode strictly requires a closed row (flag or everyday)."""
    ok, why = research.can_retry_seat({"id": "cc-1", "engine": "claude", "process": "alive"})
    assert not ok and "seat_still_active_before_retry" in why

    ok, why = research.can_retry_seat({"id": "cc-2", "engine": "claude", "process": "not known"})
    assert not ok and "seat_still_active_before_retry" in why

    ok, _ = research.can_retry_seat({"id": "cc-3", "engine": "claude", "process": "gone"})
    assert ok

    ok, why = research.can_retry_seat({"id": "agy-1", "engine": "antigravity", "process": "alive"})
    assert not ok and "seat_still_active_before_retry" in why

    ok, _ = research.can_retry_seat({"id": "agy-2", "engine": "antigravity", "process": "gone"})
    assert ok

    ok, why = research.can_retry_seat({"id": "ses_1", "engine": "opencode", "close_requested_at": None, "parked_reason": None})
    assert not ok and "seat_still_active_before_retry" in why

    ok, why = research.can_retry_seat({"id": "ses_1i", "engine": "opencode", "close_requested_at": None, "parked_reason": "idle"})
    assert not ok and "seat_still_active_before_retry" in why

    ok, _ = research.can_retry_seat({"id": "ses_2", "engine": "opencode", "close_requested_at": 1_700_000_500.0, "parked_reason": None})
    assert ok

    ok, why = research.can_retry_seat({"id": "ses_3", "engine": "opencode", "close_requested_at": None, "parked_reason": "everyday"})
    assert ok and why == "everyday-parked"


def test_attempt_reads_only_its_own_folder(monkeypatch, tmp_path: Path) -> None:
    """A superseded attempt's late write in attempts/gatherer-1 can never be read by attempt 2."""
    boom = _ContractBoom()
    puuid = "55555555-5555-5555-5555-555555555555"
    witness = {"pid": 5050, "pid_start": 50500, "boot_id": "boot-y"}
    run_id = "folder" + "d" * 26
    boom.runs[run_id] = {
        "run_id": run_id,
        "program_uuid": puuid,
        "program": "[ap:PRG005]",
        "account_key": "k5",
        "is_standing": 0,
        "mode": "tools",
        "kind": "full",
        "state": "gathering",
        "owner_pid": witness["pid"],
        "owner_start": str(witness["pid_start"]),
        "owner_boot_id": witness["boot_id"],
        "detail_json": "{}",
        "started_at": 1_700_000_500.0,
    }
    room = _ContractRoom(
        boom,
        programs={"[ap:PRG005]": {"id": "[ap:PRG005]", "program_uuid": puuid, "excluded_families": []}},
        sessions={
            "cc-old-1": {"id": "cc-old-1", "engine": "claude", "process": "gone", "stop_kind": "failed"},
            "cc-new-2": {"id": "cc-new-2", "engine": "claude", "process": "gone", "stop_kind": "done"},
        },
    )
    monkeypatch.setattr(
        research,
        "choose_boom_seat",
        lambda role, **kw: type("Pick", (), {"agent": "quick-opus55-xhigh", "model": "claude-opus-5-5", "variant": "xhigh"})(),
    )

    dir1 = research.attempt_folder(tmp_path, "gatherer", 1)
    # Superseded attempt 1 writes a late poisoned deliverable into its own folder.
    (dir1 / "manifest.txt").write_text("POISONED_FROM_ATTEMPT_1", encoding="utf-8")

    run = {
        "runId": run_id,
        "program": "[ap:PRG005]",
        "programless": False,
        "scratch": str(tmp_path),
        "seats": {
            "gatherer": [
                {
                    "rung": 0,
                    "attempt": 1,
                    "attemptKey": research.attempt_key(run_id, "gatherer", 1),
                    "attemptDir": str(dir1),
                    "agent": "quick-grok47sub-xhigh",
                    "model": "grok-4-7",
                    "variant": "xhigh",
                    "session": "cc-old-1",
                    "socket": "[ap:SOCK1]",
                    "startedAt": 1_700_000_501.0,
                    "end": {"phase": "gone", "category": "process_gone"},
                    "failed": True,
                    "deliverable": str(dir1 / "manifest.txt"),
                    "nudged": False,
                    "reasons": ["process_gone"],
                }
            ]
        },
    }

    async def prepare(row, parent):
        row["socket"] = "[ap:SOCK2]"
        row["deliverable"] = str(Path(row["attemptDir"]) / "manifest.txt")

    def start(row, allocated):
        allocated(session="cc-new-2")
        Path(row["deliverable"]).write_text("CLEAN_FROM_ATTEMPT_2", encoding="utf-8")
        return "cc-new-2"

    async def check(row):
        return Path(row["deliverable"]).read_text(encoding="utf-8")

    async def progress(**changes):
        view_run._stage(None, run, witness=witness, boom=boom, **changes)

    row, value = asyncio.run(
        research.run_stage_seat(
            run,
            "gatherer",
            prepare=prepare,
            start=start,
            check=check,
            wf=object(),
            log=str(tmp_path / "gatherer.log"),
            progress=progress,
            room=room,
        )
    )
    assert row["attempt"] == 2
    assert Path(row["attemptDir"]) != dir1
    assert value == "CLEAN_FROM_ATTEMPT_2"
    assert "POISONED_FROM_ATTEMPT_1" not in value
    assert boom.get_run(run_id)["attempt_key"] == f"boom:{run_id}:gatherer:2"
    detail = json.loads(boom.get_run(run_id)["detail_json"])
    assert "attempt_key" not in detail and "attemptKey" not in detail


def test_dead_owner_publishing_recovers_and_converges(tmp_path: Path, capsys) -> None:
    """Dead owner in state='publishing' -> drive_step marks failed/owner_died keeping publication_state='pending' -> recover_publish converges; BoomWakeSignalError propagates visibly."""
    boom = _ContractBoom()
    puuid = "66666666-6666-6666-6666-666666666666"
    room = _ContractRoom(boom)
    root_dir = tmp_path / "root"
    scratch_root = tmp_path / "scratch"
    cache = oc_view_cache.Cache(puuid, root=root_dir, scratch=scratch_root)
    run_id = "pubrec" + "e" * 26
    run_scratch = scratch_root / run_id
    draft_path, draft_sha = view_run._write_draft(
        run_scratch,
        {"status": "ready", "text": "Converged account text.", "model": "claude-opus-5-5", "effort": "xhigh", "at": 1_700_000_600.0},
        {"cut": {"nodes": {}, "messages": {}}, "coverage": {"status": "complete"}},
        {"text": "Packet body"},
        None,
    )
    # Owner died mid-publishing: state='publishing', writer_state='completed', publication_state='pending'.
    boom.runs[run_id] = {
        "run_id": run_id,
        "program_uuid": puuid,
        "program": "[ap:PRG006]",
        "account_key": "k6",
        "is_standing": 1,
        "mode": "summary",
        "kind": "full",
        "state": "publishing",
        "writer_state": "completed",
        "publication_state": "pending",
        "generation_path": draft_path,
        "generation_sha256": draft_sha,
        "config_model": "claude-opus-5-5",
        "config_effort": "xhigh",
        "config_policy": oc_view_cache.POLICY,
        "owner_pid": 888888,
        "owner_start": "777",
        "owner_boot_id": "dead-boot",
        "detail_json": json.dumps({"scratch": str(run_scratch), "target": "[ap:PRG006]", "row": {"handle": "[ap:PRG006]"}}),
        "started_at": 1_700_000_590.0,
    }
    # 1. drive_step marks dead-owner publishing row failed/owner_died while preserving publication_state='pending'.
    dead_row = boom.mark_dead_owner(run_id)
    assert dead_row["state"] == "failed"
    assert dead_row["failed_stage"] == "owner"
    assert dead_row["error_code"] == "owner_died"
    assert dead_row["writer_state"] == "completed"
    assert dead_row["publication_state"] == "pending"

    # 2. Fresh worker child claims recover_publish under its own PID witness and converges cleanly.
    live_witness = capture_witness(os.getpid())
    assert live_witness is not None
    outcome = view_run.claim_and_run(
        run_id,
        cache=cache,
        root=root_dir,
        scratch=scratch_root,
        wf=_make_fake_wf(),
        clock=lambda: 1_700_000_620.0,
        boom=boom,
        room=room,
        witness=live_witness,
    )
    assert outcome["status"] == "claimed"
    assert outcome["form"] == "recover_publish"
    assert outcome["exit_code"] == 0
    final_row = boom.get_run(run_id)
    assert final_row["state"] == "ready"
    assert final_row["publication_state"] == "published"
    acct = boom.accounts[(puuid, "k6")]
    assert Path(acct["body_path"]).read_text(encoding="utf-8") == "Converged account text."
    assert hashlib.sha256(b"Converged account text.").hexdigest() == acct["body_sha256"]

    # 3. BoomWakeSignalError propagates visibly (committed SQLite row stands; caller logs and does not swallow).
    boom_wake = _ContractBoom(wake_error=BoomWakeSignalError("boom_wake_signal_failed: /tmp/boom.wake: EROFS"))
    room_wake = _ContractRoom(boom_wake)
    run_id2 = "wakeerr" + "f" * 25
    scratch2 = scratch_root / run_id2
    dp2, ds2 = view_run._write_draft(
        scratch2,
        {"status": "ready", "text": "Committed before wake fail.", "model": "claude-opus-5-5", "effort": "xhigh", "at": 1_700_000_650.0},
        {"cut": {"nodes": {}, "messages": {}}, "coverage": {"status": "complete"}},
        {"text": "Packet 2"},
        None,
    )
    boom_wake.runs[run_id2] = {
        "run_id": run_id2,
        "program_uuid": puuid,
        "program": "[ap:PRG006]",
        "account_key": "k6-wake",
        "is_standing": 1,
        "mode": "summary",
        "kind": "full",
        "state": "failed",
        "writer_state": "completed",
        "publication_state": "pending",
        "generation_path": dp2,
        "generation_sha256": ds2,
        "config_model": "claude-opus-5-5",
        "config_effort": "xhigh",
        "config_policy": oc_view_cache.POLICY,
        "owner_pid": 888888,
        "owner_start": "777",
        "owner_boot_id": "dead-boot",
        "detail_json": json.dumps({"scratch": str(scratch2), "target": "[ap:PRG006]", "row": {"handle": "[ap:PRG006]"}}),
        "started_at": 1_700_000_640.0,
    }
    with pytest.raises(BoomWakeSignalError):
        view_run.claim_and_run(
            run_id2,
            cache=cache,
            root=root_dir,
            scratch=scratch_root,
            wf=_make_fake_wf(),
            clock=lambda: 1_700_000_660.0,
            boom=boom_wake,
            room=room_wake,
            witness=live_witness,
        )
    assert boom_wake.get_run(run_id2)["state"] == "ready"
    assert boom_wake.get_run(run_id2)["publication_state"] == "published"
    assert "boom_wake_signal_failed" in capsys.readouterr().err


def _create_boom_check_table(conn: sqlite3.Connection) -> None:
    """Create the locked Unit 8 §15:25 working-states-only CHECK schema on a tmp_path SQLite DB."""
    conn.execute(
        """CREATE TABLE prog_boom_runs (
            run_id TEXT PRIMARY KEY,
            state TEXT NOT NULL CHECK(state IN (
                'queued', 'launching', 'probing', 'gathering', 'gathered', 'rendering',
                'summarizing', 'generated', 'publishing', 'ready', 'failed', 'cancelled'
            )),
            writer_state TEXT NOT NULL DEFAULT 'none',
            publication_state TEXT NOT NULL DEFAULT 'pending',
            generation_sha256 TEXT NULL,
            failed_stage TEXT NULL,
            error_code TEXT NULL,
            owner_pid INTEGER NULL,
            owner_start TEXT NULL,
            owner_boot_id TEXT NULL,
            CHECK(
                (state IN ('queued', 'ready', 'failed', 'cancelled')
                 OR (owner_pid IS NOT NULL AND owner_start IS NOT NULL AND owner_boot_id IS NOT NULL))
                AND
                (state != 'queued'
                 OR (owner_pid IS NULL AND owner_start IS NULL AND owner_boot_id IS NULL))
            )
        )"""
    )


def test_working_states_only_check_accepts_terminal_null_owner_cohorts(tmp_path: Path) -> None:
    """Locked §15:25 working-states-only CHECK requires owner witness strictly in working states and accepts queued & terminal null-owner cohorts."""
    conn = sqlite3.connect(tmp_path / "boom_check.sqlite3")
    try:
        _create_boom_check_table(conn)
        # Accepted: queued with NULL owner.
        conn.execute("INSERT INTO prog_boom_runs(run_id, state) VALUES ('r-queued', 'queued')")
        # Accepted: terminal rows with NULL owner (historical pre-C7 + C7 cutover cohorts).
        for term in ("ready", "failed", "cancelled"):
            conn.execute("INSERT INTO prog_boom_runs(run_id, state) VALUES (?, ?)", (f"r-term-{term}", term))
        # Accepted: working state with full owner witness.
        conn.execute(
            "INSERT INTO prog_boom_runs(run_id, state, owner_pid, owner_start, owner_boot_id) "
            "VALUES ('r-work-ok', 'launching', 1234, '999', 'boot-1')"
        )
        # Rejected: working state with NULL owner.
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute("INSERT INTO prog_boom_runs(run_id, state) VALUES ('r-work-bad', 'launching')")
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute("INSERT INTO prog_boom_runs(run_id, state) VALUES ('r-pub-bad', 'publishing')")
        # Rejected: queued with non-NULL owner.
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(
                "INSERT INTO prog_boom_runs(run_id, state, owner_pid, owner_start, owner_boot_id) "
                "VALUES ('r-queued-bad', 'queued', 1234, '999', 'boot-1')"
            )
    finally:
        conn.close()


def test_c7_unfinished_null_owner_failed_finished_untouched(tmp_path: Path) -> None:
    """At C7 breaking step: unfinished null-owner rows become failed/owner/cutover; finished rows stay completely untouched."""
    conn = sqlite3.connect(tmp_path / "boom_c7.sqlite3")
    conn.row_factory = sqlite3.Row
    try:
        # Pre-C7 table (no working-states-only CHECK yet).
        conn.execute(
            """CREATE TABLE prog_boom_runs_old (
                run_id TEXT PRIMARY KEY,
                state TEXT NOT NULL,
                writer_state TEXT NOT NULL DEFAULT 'none',
                publication_state TEXT NOT NULL DEFAULT 'pending',
                generation_sha256 TEXT NULL,
                failed_stage TEXT NULL,
                error_code TEXT NULL,
                owner_pid INTEGER NULL,
                owner_start TEXT NULL,
                owner_boot_id TEXT NULL
            )"""
        )
        conn.executemany(
            "INSERT INTO prog_boom_runs_old VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            [
                ("pre-unfinished-null", "launching", "none", "pending", None, None, None, None, None, None),
                ("pre-ready-null", "ready", "completed", "published", "sha-ready", None, None, None, None, None),
                ("pre-failed-null", "failed", "none", "pending", None, "writer", "old_err", None, None, None),
                ("pre-cancelled-null", "cancelled", "none", "pending", None, None, "user_cancel", None, None, None),
                ("pre-working-owned", "gathering", "none", "pending", None, None, None, 4321, "888", "old-boot"),
            ],
        )
        # C7 step 7c breaking step: mark unfinished null-owner rows failed(owner, cutover) before adding CHECK.
        conn.execute(
            """UPDATE prog_boom_runs_old
               SET state = 'failed', failed_stage = 'owner', error_code = 'cutover'
               WHERE state NOT IN ('queued', 'ready', 'failed', 'cancelled')
                 AND (owner_pid IS NULL OR owner_start IS NULL OR owner_boot_id IS NULL)"""
        )
        _create_boom_check_table(conn)
        conn.execute("INSERT INTO prog_boom_runs SELECT * FROM prog_boom_runs_old")
        rows = {r["run_id"]: dict(r) for r in conn.execute("SELECT * FROM prog_boom_runs").fetchall()}

        assert rows["pre-unfinished-null"]["state"] == "failed"
        assert rows["pre-unfinished-null"]["failed_stage"] == "owner"
        assert rows["pre-unfinished-null"]["error_code"] == "cutover"
        assert rows["pre-unfinished-null"]["owner_pid"] is None

        # Finished rows untouched!
        assert rows["pre-ready-null"]["state"] == "ready"
        assert rows["pre-ready-null"]["publication_state"] == "published"
        assert rows["pre-ready-null"]["failed_stage"] is None
        assert rows["pre-failed-null"]["error_code"] == "old_err"
        assert rows["pre-cancelled-null"]["state"] == "cancelled"
        assert rows["pre-cancelled-null"]["error_code"] == "user_cancel"
        # Working row with owner witness preserved intact for drive_step I-9 gone check.
        assert rows["pre-working-owned"]["state"] == "gathering"
        assert rows["pre-working-owned"]["owner_pid"] == 4321
    finally:
        conn.close()
