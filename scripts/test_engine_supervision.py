"""Targeted tests for Unit 4 4c-f5: F5 supervision store, Room readers, UnitNotices, Deadlines, F5 hooks, cutover, phone-links."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
import sqlite3
import subprocess
from typing import Any

import pytest

import oc_engine
import seat_roles
from engine import identity
from engine.alloc import schema as alloc_schema
from engine.msg.worker import pass_one
from engine.neon_gate import schema as neon_gate_schema
from engine.operations import schema as operations_schema
from engine.purge import schema as purge_schema
from engine.room import Room
from engine.state import (
    StateRefused,
    close_write_modules,
    messages as state_messages,
    resume_write_modules,
    schema as state_schema,
    seat_write_modules,
    sessions as state_sessions,
    start_write_modules,
)
from engine.state import cutover
from engine.store import Store
from engine.supervision import (
    SCHEMA_NAME,
    Deadlines,
    UnitNotices,
    check_in_seconds,
    ensure as ensure_supervision,
    reporting_seat_for,
)

_WITNESS = {"pid": 4242, "pid_start": 99001, "boot_id": "boot-sup-1"}


def _open_store(tmp_path: Path, *, with_supervision: bool = True) -> Store:
    store = Store.open(tmp_path / "engine.sqlite3", create=True)
    state_schema.ensure(store)
    alloc_schema.ensure(store)
    purge_schema.ensure(store)
    operations_schema.ensure(store)
    neon_gate_schema.ensure(store)
    with store.write("neon_gate") as tx:
        tx.execute(
            "INSERT OR IGNORE INTO neon_gate (id, state, set_at, set_by, version) "
            "VALUES (1, 'open', 1.0, 'cc-primary', 1)"
        )
    if with_supervision:
        ensure_supervision(store)
    return store


def _seed_session(
    tx: Any,
    sid: str,
    *,
    engine: str = "antigravity",
    role: str = "worker",
    program: str | None = None,
    seat: str | None = None,
    seat_number: int | None = None,
    holds_seat: int = 0,
    seat_input: int | None = None,
    generation: int | None = 1,
    model: str | None = "google/gemini-4-neon",
    requested_model: str | None = "google/gemini-4-neon",
    pid: int | None = 5001,
    pid_start: int | None = 7001,
    boot_id: str | None = "boot-sup-1",
    binding: str | None = "secret-binding",
    drained_generation: int | None = None,
    started_at: float = 1000.0,
    started_by_job: str | None = None,
    close_on_done: int = 0,
    close_requested_at: float | None = None,
    stopped_at: float | None = None,
    covered_seq: int = 0,
    cwd: str | None = None,
    effort: str | None = None,
) -> None:
    if engine == "opencode":
        generation = None
        model = None
        pid = None
        pid_start = None
        boot_id = None
        binding_sha = None
        cwd = None
        effort = None
    else:
        binding_sha = hashlib.sha256(binding.encode("utf-8")).hexdigest() if binding else None
    tx.execute(
        """INSERT INTO sessions (
            id, engine, program, socket, parent, role,
            model, requested_model, requested_ladder, requested_rung,
            generation, pid, pid_start, boot_id, binding_sha256, spool, read_offset,
            seat, seat_number, holds_seat, seat_input,
            covered_seq, stop_kind, stopped_at,
            context_tokens, context_window, context_at,
            started_at, started_by_job, close_requested_at, close_requested_by,
            engine_session_id, program_kind, transcript_path, run_dir, run_scope,
            drained_generation, close_on_done, label, excluded_families, prompt_source,
            cwd, effort
        ) VALUES (
            ?, ?, ?, NULL, NULL, ?,
            ?, ?, NULL, NULL,
            ?, ?, ?, ?, ?, NULL, NULL,
            ?, ?, ?, ?,
            ?, NULL, ?,
            NULL, NULL, NULL,
            ?, ?, ?, NULL,
            NULL, ?, NULL, NULL, NULL,
            ?, ?, NULL, '[]', NULL,
            ?, ?
        )""",
        (
            sid,
            engine,
            program,
            role,
            model,
            requested_model,
            generation,
            pid,
            pid_start,
            boot_id,
            binding_sha,
            seat,
            seat_number,
            holds_seat,
            seat_input,
            covered_seq,
            stopped_at,
            started_at,
            started_by_job,
            close_requested_at,
            "program" if program is not None else "freestanding",
            drained_generation,
            close_on_done,
            cwd,
            effort,
        ),
    )


def _core_row(
    sid: str,
    *,
    engine: str = "antigravity",
    role: str = "worker",
    seat: str | None = None,
    program: str | None = None,
    close_on_done: int = 0,
    binding: str = "bind-tok",
    started_at: float = 1000.0,
    cwd: str | None = None,
    effort: str | None = None,
) -> dict[str, Any]:
    row: dict[str, Any] = {
        "id": sid,
        "engine": engine,
        "role": role,
        "program": program,
        "program_kind": "program" if program is not None else "freestanding",
        "seat": seat,
        "close_on_done": close_on_done,
        "started_at": started_at,
        "requested_model": "google/gemini-4-neon" if engine == "antigravity" else "openai/gpt-6-sol",
    }
    if program is None:
        row["excluded_families"] = []
    if engine in ("claude", "antigravity"):
        row["generation"] = 1
        row["boot_id"] = "boot-sup-1"
        row["binding_sha256"] = hashlib.sha256(binding.encode("utf-8")).hexdigest()
        row["run_dir"] = "/tmp/run-sup"
        if cwd is not None:
            row["cwd"] = cwd
        if effort is not None:
            row["effort"] = effort
    return row


def _make_cgroup_files(tmp_path: Path, unit_name: str) -> tuple[Path, Path]:
    ns = tmp_path / f"ns_{unit_name}"
    if not ns.exists():
        ns.symlink_to(identity.INIT_CGROUP_NS)
    cg = tmp_path / f"cg_{unit_name}"
    cg.write_text(f"0::/system.slice/{unit_name}\n", encoding="utf-8")
    return cg, ns


# ---------------------------------------------------------------------------------------------- 1. Schema & cutover


def test_supervision_schema_idempotent_floors_and_constraints(tmp_path: Path) -> None:
    store = _open_store(tmp_path)
    try:
        assert ensure_supervision(store) == 1
        assert ensure_supervision(store) == 1
        row = store.read(
            "SELECT version, min_writer_version, min_reader_version FROM engine_schema WHERE name = ?",
            (SCHEMA_NAME,),
        )[0]
        assert (row["version"], row["min_writer_version"], row["min_reader_version"]) == (1, 1, 1)

        # Zero boot_id column on unit_notices.
        cols = {r["name"] for r in store.read("PRAGMA table_info(unit_notices)")}
        assert "boot_id" not in cols
        assert len(cols) == 15

        with store.write(("state", "supervision")) as tx:
            _seed_session(tx, "agy-c1", role="worker")
            msg, _ = state_messages.insert_message(
                tx,
                key="deadline:agy-c1:1",
                kind="ring",
                sender="claude-host",
                to="role:inbox",
                body="test",
                delivery="steer",
                wake="at:2000",
                now=1000.0,
            )
            mid = int(msg["id"])

            # deadline_n=0 requires deadline_id IS NULL.
            with pytest.raises(sqlite3.IntegrityError):
                tx.execute(
                    "INSERT INTO session_supervision VALUES ('agy-c1', 0, ?, NULL, 1, NULL)",
                    (mid,),
                )
            # deadline_n>=1 requires deadline_id IS NOT NULL.
            with pytest.raises(sqlite3.IntegrityError):
                tx.execute("INSERT INTO session_supervision VALUES ('agy-c1', 1, NULL, NULL, 1, NULL)")
            # auto_resume_on_mail in (0, 1) or NULL.
            with pytest.raises(sqlite3.IntegrityError):
                tx.execute("INSERT INTO session_supervision VALUES ('agy-c1', 0, NULL, NULL, 2, NULL)")
            # recovered_generations CHECK(generation = source_generation + 1).
            with pytest.raises(sqlite3.IntegrityError):
                tx.execute("INSERT INTO recovered_generations VALUES ('agy-c1', 3, 1)")
            # unit_notices CHECK meaning and source.
            with pytest.raises(sqlite3.IntegrityError):
                tx.execute(
                    "INSERT INTO unit_notices VALUES ('system','u',?,'bad','execution_failed','stop',"
                    "NULL,NULL,NULL,NULL,NULL,NULL,NULL,NULL,1000.0)",
                    (mid,),
                )
            with pytest.raises(sqlite3.IntegrityError):
                tx.execute(
                    "INSERT INTO unit_notices VALUES ('system','u',?,'fault','execution_failed','bad_src',"
                    "NULL,NULL,NULL,NULL,NULL,NULL,NULL,NULL,1000.0)",
                    (mid,),
                )
    finally:
        store.close()


def test_cutover_apply_7a_registers_and_applies_supervision(tmp_path: Path) -> None:
    names = [name for name, _fn in cutover.KEPT_SCHEMA_ENSURERS]
    assert "supervision" in names
    db_path = tmp_path / "engine.sqlite3"
    store = Store.open(db_path, create=True)
    store.close()
    res = cutover.apply_7a(db_path)
    assert "supervision" in res["kept_schemas"]
    assert res["versions"]["supervision"] == 1
    with Store.reader(db_path) as reader:
        tables = {
            r["name"]
            for r in reader.read("SELECT name FROM sqlite_master WHERE type = 'table'")
        }
        assert {"session_supervision", "recovered_generations", "unit_notices"} <= tables


# ---------------------------------------------------------------------------------------------- 2. Room readers


def test_room_supervision_readers_fail_closed_unknown_coverage_when_absent(tmp_path: Path) -> None:
    store = _open_store(tmp_path, with_supervision=False)
    try:
        room = Room(store)
        for ans in (
            room.deadline("agy-1"),
            room.auto_resume_intent("agy-1"),
            room.recovered_generation("agy-1", 2),
            room.unit_notice("system", "oc-engine.service"),
        ):
            assert ans["ok"] is False
            assert ans["code"] == "unknown_coverage"
    finally:
        store.close()


def test_room_supervision_readers_hit_not_found_tx_and_bad_args(tmp_path: Path) -> None:
    store = _open_store(tmp_path)
    try:
        room = Room(store)
        # Missing rows -> not_found.
        assert room.deadline("agy-miss")["code"] == "not_found"
        assert room.auto_resume_intent("agy-miss")["code"] == "not_found"
        assert room.recovered_generation("agy-miss", 2)["code"] == "not_found"
        assert room.unit_notice("system", "missing.service")["code"] == "not_found"

        # Invalid args -> invalid_argument.
        assert room.deadline("")["code"] == "invalid_argument"
        assert room.auto_resume_intent("   ")["code"] == "invalid_argument"
        assert room.recovered_generation("agy-1", 0)["code"] == "invalid_argument"
        assert room.recovered_generation("agy-1", True)["code"] == "invalid_argument"
        assert room.unit_notice("", "u")["code"] == "invalid_argument"

        # In-transaction visibility with tx=.
        with store.write(("state", "supervision")) as tx:
            _seed_session(tx, "agy-r1", role="worker")
            msg, _ = state_messages.insert_message(
                tx,
                key="deadline:agy-r1:1",
                kind="ring",
                sender="claude-host",
                to="role:inbox",
                body="due",
                delivery="steer",
                wake="at:2500.0",
                now=1000.0,
            )
            mid = int(msg["id"])
            tx.execute(
                "INSERT INTO session_supervision VALUES ('agy-r1', 1, ?, NULL, 1, 1234.5)",
                (mid,),
            )
            tx.execute("INSERT INTO recovered_generations VALUES ('agy-r1', 2, 1)")
            UnitNotices.stopped(
                tx,
                {
                    "manager": "system",
                    "unit": "oc-engine.service",
                    "meaning": "fault",
                    "reason": "execution_failed",
                    "source": "stop",
                    "sender": "engine",
                    "invocation_id": "inv-r1",
                    "service_result": "watchdog",
                    "exit_code": "killed",
                    "exit_status": 6,
                    "observed_at": 1500.0,
                },
            )
            dl = room.deadline("agy-r1", tx=tx)
            assert dl["ok"] is True
            assert dl["data"]["deadline_n"] == 1
            assert dl["data"]["deadline_id"] == mid
            assert dl["data"]["auto_resume_on_mail"] == 1
            assert dl["data"]["last_checkin_at"] == 1234.5
            assert dl["data"]["message"]["id"] == mid
            assert dl["data"]["message"]["state"] == "waiting"

            intent = room.auto_resume_intent("agy-r1", tx=tx)
            assert intent["ok"] is True and intent["data"]["auto_resume_on_mail"] == 1

            rec = room.recovered_generation("agy-r1", 2, tx=tx)
            assert rec["ok"] is True and rec["data"] == {"session": "agy-r1", "generation": 2, "source_generation": 1}

            un = room.unit_notice("system", "oc-engine.service", tx=tx)
            assert un["ok"] is True
            assert un["data"]["meaning"] == "fault"
            assert un["data"]["service_result"] == "watchdog"
            assert un["data"]["exit_code"] == "killed"
            assert un["data"]["exit_status"] == 6

        # Off-tx read after commit.
        assert room.deadline("agy-r1")["data"]["deadline_id"] == mid
        assert room.unit_notice("system", "oc-engine.service")["data"]["invocation_id"] == "inv-r1"
    finally:
        store.close()


# ---------------------------------------------------------------------------------------------- 3. UnitNotices


def test_unit_notices_unconditional_stopped_all_clear_and_observe_identity(tmp_path: Path) -> None:
    store = _open_store(tmp_path)
    try:
        with store.write(("state", "supervision")) as tx:
            # Unconditional non-success stopped publish (zero equal-cause dedup across distinct invocations).
            r1 = UnitNotices.stopped(
                tx,
                {
                    "manager": "system",
                    "unit": "oc-engine-daily.service",
                    "meaning": "fault",
                    "reason": "execution_failed",
                    "source": "stop",
                    "sender": "job:oc-engine-daily",
                    "invocation_id": "inv-1",
                    "service_result": "timeout",
                    "exit_code": "killed",
                    "exit_status": 15,
                    "observed_at": 1000.0,
                },
            )
            r2 = UnitNotices.stopped(
                tx,
                {
                    "manager": "system",
                    "unit": "oc-engine-daily.service",
                    "meaning": "fault",
                    "reason": "execution_failed",
                    "source": "stop",
                    "sender": "job:oc-engine-daily",
                    "invocation_id": "inv-2",
                    "service_result": "timeout",
                    "exit_code": "killed",
                    "exit_status": 15,
                    "observed_at": 1100.0,
                },
            )
            assert r1["published"] is True and r2["published"] is True
            assert r2["message_id"] != r1["message_id"]
            assert r2["supersedes"] == r1["message_id"]

            # observe() with matching 4-tuple and a NEW invocation_id -> NO-OP (invocation_id is never identity).
            obs_same = UnitNotices.observe(
                tx,
                {
                    "manager": "system",
                    "unit": "oc-engine-daily.service",
                    "meaning": "fault",
                    "reason": "execution_failed",
                    "source": "watch",
                    "sender": "job:oc-infra-watch",
                    "invocation_id": "inv-3",
                    "service_result": "timeout",
                    "exit_code": "killed",
                    "exit_status": 15,
                    "active_state": "failed",
                    "sub_state": "failed",
                    "observed_at": 1200.0,
                },
            )
            assert obs_same["published"] is False
            assert obs_same["action"] == "unchanged_fault"
            assert obs_same["message_id"] == r2["message_id"]

            # completed_run clears open fault once, then becomes a no-op.
            clr1 = UnitNotices.completed_run(
                tx,
                {
                    "manager": "system",
                    "unit": "oc-engine-daily.service",
                    "sender": "job:oc-engine-daily",
                    "invocation_id": "inv-ok",
                    "observed_at": 1300.0,
                },
            )
            assert clr1["published"] is True and clr1["meaning"] == "all_clear"
            assert clr1["supersedes"] == r2["message_id"]
            clr2 = UnitNotices.completed_run(
                tx,
                {
                    "manager": "system",
                    "unit": "oc-engine-daily.service",
                    "sender": "job:oc-engine-daily",
                    "invocation_id": "inv-ok-2",
                    "observed_at": 1400.0,
                },
            )
            assert clr2["published"] is False and clr2["action"] == "noop"

            # completed_pass no-op when no fault open, clears when fault open.
            assert UnitNotices.completed_pass(
                tx,
                {
                    "manager": "system",
                    "unit": "oc-engine.service",
                    "sender": "engine",
                    "observed_at": 1400.0,
                },
            )["published"] is False

            # infrastructure_failed strips volatile JSON fields (invocation_id, boot_id, last_run_time, LastRunTime).
            inf1 = UnitNotices.observe(
                tx,
                {
                    "manager": "windows",
                    "unit": "wsl-backup-watchdog",
                    "meaning": "fault",
                    "reason": "infrastructure_failed",
                    "source": "watch",
                    "sender": "job:oc-infra-watch",
                    "native_facts_json": json.dumps({
                        "LastTaskResult": 1,
                        "LastRunTime": "2026-12-15T01:00:00Z",
                        "boot_id": "b1",
                        "invocation_id": "i1",
                    }),
                    "observed_at": 1500.0,
                },
            )
            assert inf1["published"] is True
            inf2 = UnitNotices.observe(
                tx,
                {
                    "manager": "windows",
                    "unit": "wsl-backup-watchdog",
                    "meaning": "fault",
                    "reason": "infrastructure_failed",
                    "source": "watch",
                    "sender": "job:oc-infra-watch",
                    "native_facts_json": json.dumps({
                        "LastTaskResult": 1,
                        "LastRunTime": "2026-12-15T02:00:00Z",
                        "boot_id": "b2",
                        "invocation_id": "i2",
                    }),
                    "observed_at": 1600.0,
                },
            )
            assert inf2["published"] is False and inf2["action"] == "unchanged_fault"
            # Real native_facts change publishes a superseding notice.
            inf3 = UnitNotices.observe(
                tx,
                {
                    "manager": "windows",
                    "unit": "wsl-backup-watchdog",
                    "meaning": "fault",
                    "reason": "infrastructure_failed",
                    "source": "watch",
                    "sender": "job:oc-infra-watch",
                    "native_facts_json": json.dumps({"LastTaskResult": 2}),
                    "observed_at": 1700.0,
                },
            )
            assert inf3["published"] is True and inf3["supersedes"] == inf1["message_id"]

            # Invalid native_facts_json refuses loudly.
            with pytest.raises(StateRefused) as err:
                UnitNotices.observe(
                    tx,
                    {
                        "manager": "windows",
                        "unit": "bad-json",
                        "meaning": "fault",
                        "reason": "infrastructure_failed",
                        "source": "watch",
                        "sender": "job:oc-infra-watch",
                        "native_facts_json": "{not-json",
                        "observed_at": 1700.0,
                    },
                )
            assert err.value.code == "invalid_argument"

            # All other fault reasons: unit_missing, unit_masked, continuous_inactive, timer_inactive, read_unavailable.
            for idx, (reason, extra) in enumerate(
                [
                    ("unit_missing", {"active_state": "inactive", "sub_state": "dead"}),
                    ("unit_masked", {"active_state": "inactive", "sub_state": "dead"}),
                    ("continuous_inactive", {"active_state": "inactive", "sub_state": "dead"}),
                    ("timer_inactive", {"active_state": "inactive", "sub_state": "dead"}),
                    ("read_unavailable", {"error_code": "dbus_err"}),
                ],
                start=1,
            ):
                fact = {
                    "manager": "system",
                    "unit": f"u-{idx}.service",
                    "meaning": "fault",
                    "reason": reason,
                    "source": "watch",
                    "sender": "job:oc-infra-watch",
                    "observed_at": 1800.0,
                    **extra,
                }
                assert UnitNotices.observe(tx, fact)["published"] is True
                assert UnitNotices.observe(tx, fact)["published"] is False
    finally:
        store.close()


def test_cross_producer_stopped_plus_infra_watch_exec_main_produces_zero_second_notice(tmp_path: Path) -> None:
    store = _open_store(tmp_path)
    cg, ns = _make_cgroup_files(tmp_path, "oc-engine-daily.service")
    try:
        # 1. Stop hook publishes timeout kill fault.
        r_stop = oc_engine.stopped(
            store,
            env={
                "SERVICE_RESULT": "timeout",
                "EXIT_CODE": "2",
                "EXIT_STATUS": "15",
                "INVOCATION_ID": "inv-kill-1",
            },
            cgroup_file=cg,
            ns_link=ns,
            clock=lambda: 2000.0,
        )
        assert r_stop["ok"] is True and r_stop["action"] == "fault"

        # 2. unit_state parses ExecMainCode=2 / ExecMainStatus=15 from systemctl show output.
        def _fake_systemctl(cmd: list[str], **_kw: Any) -> subprocess.CompletedProcess[str]:
            assert "ExecMainCode" in cmd and "ExecMainStatus" in cmd
            stdout = (
                "LoadState=loaded\n"
                "UnitFileState=static\n"
                "ActiveState=failed\n"
                "SubState=failed\n"
                "Result=timeout\n"
                "InvocationID=inv-kill-1\n"
                "ExecMainCode=2\n"
                "ExecMainStatus=15\n"
            )
            return subprocess.CompletedProcess(cmd, 0, stdout, "")

        wunits = (oc_engine.WatchedUnit("oc-engine-daily.service", "system", "timer_service"),)
        r_watch = oc_engine.infra_watch(
            store,
            units=wunits,
            read_unit=lambda name, is_user: oc_engine.unit_state(
                name, user=is_user, properties=oc_engine.INFRA_WATCH_PROPERTIES, run=_fake_systemctl
            ),
            clock=lambda: 2060.0,
        )
        assert r_watch["ok"] is True
        assert r_watch["published"] == []
        assert r_watch["observations"][0]["notice_result"]["action"] == "unchanged_fault"
    finally:
        store.close()


def test_final_failure_never_mutates_unit_notices_and_deduplicates_with_alert(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    store = _open_store(tmp_path)
    try:
        with store.write(("state", "supervision")) as tx:
            r_fault = UnitNotices.stopped(
                tx,
                {
                    "manager": "system",
                    "unit": "oc-engine.service",
                    "meaning": "fault",
                    "reason": "execution_failed",
                    "source": "stop",
                    "sender": "engine",
                    "invocation_id": "inv-ff-1",
                    "service_result": "watchdog",
                    "exit_code": "killed",
                    "exit_status": 6,
                    "observed_at": 1000.0,
                },
            )
            r_clear = UnitNotices.completed_pass(
                tx,
                {
                    "manager": "system",
                    "unit": "oc-engine.service",
                    "sender": "engine",
                    "invocation_id": "inv-ff-2",
                    "observed_at": 1050.0,
                },
            )
            assert r_clear["published"] is True

        # Alert sends unit-final:system:oc-engine.service:inv-ff-1.
        monkeypatch.setattr(identity, "attested_unit", lambda **_kw: ("job", "oc-engine-alert"))
        launched: list[list[str]] = []
        r_alert = oc_engine.alert(
            store,
            env={
                "MONITOR_UNIT": "oc-engine.service",
                "MONITOR_INVOCATION_ID": "inv-ff-1",
                "MONITOR_SERVICE_RESULT": "watchdog",
                "MONITOR_EXIT_CODE": "2",
                "MONITOR_EXIT_STATUS": "6",
                "INVOCATION_ID": "inv-alert-self",
            },
            launch_unit=lambda cmd: launched.append(cmd) or subprocess.CompletedProcess(cmd, 0, "", ""),
            halt_lock_path=tmp_path / "no-halt.lock",
            clock=lambda: 1100.0,
        )
        assert r_alert["ok"] is True

        with store.write(("state", "supervision")) as tx:
            # Same invocation_id deduplicates (published=False, created=False) and does NOT reopen unit_notices!
            r_ff = UnitNotices.final_failure(
                tx,
                {
                    "manager": "system",
                    "unit": "oc-engine.service",
                    "sender": "job:oc-infra-watch",
                    "invocation_id": "inv-ff-1",
                    "fault_message_id": r_fault["message_id"],
                    "observed_at": 1110.0,
                },
            )
            assert r_ff["published"] is False and r_ff["created"] is False
            assert r_ff["message_id"] == r_alert["message_id"]

            # Absent invocation_id falls back to fault_message_id.
            r_no_inv = UnitNotices.final_failure(
                tx,
                {
                    "manager": "system",
                    "unit": "oc-engine.service",
                    "sender": "job:oc-infra-watch",
                    "invocation_id": None,
                    "fault_message_id": r_fault["message_id"],
                    "observed_at": 1120.0,
                },
            )
            assert r_no_inv["published"] is True
            assert r_no_inv["key"] == f"unit-final:system:oc-engine.service:{r_fault['message_id']}"

            # Both absent -> refuses loudly (zero timestamp key).
            with pytest.raises(StateRefused) as err:
                UnitNotices.final_failure(
                    tx,
                    {
                        "manager": "system",
                        "unit": "oc-engine.service",
                        "sender": "job:oc-infra-watch",
                        "invocation_id": None,
                        "fault_message_id": None,
                        "observed_at": 1130.0,
                    },
                )
            assert err.value.code == "invalid_argument"

        # unit_notices remained all_clear throughout.
        head = Room(store).unit_notice("system", "oc-engine.service")["data"]
        assert head["meaning"] == "all_clear"
        assert head["message_id"] == r_clear["message_id"]
    finally:
        store.close()


# ---------------------------------------------------------------------------------------------- 4. Deadlines & check_in_s


def test_reporting_seat_check_in_seconds_and_checkin(tmp_path: Path) -> None:
    # Exact 03.15:30 table.
    for role in ("worker", "helper", "seat", "conductor", "conductor_fork", "relay-leg", "relay-auditor", "base"):
        assert reporting_seat_for(role) == "role:inbox"
    assert reporting_seat_for("manager", seat="role:primary") == "role:inbox"
    assert reporting_seat_for("manager", seat=None) == "role:primary"
    for role in ("standing", "inbox", "desk", "allocator", "desk-run", "desk-grill", "desk-explain", "manager_fork"):
        assert reporting_seat_for(role) == "role:primary"
    for standing_seat in ("role:inbox", "role:desk", "role:allocator"):
        assert reporting_seat_for("worker", seat=standing_seat) == "role:primary"
    assert reporting_seat_for("worker", started_by_job="job:oc-engine-daily") == "role:primary"

    # Production config/seat_roles.toml [check_in_s] values + seat-aware standing lookup + fail-closed check_in_unconfigured.
    assert check_in_seconds("manager") == 7200
    assert check_in_seconds("conductor") == 3600
    assert check_in_seconds("worker") == 3600
    assert check_in_seconds("helper") == 3600
    assert check_in_seconds("base") == 3600
    assert check_in_seconds("standing") == 1800
    assert check_in_seconds("standing", seat=None) == 1800
    assert check_in_seconds("standing", seat="role:inbox") == 1800
    assert check_in_seconds("standing", seat="role:desk") == 3600
    assert check_in_seconds("standing", seat="role:allocator") == 1800
    assert check_in_seconds("inbox") == 1800
    assert check_in_seconds("desk") == 3600
    assert check_in_seconds("allocator") == 1800

    with pytest.raises(StateRefused) as err:
        check_in_seconds("unconfigured_role_xyz")
    assert err.value.code == "check_in_unconfigured"

    no_table = tmp_path / "no_check_in.toml"
    no_table.write_text(
        'schema_version = 1\n[roles]\nall = ["worker"]\nlaunchable_by_script = ["worker"]\n'
        'concurrency_capped = ["worker"]\nmanager_only = []\n',
        encoding="utf-8",
    )
    with pytest.raises(StateRefused) as err2:
        check_in_seconds("worker", path=no_table)
    assert err2.value.code == "check_in_unconfigured"

    # Deadlines.checkin attests I-3 caller, renews monotonically, stamps last_checkin_at, avoids forbidden prose.
    work_dir = tmp_path / "cwd"
    work_dir.mkdir()
    store = _open_store(tmp_path)
    try:
        with store.write(("state", "supervision")) as tx:
            _seed_session(tx, "ses-chk", engine="opencode", role="worker")
            c1 = Deadlines.checkin(tx, caller="ses-chk", env={}, now=2000.0)
            assert c1["deadline_n"] == 1
            assert c1["key"] == "deadline:ses-chk:1"
            assert c1["until"] == 5600.0
            assert c1["last_checkin_at"] == 2000.0

            c2 = Deadlines.checkin(tx, caller="ses-chk", until=9000.0, env={}, now=2500.0)
            assert c2["deadline_n"] == 2
            assert c2["key"] == "deadline:ses-chk:2"
            assert c2["supersedes"] == c1["deadline_id"]
            assert c2["last_checkin_at"] == 2500.0

        dl = Room(store).deadline("ses-chk")["data"]
        assert dl["deadline_n"] == 2
        assert dl["last_checkin_at"] == 2500.0
        body = dl["message"]["body"].lower()
        for forbidden in ("stuck", "idle", "hung", "answered"):
            assert forbidden not in body
        assert "inspect room for uncovered inputs as of this claim" not in body

        # Pre-seating standing-role births (`inbox`, `desk`, `allocator`, seat=None): X1 uses exact [check_in_s]
        # (inbox=1800, desk=3600, allocator=1800) and reports to role:primary; checkin renews to role:primary.
        with store.write(start_write_modules()) as tx:
            for standing_role in ("inbox", "desk", "allocator"):
                state_sessions.start(
                    tx,
                    core_row=_core_row(
                        f"agy-birth-{standing_role}",
                        role=standing_role,
                        seat=None,
                        cwd=str(work_dir),
                        effort="high",
                    ),
                    now=2000.0,
                )
        for standing_role, expected_wake in (
            ("inbox", "at:3800.0"),
            ("desk", "at:5600.0"),
            ("allocator", "at:3800.0"),
        ):
            s_dl = Room(store).deadline(f"agy-birth-{standing_role}")["data"]
            assert s_dl["deadline_n"] == 1
            assert s_dl["auto_resume_on_mail"] == 0
            assert s_dl["message"]["to"] == "role:primary"
            assert s_dl["message"]["wake"] == expected_wake

        with store.write(("state", "supervision")) as tx:
            c_in = Deadlines.checkin(
                tx,
                caller="agy-birth-inbox",
                env={"AGY_CONTEXT_GENERATION": "1", "AGY_CONTEXT_BINDING": "bind-tok"},
                now=2500.0,
            )
            assert c_in["deadline_n"] == 2
            assert c_in["to"] == "role:primary"
            assert c_in["until"] == 4300.0
    finally:
        store.close()


# ---------------------------------------------------------------------------------------------- 5. Real F5 hooks


def test_f5_hooks_x1_birth_resume_base_x2_x3_x5_x6_x13(tmp_path: Path) -> None:
    exts = identity.load_extension_fillers()
    assert "F5" in exts.pieces
    assert set(exts.context_for("F5").key_prefixes) == {"deadline:", "base-gone:"}
    for iface in ("X1", "X2", "X3", "X5", "X6", "X13", "X19", "X20"):
        assert exts.get_hook("F5", iface) is not None
        assert exts.store_modules_for("F5", iface) == frozenset({"supervision"})

    work_dir = tmp_path / "cwd"
    work_dir.mkdir()
    store = _open_store(tmp_path)
    try:
        # X1 birth via real sessions.start: Neon worker (default auto_resume=1), Neon manager primary (0),
        # explicit --no-auto-resume, conflicting flags refused, OpenCode case-4 manager bootstrap (sender=sid).
        with store.write(start_write_modules()) as tx:
            state_sessions.start(
                tx,
                core_row=_core_row("agy-w1", role="worker", cwd=str(work_dir), effort="high"),
                now=1000.0,
            )
            state_sessions.start(
                tx,
                core_row=_core_row("agy-mgr", role="manager", seat="role:primary", cwd=str(work_dir), effort="high"),
                now=1000.0,
            )
            state_sessions.start(
                tx,
                core_row=_core_row("agy-noar", role="conductor", cwd=str(work_dir), effort="high"),
                start_args={"no_auto_resume": True},
                now=1000.0,
            )
            state_sessions.start(
                tx,
                core_row=_core_row("ses-oc-mgr", engine="opencode", role="manager", seat="role:primary"),
                now=1000.0,
            )
            state_sessions.start(
                tx,
                core_row=_core_row("ses-oc-mgr-nonprim", engine="opencode", role="manager", seat=None),
                now=1000.0,
            )
            with pytest.raises(StateRefused) as bad_flags:
                state_sessions.start(
                    tx,
                    core_row=_core_row("agy-conflict", role="worker", cwd=str(work_dir), effort="high"),
                    start_args={"auto_resume": True, "no_auto_resume": True},
                    now=1000.0,
                )
            assert bad_flags.value.code == "invalid_argument"

        room = Room(store)
        w1_dl = room.deadline("agy-w1")["data"]
        assert w1_dl["deadline_n"] == 1
        assert w1_dl["auto_resume_on_mail"] == 1
        assert w1_dl["last_checkin_at"] is None
        assert w1_dl["message"]["sender"] == "claude-host"
        assert w1_dl["message"]["to"] == "role:primary"
        assert w1_dl["message"]["key"] == "deadline:agy-w1:1"

        agy_mgr_dl = room.deadline("agy-mgr")["data"]
        assert agy_mgr_dl["deadline_n"] == 0 and agy_mgr_dl["deadline_id"] is None and agy_mgr_dl["message"] is None
        assert room.auto_resume_intent("agy-mgr")["data"]["auto_resume_on_mail"] == 0
        assert room.auto_resume_intent("agy-noar")["data"]["auto_resume_on_mail"] == 0
        oc_dl = room.deadline("ses-oc-mgr")["data"]
        assert oc_dl["auto_resume_on_mail"] == 0
        assert oc_dl["deadline_n"] == 0 and oc_dl["deadline_id"] is None and oc_dl["message"] is None
        oc_nonprim_dl = room.deadline("ses-oc-mgr-nonprim")["data"]
        assert oc_nonprim_dl["auto_resume_on_mail"] == 0
        assert oc_nonprim_dl["deadline_n"] == 1
        assert oc_nonprim_dl["message"]["sender"] == "ses-oc-mgr-nonprim"
        assert oc_nonprim_dl["message"]["to"] == "role:primary"

        # Claude role='base' birth + real X3 work + resume monotonic deadline_n + base-gone supersession + X6 close.
        x1_hook = exts.get_hook("F5", "X1")
        assert x1_hook is not None
        with store.write(("state", "supervision")) as tx:
            _seed_session(tx, "cc-base", engine="claude", role="base", model="anthropic/claude-opus-5-5")
            x1_hook(
                tx,
                phase="record",
                mode="start",
                engine="claude",
                role="base",
                session="cc-base",
                generation=1,
                model=None,
                requested_model="anthropic/claude-opus-5-5",
                requested_ladder=None,
                requested_rung=None,
                parent=None,
                program=None,
                seat=None,
                caller="cc-mgr",
                start_args=None,
                native_source=None,
                preflight=None,
                start_key=None,
                now=1000.0,
            )
        base_dl = room.deadline("cc-base")["data"]
        assert base_dl["deadline_n"] == 0 and base_dl["deadline_id"] is None
        assert base_dl["auto_resume_on_mail"] == 0
        assert base_dl["base_gone_id"] is not None
        bg1 = store.read("SELECT * FROM messages WHERE id = ?", (base_dl["base_gone_id"],))[0]
        assert bg1["key"] == "base-gone:cc-base:1" and bg1["wake"] == "gone:cc-base" and bg1["to"] == "role:inbox"

        # X3 on warm prompt is NO-OP; X3 on real non-warm input issues deadline:cc-base:1.
        with store.write(("state", "supervision")) as tx:
            m_warm, _ = state_messages.insert_message(
                tx,
                key="warm:cc-base:1",
                kind="steer",
                sender="job:oc-base-warm",
                to="cc-base",
                body="warm",
                delivery="queue",
                wake="now",
                now=1010.0,
            )
            m_real, _ = state_messages.insert_message(
                tx,
                key="real:cc-base:1",
                kind="steer",
                sender="agy-mgr",
                to="cc-base",
                body="real task",
                delivery="steer",
                wake="now",
                now=1020.0,
            )
        r_warm = pass_one(
            store,
            int(m_warm["id"]),
            halt_lock_path=tmp_path / "no-halt.lock",
            host_send=lambda *_a: {"status": "written"},
            read_proc=lambda *_: "alive",
            capture_self_witness=lambda _: dict(_WITNESS),
            exts=exts,
            clock=lambda: 1030.0,
        )
        assert r_warm["outcome"] == "passed"
        assert room.deadline("cc-base")["data"]["deadline_n"] == 0

        r_real = pass_one(
            store,
            int(m_real["id"]),
            halt_lock_path=tmp_path / "no-halt.lock",
            host_send=lambda *_a: {"status": "written"},
            read_proc=lambda *_: "alive",
            capture_self_witness=lambda _: dict(_WITNESS),
            exts=exts,
            clock=lambda: 1040.0,
        )
        assert r_real["outcome"] == "passed"
        base_after_x3 = room.deadline("cc-base")["data"]
        assert base_after_x3["deadline_n"] == 1
        assert base_after_x3["message"]["sender"] == "engine"
        assert base_after_x3["message"]["key"] == "deadline:cc-base:1"
        assert base_after_x3["last_checkin_at"] is None  # X3 never stamps last_checkin_at

        # X13 host read is an explicit NO-OP (never returns waiting deadline).
        with store.write(("state", "supervision")) as tx:
            tx.execute("UPDATE sessions SET spool = '/tmp/spool-base' WHERE id = 'cc-base'")
            out_res = state_sessions.record_output(
                tx,
                session="cc-base",
                spool_generation=1,
                spool_path="/tmp/spool-base",
                read_offset=100,
                context_tokens=1000,
                context_window=200000,
                context_at=1050.0,
                now=1050.0,
            )
            assert out_res["updated"] is True
        assert room.deadline("cc-base")["data"]["message"]["state"] == "waiting"

        # Claude base resume preserves deadline_n=1 monotonically and supersedes base-gone:cc-base:2.
        with store.write(("state", "supervision")) as tx:
            tx.execute("UPDATE sessions SET generation = 2 WHERE id = 'cc-base'")
            x1_hook(
                tx,
                phase="record",
                mode="resume",
                engine="claude",
                role="base",
                session="cc-base",
                generation=2,
                model=None,
                requested_model="anthropic/claude-opus-5-5",
                requested_ladder=None,
                requested_rung=None,
                parent=None,
                program=None,
                seat=None,
                caller=None,
                start_args=None,
                native_source=None,
                preflight=None,
                start_key=None,
                now=1060.0,
            )
        base_resumed = room.deadline("cc-base")["data"]
        assert base_resumed["deadline_n"] == 1  # monotonic, never reset to 0!
        bg2 = store.read("SELECT * FROM messages WHERE id = ?", (base_resumed["base_gone_id"],))[0]
        assert bg2["key"] == "base-gone:cc-base:2" and bg2["supersedes"] == bg1["id"]

        # X6 close returns BOTH waiting deadline: and base-gone: rings as session_closed.
        with store.write(close_write_modules()) as tx:
            state_sessions.request_close(tx, session="cc-base", by="ses-oc-mgr", env={}, now=1070.0)
        d_closed = store.read("SELECT state, returned_why FROM messages WHERE id = ?", (base_resumed["deadline_id"],))[0]
        g_closed = store.read("SELECT state, returned_why FROM messages WHERE id = ?", (bg2["id"],))[0]
        assert (d_closed["state"], d_closed["returned_why"]) == ("returned", "session_closed")
        assert (g_closed["state"], g_closed["returned_why"]) == ("returned", "session_closed")

        # X2 seating: role:primary is exempt and cancels any prior waiting birth deadline with why='retired';
        # non-primary seats issue when none live and retire any previous holder's waiting deadline.
        with store.write(start_write_modules()) as tx:
            state_sessions.start(
                tx,
                core_row=_core_row("ses-mgr-2", engine="opencode", role="manager", seat=None),
                now=1075.0,
            )
        birth_dl_mgr2 = room.deadline("ses-mgr-2")["data"]
        assert birth_dl_mgr2["deadline_n"] == 1 and birth_dl_mgr2["message"]["state"] == "waiting"
        with store.write(seat_write_modules()) as tx:
            state_sessions.seat(
                tx,
                seat="role:primary",
                session="ses-mgr-2",
                expect_holder=None,
                number=1,
                first_input={
                    "key": "first:mgr2",
                    "kind": "steer",
                    "sender": "ses-mgr-2",
                    "body": "boot",
                    "delivery": "steer",
                },
                now=1080.0,
            )
        mgr2_dl = room.deadline("ses-mgr-2")["data"]
        assert mgr2_dl["deadline_n"] == 1
        assert mgr2_dl["message"]["state"] == "returned"
        assert mgr2_dl["message"]["returned_why"] == "retired"

        with store.write(seat_write_modules()) as tx:
            _seed_session(tx, "ses-desk-x2", engine="opencode", role="standing")
            state_sessions.seat(
                tx,
                seat="role:desk",
                session="ses-desk-x2",
                expect_holder=None,
                number=1,
                first_input={
                    "key": "first:desk-x2",
                    "kind": "steer",
                    "sender": "ses-mgr-2",
                    "body": "boot desk",
                    "delivery": "steer",
                },
                caller="ses-mgr-2",
                env={},
                now=1085.0,
            )
        desk_x2_dl = room.deadline("ses-desk-x2")["data"]
        assert desk_x2_dl["deadline_n"] == 1
        assert desk_x2_dl["message"]["sender"] == "ses-mgr-2"
        assert desk_x2_dl["message"]["to"] == "role:primary"
        assert desk_x2_dl["message"]["wake"] == "at:4685.0"  # role='standing' on role:desk -> 3600 s

        # Non-closing seat swap retires previous holder's waiting deadline with why='retired'.
        with store.write(seat_write_modules()) as tx:
            _seed_session(tx, "ses-desk-x2-next", engine="opencode", role="standing")
            state_sessions.seat(
                tx,
                seat="role:desk",
                session="ses-desk-x2-next",
                expect_holder="ses-desk-x2",
                first_input={
                    "key": "first:desk-x2-next",
                    "kind": "steer",
                    "sender": "ses-mgr-2",
                    "body": "boot desk 2",
                    "delivery": "steer",
                },
                caller="ses-mgr-2",
                env={},
                handoff_close_outgoing=False,
                now=1086.0,
            )
        prev_desk_dl = room.deadline("ses-desk-x2")["data"]
        assert prev_desk_dl["message"]["state"] == "returned"
        assert prev_desk_dl["message"]["returned_why"] == "retired"

        # X5 stop: arms/preserves deadline ONLY when owes_work is True; idle waiting or done stop
        # with nothing owed cancels any waiting deadline with why='covered'.
        with store.write(("state", "supervision")) as tx:
            _seed_session(tx, "ses-stop", engine="opencode", role="worker")
            m_work1, _ = state_messages.insert_message(
                tx,
                key="work:stop:1",
                kind="steer",
                sender="ses-mgr-2",
                to="ses-stop",
                body="step 1",
                delivery="steer",
                wake="now",
                now=1090.0,
            )
            m_work2, _ = state_messages.insert_message(
                tx,
                key="work:stop:2",
                kind="steer",
                sender="ses-mgr-2",
                to="ses-stop",
                body="step 2",
                delivery="steer",
                wake="now",
                now=1092.0,
            )
            tx.execute(
                "UPDATE messages SET state='passed', passed_to='ses-stop', passed_at=1091.0, passed_seq=1 WHERE id=?",
                (int(m_work1["id"]),),
            )
            tx.execute(
                "UPDATE messages SET state='passed', passed_to='ses-stop', passed_at=1093.0, passed_seq=2 WHERE id=?",
                (int(m_work2["id"]),),
            )
        # Covering only m_work1 while m_work2 is still owed -> arms waiting deadline.
        state_sessions.stop(store, caller="ses-stop", covers=int(m_work1["id"]), kind="waiting", env={}, now=1100.0)
        stop_dl1 = room.deadline("ses-stop")["data"]
        assert stop_dl1["deadline_n"] == 1 and stop_dl1["message"]["state"] == "waiting"

        # Covering m_work2 with kind='waiting' and nothing owed -> cancels deadline with why='covered'.
        state_sessions.stop(store, caller="ses-stop", covers=int(m_work2["id"]), kind="waiting", env={}, now=1120.0)
        stop_dl2 = room.deadline("ses-stop")["data"]
        assert stop_dl2["message"]["state"] == "returned"
        assert stop_dl2["message"]["returned_why"] == "covered"
    finally:
        store.close()


def test_x19_seat_cutoff_cohort_a_with_real_f5_filler(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Production config/field_ownership.toml declares both F5 filler and M3's job:oc-seat-cutoff actor.
    actors = identity.load_non_session_actors()
    assert actors["oc-seat-cutoff.service"]["id"] == "job:oc-seat-cutoff"
    assert actors["oc-seat-cutoff.service"]["acts"] == ["own_failure", "notice", "seat_cutoff_close"]
    monkeypatch.setattr(identity, "attested_unit", lambda **_kw: ("job", "oc-seat-cutoff"))

    store = _open_store(tmp_path)
    try:
        with store.write(("state", "supervision")) as tx:
            _seed_session(
                tx,
                "ses-inbox",
                engine="opencode",
                role="standing",
                seat="role:inbox",
                holds_seat=1,
                started_at=1000.0,
                stopped_at=None,
            )
            m1, _ = state_messages.insert_message(
                tx,
                key="in:1",
                kind="steer",
                sender="ses-inbox",
                to="role:inbox",
                body="item 1",
                delivery="steer",
                wake="now",
                now=1000.0,
            )
            tx.execute(
                "UPDATE messages SET state='passed', passed_to='ses-inbox', passed_at=1000.0, passed_seq=1 WHERE id=?",
                (int(m1["id"]),),
            )
            tx.execute(
                "UPDATE sessions SET seat_input = ? WHERE id = 'ses-inbox'",
                (int(m1["id"]),),
            )
            # Fresh checkin at t=4500 blocks cutoff at t=5000 (cutoff_s=3600).
            Deadlines.checkin(tx, caller="ses-inbox", env={}, now=4500.0)

        with pytest.raises(StateRefused) as err:
            with store.write(close_write_modules()) as tx:
                state_sessions.request_close(
                    tx,
                    session="ses-inbox",
                    attested_actor=True,
                    seat_cutoff=True,
                    now=5000.0,
                )
        assert err.value.code == "cutoff_not_elapsed"

        # Incoming X3 claim at t=8050 must NOT update last_checkin_at (still 4500.0).
        with store.write(("state", "supervision")) as tx:
            m2, _ = state_messages.insert_message(
                tx,
                key="in:2",
                kind="steer",
                sender="ses-inbox",
                to="role:inbox",
                body="item 2",
                delivery="steer",
                wake="now",
                now=8000.0,
            )
        r_pass = pass_one(
            store,
            int(m2["id"]),
            halt_lock_path=tmp_path / "no-halt.lock",
            opencode_prompt=lambda *_a, **_kw: (200, {"ok": True}),
            capture_self_witness=lambda _: dict(_WITNESS),
            clock=lambda: 8050.0,
        )
        assert r_pass["outcome"] == "passed"
        assert Room(store).deadline("ses-inbox")["data"]["last_checkin_at"] == 4500.0

        # At t=8200 (> 4500 + 3600), Cohort A admits close and X6 returns waiting deadline as session_closed.
        with store.write(close_write_modules()) as tx:
            res = state_sessions.request_close(
                tx,
                session="ses-inbox",
                attested_actor=True,
                seat_cutoff=True,
                now=8200.0,
            )
        assert res["changed"] is True
        dl = Room(store).deadline("ses-inbox")["data"]
        assert dl["message"]["state"] == "returned"
        assert dl["message"]["returned_why"] == "session_closed"
    finally:
        store.close()


def test_x20_and_x1_automatic_recovery_gate_one_crash_bound_and_manual_resume(tmp_path: Path) -> None:
    work_dir = tmp_path / "cwd"
    work_dir.mkdir()
    store = _open_store(tmp_path)
    try:
        with store.write(("state", "supervision")) as tx:
            # 1. auto_resume_on_mail = 0 -> refused auto_resume_not_enabled.
            _seed_session(tx, "agy-off", role="manager", drained_generation=1, cwd=str(work_dir), effort="high")
            tx.execute("INSERT INTO session_supervision VALUES ('agy-off', 0, NULL, NULL, 0, NULL)")
            m_off, _ = state_messages.insert_message(
                tx, key="k-off", kind="steer", sender="claude-host", to="agy-off",
                body="work", delivery="steer", wake="now", now=1000.0,
            )
            tx.execute(
                "UPDATE messages SET state='passed', passed_to='agy-off', passed_at=1001.0, passed_seq=1, generation=1 WHERE id=?",
                (int(m_off["id"]),),
            )

            # 2. auto_resume_on_mail = NULL -> refused auto_resume_not_enabled.
            _seed_session(tx, "agy-null", role="worker", drained_generation=1, cwd=str(work_dir), effort="high")
            tx.execute("INSERT INTO session_supervision VALUES ('agy-null', 0, NULL, NULL, NULL, NULL)")
            m_null, _ = state_messages.insert_message(
                tx, key="k-null", kind="steer", sender="claude-host", to="agy-null",
                body="work", delivery="steer", wake="now", now=1000.0,
            )
            tx.execute(
                "UPDATE messages SET state='passed', passed_to='agy-null', passed_at=1001.0, passed_seq=1, generation=1 WHERE id=?",
                (int(m_null["id"]),),
            )

            # 3. Absent session_supervision row -> refused auto_resume_not_enabled.
            _seed_session(tx, "agy-absent", role="worker", drained_generation=1, cwd=str(work_dir), effort="high")
            m_abs, _ = state_messages.insert_message(
                tx, key="k-abs", kind="steer", sender="claude-host", to="agy-absent",
                body="work", delivery="steer", wake="now", now=1000.0,
            )
            tx.execute(
                "UPDATE messages SET state='passed', passed_to='agy-absent', passed_at=1001.0, passed_seq=1, generation=1 WHERE id=?",
                (int(m_abs["id"]),),
            )

            # 4. auto_resume_on_mail = 1 -> admitted once, writes recovered_generations(S, 2, 1), second crash refused!
            _seed_session(tx, "agy-ok", role="worker", drained_generation=1, cwd=str(work_dir), effort="high")
            tx.execute("INSERT INTO session_supervision VALUES ('agy-ok', 0, NULL, NULL, 1, NULL)")
            m_ok, _ = state_messages.insert_message(
                tx, key="k-ok", kind="steer", sender="claude-host", to="agy-ok",
                body="work", delivery="steer", wake="now", now=1000.0,
            )
            tx.execute(
                "UPDATE messages SET state='passed', passed_to='agy-ok', passed_at=1001.0, passed_seq=1, generation=1 WHERE id=?",
                (int(m_ok["id"]),),
            )

        for sid in ("agy-off", "agy-null", "agy-absent"):
            with pytest.raises(StateRefused) as err:
                with store.write(resume_write_modules()) as tx:
                    state_sessions.next_generation(
                        tx,
                        session=sid,
                        expected_generation=1,
                        boot_id="boot-sup-1",
                        binding_sha256="b" * 64,
                        attested_peer="job:oc-session-recover",
                        now=2000.0,
                    )
            assert err.value.code == "auto_resume_not_enabled"
            assert Room(store).recovered_generation(sid, 2)["code"] == "not_found"

        # Admitted recovery for agy-ok: generation 1 -> 2, writes recovered_generations(agy-ok, 2, 1) and deadline:1.
        with store.write(resume_write_modules()) as tx:
            res = state_sessions.next_generation(
                tx,
                session="agy-ok",
                expected_generation=1,
                boot_id="boot-sup-1",
                binding_sha256="b" * 64,
                attested_peer="job:oc-session-recover",
                now=2000.0,
            )
        assert res["generation"] == 2
        rec = Room(store).recovered_generation("agy-ok", 2)
        assert rec["ok"] is True and rec["data"] == {"session": "agy-ok", "generation": 2, "source_generation": 1}
        dl = Room(store).deadline("agy-ok")["data"]
        assert dl["deadline_n"] == 1 and dl["message"]["sender"] == "claude-host"

        # Second crash on generation 2 -> refused already_auto_recovered (one-crash bound).
        with store.write("state") as tx:
            tx.execute("UPDATE sessions SET model = 'google/gemini-4-neon', drained_generation = 2 WHERE id = 'agy-ok'")
        with pytest.raises(StateRefused) as err2:
            with store.write(resume_write_modules()) as tx:
                state_sessions.next_generation(
                    tx,
                    session="agy-ok",
                    expected_generation=2,
                    boot_id="boot-sup-1",
                    binding_sha256="c" * 64,
                    attested_peer="job:oc-session-recover",
                    now=2100.0,
                )
        assert err2.value.code == "already_auto_recovered"
        assert Room(store).recovered_generation("agy-ok", 3)["code"] == "not_found"

        # Manual resume (attested_peer=None) skips X20, writes NO recovered_generations, preserves NULL on agy-null.
        with store.write(resume_write_modules()) as tx:
            res_manual = state_sessions.next_generation(
                tx,
                session="agy-ok",
                expected_generation=2,
                boot_id="boot-sup-1",
                binding_sha256="d" * 64,
                attested_peer=None,
                now=2200.0,
            )
            state_sessions.next_generation(
                tx,
                session="agy-null",
                expected_generation=1,
                boot_id="boot-sup-1",
                binding_sha256="e" * 64,
                attested_peer=None,
                now=2200.0,
            )
        assert res_manual["generation"] == 3
        assert Room(store).recovered_generation("agy-ok", 3)["code"] == "not_found"
        assert Room(store).auto_resume_intent("agy-null")["data"]["auto_resume_on_mail"] is None
    finally:
        store.close()


# ---------------------------------------------------------------------------------------------- 6. phone-links scope


def test_cgroup_ns_pin_registry_row_is_a_judged_continuous_service() -> None:
    """The root boot pin is one unit4 continuous_service row (no timer, no halt_class); infra-watch judges its oneshot."""
    rows = [r for r in oc_engine._load_unit_registry_rows() if r["unit"] == "oc-cgroup-ns-pin.service"]
    assert rows == [{
        "unit": "oc-cgroup-ns-pin.service",
        "owner_unit": "unit4",
        "manager": "system",
        "class": "continuous_service",
    }]
    wunit = oc_engine.WatchedUnit("oc-cgroup-ns-pin.service", "system", "continuous_service")
    assert [u for u in oc_engine.WATCHED_UNITS if u.name == wunit.name] == [wunit]

    def judge(active: str, sub: str) -> str:
        obs = {"ok": True, "load_state": "loaded", "active_state": active, "sub_state": sub, "result": "success"}
        return oc_engine._classify_watched_unit(wunit, obs, now=1.0)[0]

    assert judge("active", "exited") == "all_clear"  # Type=oneshot + RemainAfterExit=yes after the boot write
    assert judge("inactive", "dead") == "fault"  # stopped by hand
    assert judge("failed", "failed") == "fault"  # the boot write failed


def test_phone_links_system_scope_and_own_failure_attestation(tmp_path: Path) -> None:
    pl_units = [u for u in oc_engine.WATCHED_UNITS if u.name == "oc-phone-links.service"]
    assert pl_units == [oc_engine.WatchedUnit("oc-phone-links.service", "system", "continuous_service")]

    actors = identity.load_non_session_actors()
    assert "oc-phone-links.service" in actors
    assert actors["oc-phone-links.service"]["id"] == "job:oc-phone-links"
    assert actors["oc-phone-links.service"]["acts"] == ["own_failure"]

    store = _open_store(tmp_path)
    cg, ns = _make_cgroup_files(tmp_path, "oc-phone-links.service")
    try:
        res = oc_engine.stopped(
            store,
            env={
                "SERVICE_RESULT": "exit-code",
                "EXIT_CODE": "1",
                "EXIT_STATUS": "1",
                "INVOCATION_ID": "inv-pl-1",
            },
            cgroup_file=cg,
            ns_link=ns,
            clock=lambda: 3000.0,
        )
        assert res["ok"] is True
        assert res["sender"] == "job:oc-phone-links"
        assert res["action"] == "fault"
        head = Room(store).unit_notice("system", "oc-phone-links.service")["data"]
        assert head["meaning"] == "fault"
        assert head["exit_code"] == "exited"
        assert head["exit_status"] == 1
    finally:
        store.close()
