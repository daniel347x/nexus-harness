"""Targeted tests for Unit 4 4b U4-P3 pass process (`engine.msg.worker.pass_one`)."""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from engine.msg.worker import ROOM_ANSWER_CMD, evaluate_wake, pass_one
from engine.state import CoreExtensions, StateRefused
from engine.state import messages as state_messages
from engine.state import schema as state_schema
from engine.store import Store
from engine.supervision import schema as supervision_schema
from engine.purge import schema as purge_schema
from engine.operations import ensure as operations_ensure

_WITNESS = {"pid": 4242, "pid_start": 99001, "boot_id": "boot-test-1"}
_CATALOG: dict[str, Any] = {
    "models": {
        "anthropic/claude-opus-5-5": {"family": "anthropic", "provider": "anthropic"},
        "openai/gpt-6-sol": {"family": "openai", "provider": "openai"},
        "google/gemini-4-neon": {"family": "google", "provider": "google"},
        "deepseek/deepseek-v4": {"family": "chinese", "provider": "deepseek"},
    },
    "ladders": {
        "safe_ladder": ["openai/gpt-6-sol", "google/gemini-4-neon"],
        "mixed_ladder": ["openai/gpt-6-sol", "deepseek/deepseek-v4"],
    },
}


def _open_store(tmp_path: Path) -> Store:
    store = Store.open(tmp_path / "engine.sqlite3", create=True)
    state_schema.ensure(store)
    supervision_schema.ensure(store)
    purge_schema.ensure(store)
    operations_ensure(store)
    return store


def _seed_program(
    tx: Any,
    prog_id: str,
    *,
    lifecycle: str = "open",
    excluded_families: list[str] | None = None,
) -> None:
    tx.execute(
        """INSERT INTO programs (
            id, kind, title, started_at, started_by, excluded_families, lifecycle
        ) VALUES (?, 'full', 'Test Program', 1000.0, 'cc-mgr', ?, ?)""",
        (prog_id, json.dumps(excluded_families if excluded_families is not None else []), lifecycle),
    )


def _seed_session(
    tx: Any,
    sid: str,
    *,
    engine: str = "claude",
    role: str = "worker",
    program: str | None = None,
    model: str | None = "anthropic/claude-opus-5-5",
    requested_model: str | None = "anthropic/claude-opus-5-5",
    requested_ladder: str | None = None,
    generation: int | None = 1,
    pid: int | None = 5001,
    pid_start: int | None = 7001,
    boot_id: str | None = "boot-test-1",
    seat: str | None = None,
    seat_number: int | None = None,
    holds_seat: int = 0,
    seat_input: int | None = None,
    stopped: bool = False,
    excluded_families: list[str] | None = None,
) -> None:
    if engine == "opencode":
        generation = None
        pid = None
        pid_start = None
        boot_id = None
    tx.execute(
        """INSERT INTO sessions (
            id, engine, program, socket, parent, role,
            model, requested_model, requested_ladder, requested_rung,
            generation, pid, pid_start, boot_id, binding_sha256, spool, read_offset,
            seat, seat_number, holds_seat, seat_input,
            covered_seq, stop_kind, stopped_at,
            context_tokens, context_window, context_at,
            started_at, started_by_job, live_state, stop_act_generation,
            engine_session_id, program_kind, transcript_path, run_dir, run_scope,
            drained_generation, close_on_done, label, excluded_families, prompt_source
        ) VALUES (
            ?, ?, ?, NULL, NULL, ?,
            ?, ?, ?, NULL,
            ?, ?, ?, ?, NULL, NULL, NULL,
            ?, ?, ?, ?,
            0, NULL, NULL,
            NULL, NULL, NULL,
            1000.0, NULL, ?, ?,
            NULL, ?, NULL, NULL, NULL,
            NULL, 0, NULL, ?, NULL
        )""",
        (
            sid,
            engine,
            program,
            role,
            model,
            requested_model,
            requested_ladder,
            generation,
            pid,
            pid_start,
            boot_id,
            seat,
            seat_number,
            holds_seat,
            seat_input,
            "stopped" if stopped else "running",
            generation if stopped else None,
            "program" if program else "freestanding",
            json.dumps(excluded_families) if excluded_families is not None else None,
        ),
    )


def _insert_msg(
    tx: Any,
    *,
    key: str,
    to: str,
    body: str = "hello",
    kind: str = "steer",
    delivery: str = "steer",
    sender: str = "cc-mgr",
    wake: str = "now",
    now: float = 1000.0,
) -> int:
    row, _ = state_messages.insert_message(
        tx,
        key=key,
        kind=kind,
        sender=sender,
        to=to,
        body=body,
        delivery=delivery,
        wake=wake,
        now=now,
    )
    return int(row["id"])


def _empty_exts() -> CoreExtensions:
    return CoreExtensions(hooks={}, store_modules={}, contexts={}, pieces=())

def _seed_deleted(tx: Any, sid: str, engine: str = "claude") -> None:
    tx.execute(
        "INSERT INTO purges (target, engine, engine_session_id, state, plan_count, members_json) "
        "VALUES (?, ?, 'private-native', 'purged', 0, '[]')", (sid, engine),
    )


@pytest.mark.parametrize("engine", ["claude", "antigravity"])
@pytest.mark.parametrize("message_state", ["waiting", "passed"])
@pytest.mark.parametrize("process_state", ["alive", "gone", "not known"])
@pytest.mark.parametrize("kind", ["ring", "steer"])
def test_covered_wake_process_liveness_before_and_after_pass(
    tmp_path: Path, engine: str, message_state: str, process_state: str, kind: str,
) -> None:
    store = _open_store(tmp_path)
    boot_path = tmp_path / "boot_id"
    boot_path.write_text("boot-test-1", encoding="utf-8")
    reads: list[tuple[Any, ...]] = []

    def read_proc(pid: Any, pid_start: Any, boot_id: Any, *, boot_id_path: Path) -> str:
        reads.append((pid, pid_start, boot_id, boot_id_path))
        return process_state

    try:
        with store.write("state") as tx:
            _seed_session(tx, "cc-mgr", role="manager")
            _seed_session(tx, "worker", engine=engine)
            mid = _insert_msg(tx, key="watched-input", to="worker")
            if message_state == "passed":
                tx.execute(
                    "UPDATE messages SET state = 'passed', passed_to = 'worker', passed_seq = 1 WHERE id = ?",
                    (mid,),
                )
            result = evaluate_wake(
                tx, {"wake": f"covered:{mid}", "kind": kind}, now=1100.0,
                read_proc=read_proc, boot_id_path=boot_path,
            )
        expected = (True, "gone" if kind == "ring" else None, "process gone")
        assert result == (expected if process_state == "gone" else (False, None, None))
        assert reads == [(5001, 7001, "boot-test-1", boot_path)]
    finally:
        store.close()


@pytest.mark.parametrize("engine", ["claude", "antigravity", "opencode"])
@pytest.mark.parametrize("message_state", ["waiting", "passed"])
@pytest.mark.parametrize("kind", ["ring", "steer"])
def test_covered_wake_does_not_fire_on_an_act_stop(
    tmp_path: Path, engine: str, message_state: str, kind: str,
) -> None:
    store = _open_store(tmp_path)

    def no_process_read(*_args: Any, **_kwargs: Any) -> str:
        raise AssertionError("A recorded close releases the wake without a process read")

    try:
        with store.write("state") as tx:
            _seed_session(tx, "cc-mgr", role="manager")
            _seed_session(tx, "worker", engine=engine, stopped=True)
            mid = _insert_msg(tx, key="closed-input", to="worker")
            if message_state == "passed":
                tx.execute(
                    "UPDATE messages SET state = 'passed', passed_to = 'worker', passed_seq = 1 WHERE id = ?",
                    (mid,),
                )
            assert evaluate_wake(
                tx, {"wake": f"covered:{mid}", "kind": kind}, now=1100.0, read_proc=no_process_read,
            ) == (False, None, None)
    finally:
        store.close()


@pytest.mark.parametrize("terminal", ["covered", "returned", "deleted", "gone"])
@pytest.mark.parametrize("kind", ["ring", "steer"])
def test_covered_wake_waits_for_newest_generation_carry(
    tmp_path: Path, terminal: str, kind: str,
) -> None:
    store = _open_store(tmp_path)
    boot_path = tmp_path / "boot_id"
    boot_path.write_text("boot-test-1", encoding="utf-8")
    try:
        with store.write(("purge", "state")) as tx:
            _seed_session(tx, "cc-mgr", role="manager")
            _seed_session(tx, "worker")
            m1 = _insert_msg(tx, key="generation-one-input", to="worker")
            tx.execute(
                """UPDATE messages SET state = 'passed', passed_to = 'worker',
                   generation = 1, passed_seq = 1 WHERE id = ?""", (m1,),
            )
            carried, _ = state_messages.carry(tx, m1, now=1010.0)
            c1 = int(carried["id"])
            later = _insert_msg(tx, key="generation-two-steer", to="worker")
            tx.execute(
                """UPDATE messages SET state = 'passed', passed_to = 'worker',
                   generation = 2, passed_seq = 2 WHERE id = ?""", (later,),
            )
            tx.execute("UPDATE sessions SET generation = 2, covered_seq = 2 WHERE id = 'worker'")

            # Neither the old passed_seq nor the later steer's cover covers the waiting carry.
            for watched in (m1, c1):
                assert evaluate_wake(
                    tx, {"wake": f"covered:{watched}", "kind": kind}, now=1100.0,
                    read_proc=lambda *args, **kwargs: "alive", boot_id_path=boot_path,
                ) == (False, None, None)

            tx.execute(
                """UPDATE messages SET state = 'passing', passed_to = 'worker',
                   generation = 2 WHERE id = ?""", (c1,),
            )
            assert evaluate_wake(
                tx, {"wake": f"covered:{m1}", "kind": kind}, now=1100.0,
                read_proc=lambda *args, **kwargs: "alive", boot_id_path=boot_path,
            ) == (False, None, None)
            tx.execute("UPDATE messages SET state = 'passed', passed_seq = 3 WHERE id = ?", (c1,))
            assert evaluate_wake(
                tx, {"wake": f"covered:{m1}", "kind": kind}, now=1100.0,
                read_proc=lambda *args, **kwargs: "alive", boot_id_path=boot_path,
            ) == (False, None, None)
            # Return to waiting for the non-coverage cases: close and gone are independent facts.
            if terminal != "covered":
                tx.execute(
                    "UPDATE messages SET state = 'waiting', passed_to = NULL, passed_seq = NULL WHERE id = ?",
                    (c1,),
                )
            if terminal == "covered":
                tx.execute("UPDATE sessions SET covered_seq = 3, stop_kind = 'partial' WHERE id = 'worker'")
            elif terminal == "returned":
                tx.execute("UPDATE messages SET state = 'returned', returned_why = 'session_deleted' WHERE id = ?", (c1,))
            elif terminal == "deleted":
                _seed_deleted(tx, "worker")

            label = "covered:partial" if terminal == "covered" else terminal
            for watched in (m1, c1):
                assert evaluate_wake(
                    tx, {"wake": f"covered:{watched}", "kind": kind}, now=1100.0,
                    read_proc=lambda *args, **kwargs: "gone" if terminal == "gone" else "alive",
                    boot_id_path=boot_path,
                ) == (True, label if kind == "ring" else None, "process gone" if terminal == "gone" else None)
    finally:
        store.close()


def test_covered_wake_from_a_carry_selects_newest_row_of_its_root(tmp_path: Path) -> None:
    store = _open_store(tmp_path)
    try:
        with store.write("state") as tx:
            _seed_session(tx, "cc-mgr", role="manager")
            _seed_session(tx, "worker", engine="opencode")
            m1 = _insert_msg(tx, key="root-input", to="worker")
            c1 = int(state_messages.carry(tx, m1, now=1010.0)[0]["id"])
            c2 = int(state_messages.carry(tx, c1, now=1020.0)[0]["id"])
            tx.execute("UPDATE messages SET state = 'returned', returned_why = 'session_closed' WHERE id IN (?, ?)", (m1, c1))
            # An unrelated newer returned row must not be mistaken for this root's newest row.
            unrelated = _insert_msg(tx, key="unrelated-input", to="worker")
            tx.execute("UPDATE messages SET state = 'returned', returned_why = 'session_closed' WHERE id = ?", (unrelated,))
            for watched in (m1, c1, c2):
                assert evaluate_wake(
                    tx, {"wake": f"covered:{watched}", "kind": "ring"}, now=1100.0,
                ) == (False, None, None)
            tx.execute("UPDATE messages SET state = 'returned', returned_why = 'session_closed' WHERE id = ?", (c2,))
            for watched in (m1, c1, c2):
                assert evaluate_wake(
                    tx, {"wake": f"covered:{watched}", "kind": "ring"}, now=1100.0,
                ) == (True, "returned", None)
    finally:
        store.close()


@pytest.mark.parametrize("seat", ["role:inbox", "program:[ap:WAKE]"])
def test_covered_wake_resolves_current_seat_holder_and_prefers_passed_to(tmp_path: Path, seat: str) -> None:
    store = _open_store(tmp_path)
    try:
        with store.write("state") as tx:
            _seed_session(tx, "cc-mgr", role="manager")
            _seed_program(tx, "[ap:WAKE]")
            _seed_session(tx, "retired", engine="opencode", seat=seat, seat_number=1,
                          holds_seat=0, stopped=True)
            _seed_session(tx, "current", engine="opencode", seat=seat, seat_number=2, holds_seat=1)
            mid = _insert_msg(tx, key="seat-input", to=seat)
            wake = {"wake": f"covered:{mid}", "kind": "ring"}
            assert evaluate_wake(tx, wake, now=1100.0) == (False, None, None)
            tx.execute("UPDATE messages SET state = 'passed', passed_to = 'retired', passed_seq = 1 WHERE id = ?", (mid,))
            assert evaluate_wake(tx, wake, now=1100.0) == (False, None, None)
            tx.execute("UPDATE messages SET state = 'waiting', passed_to = NULL, passed_seq = NULL WHERE id = ?", (mid,))
            tx.execute("UPDATE sessions SET live_state = 'stopped' WHERE id = 'current'")
            assert evaluate_wake(tx, wake, now=1100.0) == (False, None, None)
    finally:
        store.close()


def test_covered_wake_uses_private_i9_boot_path_and_preserves_reboot_detail(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from engine.state import process

    store = _open_store(tmp_path)
    boot_path = tmp_path / "boot_id"
    proc_root = tmp_path / "proc"
    proc_root.mkdir()
    monkeypatch.setattr(process, "PROC", proc_root)
    boot_path.write_text("boot-test-2", encoding="utf-8")
    try:
        with store.write("state") as tx:
            _seed_session(tx, "cc-mgr", role="manager")
            _seed_session(tx, "worker")
            mid = _insert_msg(tx, key="reboot-input", to="worker")
            wake = {"wake": f"covered:{mid}", "kind": "ring"}
            assert evaluate_wake(tx, wake, now=1100.0, boot_id_path=boot_path) == (True, "gone", "host rebooted")
            boot_path.write_text("boot-test-1", encoding="utf-8")
            assert evaluate_wake(tx, wake, now=1100.0, boot_id_path=boot_path) == (True, "gone", "process gone")
            boot_path.unlink()
            assert evaluate_wake(tx, wake, now=1100.0, boot_id_path=boot_path) == (False, None, None)
    finally:
        store.close()


def test_covered_wake_missing_message_or_session_holds(tmp_path: Path) -> None:
    store = _open_store(tmp_path)
    try:
        with store.write("state") as tx:
            assert evaluate_wake(tx, {"wake": "covered:999", "kind": "ring"}, now=1100.0) == (False, None, None)
            _seed_session(tx, "cc-mgr", role="manager")
            mid = _insert_msg(tx, key="missing-holder", to="role:inbox")
            assert evaluate_wake(tx, {"wake": f"covered:{mid}", "kind": "ring"}, now=1100.0) == (False, None, None)
    finally:
        store.close()


def test_claim_rechecks_predicates(tmp_path: Path) -> None:
    store = _open_store(tmp_path)
    try:
        with store.write("state") as tx:
            _seed_session(tx, "cc-mgr", role="manager")
            _seed_session(tx, "cc-target", engine="claude", stopped=True)
            mid = _insert_msg(tx, key="k1", to="cc-target", body="do work")

        called: list[Any] = []
        res = pass_one(
            store,
            mid,
            halt_lock_path=tmp_path / "no-halt.lock",
            host_send=lambda eng, payload: called.append((eng, payload)) or {"status": "written"},
            read_proc=lambda *_: "alive",
            capture_self_witness=lambda _: dict(_WITNESS),
            exts=_empty_exts(),
        )
        assert res["claimed"] is False
        assert res["reason"] == "session_stopped"
        assert called == []

        # Live Claude process reading gone or not known also refuses claim.
        with store.write("state") as tx:
            _seed_session(tx, "cc-live", engine="claude")
            mid2 = _insert_msg(tx, key="k2", to="cc-live", body="work")
        for pstate in ("gone", "not known"):
            res2 = pass_one(
                store,
                mid2,
                halt_lock_path=tmp_path / "no-halt.lock",
                host_send=lambda eng, payload: called.append((eng, payload)) or {"status": "written"},
                read_proc=lambda *_, s=pstate: s,
                capture_self_witness=lambda _: dict(_WITNESS),
                exts=_empty_exts(),
            )
            assert res2["claimed"] is False
            assert called == []
    finally:
        store.close()


def test_ordinary_pass_one_exits_zero_on_halt_lock_and_recovery_pass_rechecks_x21(tmp_path: Path) -> None:
    store = _open_store(tmp_path)
    try:
        halt_lock = tmp_path / "halt.lock"
        halt_lock.write_text(json.dumps({"state": "halted", "incident": "inc-42"}), encoding="utf-8")

        with store.write("state") as tx:
            _seed_session(tx, "cc-mgr", role="manager", seat="role:primary", seat_number=1, holds_seat=1)
            _seed_session(tx, "cc-rec", role="manager_fork")
            _seed_session(tx, "cc-other", role="worker")
            m_rec = _insert_msg(tx, key="k-rec", to="cc-rec", body="recovery M1")
            m_other = _insert_msg(tx, key="k-other", to="cc-other", body="ordinary work")

        # Ordinary pass-one (no --halt-incident) exits without claiming while halt.lock exists.
        sent: list[Any] = []
        r_ord = pass_one(
            store,
            m_rec,
            halt_lock_path=halt_lock,
            host_send=lambda eng, p: sent.append(p) or {"status": "written"},
            read_proc=lambda *_: "alive",
            capture_self_witness=lambda _: dict(_WITNESS),
            exts=_empty_exts(),
        )
        assert r_ord["claimed"] is False
        assert r_ord["outcome"] == "halted"
        assert sent == []

        # Recovery pass-one without F8 X21 fails closed with required_piece_missing:F8.
        with pytest.raises(StateRefused) as exc_info:
            pass_one(
                store,
                m_rec,
                halt_incident="inc-42",
                halt_lock_path=halt_lock,
                host_send=lambda eng, p: sent.append(p) or {"status": "written"},
                read_proc=lambda *_: "alive",
                capture_self_witness=lambda _: dict(_WITNESS),
                exts=_empty_exts(),
            )
        assert exc_info.value.code == "required_piece_missing:F8"

        # With a test-named X21 double admitting only cc-rec for inc-42:
        x21_calls: list[tuple[str, str]] = []

        def _x21_double(tx: Any, *, resolved_to: str, incident_id: str) -> None:
            x21_calls.append((resolved_to, incident_id))
            if incident_id == "inc-42" and resolved_to == "cc-rec":
                return
            raise StateRefused("halt_in_force", f"{resolved_to} held during {incident_id}")

        exts = CoreExtensions(hooks={"X21": [("F8", _x21_double)]}, store_modules={}, contexts={}, pieces=("F8",))

        # Wrong incident exits without claiming and never calls X21.
        r_wrong = pass_one(
            store,
            m_rec,
            halt_incident="inc-99",
            halt_lock_path=halt_lock,
            host_send=lambda eng, p: sent.append(p) or {"status": "written"},
            read_proc=lambda *_: "alive",
            capture_self_witness=lambda _: dict(_WITNESS),
            exts=exts,
        )
        assert r_wrong["claimed"] is False
        assert r_wrong["reason"] == "halt_incident_mismatch"
        assert x21_calls == []

        # Non-admitted target refused by X21 inside claim tx.
        r_held = pass_one(
            store,
            m_other,
            halt_incident="inc-42",
            halt_lock_path=halt_lock,
            host_send=lambda eng, p: sent.append(p) or {"status": "written"},
            read_proc=lambda *_: "alive",
            capture_self_witness=lambda _: dict(_WITNESS),
            exts=exts,
        )
        assert r_held["claimed"] is False
        assert r_held["reason"] == "halt_in_force"
        assert x21_calls == [("cc-other", "inc-42")]

        # Admitted recovery session delivers cleanly.
        r_ok = pass_one(
            store,
            m_rec,
            halt_incident="inc-42",
            halt_lock_path=halt_lock,
            host_send=lambda eng, p: sent.append(p) or {"status": "written"},
            read_proc=lambda *_: "alive",
            capture_self_witness=lambda _: dict(_WITNESS),
            exts=exts,
        )
        assert r_ok["claimed"] is True
        assert r_ok["outcome"] == "passed"
        assert len(sent) == 1
        assert ("cc-rec", "inc-42") in x21_calls

        # Unreadable/malformed halt.lock fails closed for both ordinary and recovery passes.
        halt_lock.write_text("{not-json", encoding="utf-8")
        r_bad = pass_one(
            store,
            m_other,
            halt_incident="inc-42",
            halt_lock_path=halt_lock,
            host_send=lambda eng, p: sent.append(p) or {"status": "written"},
            read_proc=lambda *_: "alive",
            capture_self_witness=lambda _: dict(_WITNESS),
            exts=exts,
        )
        assert r_bad["claimed"] is False
        assert r_bad["reason"] == "halt_lock_unreadable"
    finally:
        store.close()


def test_opencode_claim_uses_stored_fact_never_a_process_read(tmp_path: Path) -> None:
    store = _open_store(tmp_path)
    try:
        with store.write("state") as tx:
            _seed_session(tx, "cc-mgr", role="manager")
            _seed_session(tx, "ses_oc_1", engine="opencode", model=None, requested_model="openai/gpt-6-sol")
            mid = _insert_msg(tx, key="k-oc", to="ses_oc_1", body="hello opencode")

        def _forbid_read_proc(*_args: Any, **_kwargs: Any) -> str:
            raise AssertionError("OpenCode claim must NEVER call I-9 read_process")

        prompts: list[tuple[str, str, str | None, str | None]] = []

        def _fake_prompt(sid: str, text: str, delivery: str | None = None, *, id: str | None = None) -> tuple[int, Any]:
            prompts.append((sid, text, delivery, id))
            return 200, {"id": id}

        res = pass_one(
            store,
            mid,
            halt_lock_path=tmp_path / "no-halt.lock",
            opencode_prompt=_fake_prompt,
            read_proc=_forbid_read_proc,
            capture_self_witness=lambda _: dict(_WITNESS),
            exts=_empty_exts(),
        )
        assert res["outcome"] == "passed"
        assert len(prompts) == 1
        assert prompts[0][0] == "ses_oc_1"
    finally:
        store.close()


def test_claim_consumes_x11_protected_predicate_admitting_allowed_opencode_and_neon_holders_and_refusing_excluded_only(
    tmp_path: Path,
) -> None:
    store = _open_store(tmp_path)
    try:
        with store.write("state") as tx:
            _seed_session(tx, "cc-mgr", role="manager")
            _seed_program(tx, "[ap:SIGSWM]", excluded_families=["chinese"])
            # Allowed OpenCode GPT holder (model=None, requested_model=openai/gpt-6-sol).
            _seed_session(
                tx,
                "ses_gpt",
                engine="opencode",
                program="[ap:SIGSWM]",
                model=None,
                requested_model="openai/gpt-6-sol",
            )
            # Allowed Neon holder (requested_model + matching setup receipt).
            _seed_session(
                tx,
                "agy_neon",
                engine="antigravity",
                program="[ap:SIGSWM]",
                model="google/gemini-4-neon",
                requested_model="google/gemini-4-neon",
            )
            # Excluded Chinese OpenCode holder.
            _seed_session(
                tx,
                "ses_ds",
                engine="opencode",
                program="[ap:SIGSWM]",
                model=None,
                requested_model="deepseek/deepseek-v4",
            )
            m_gpt = _insert_msg(tx, key="k-gpt", to="ses_gpt", body="gpt task")
            m_neon = _insert_msg(tx, key="k-neon", to="agy_neon", body="neon task")
            m_ds = _insert_msg(tx, key="k-ds", to="ses_ds", body="excluded task")

        res_gpt = pass_one(
            store,
            m_gpt,
            halt_lock_path=tmp_path / "no-halt.lock",
            opencode_prompt=lambda sid, text, delivery=None, *, id=None: (200, {"id": id}),
            capture_self_witness=lambda _: dict(_WITNESS),
            exts=_empty_exts(),
            catalog=_CATALOG,
        )
        assert res_gpt["outcome"] == "passed"

        res_neon = pass_one(
            store,
            m_neon,
            halt_lock_path=tmp_path / "no-halt.lock",
            host_send=lambda eng, p: {"status": "written"},
            read_proc=lambda *_: "alive",
            capture_self_witness=lambda _: dict(_WITNESS),
            exts=_empty_exts(),
            catalog=_CATALOG,
        )
        assert res_neon["outcome"] == "passed"

        res_ds = pass_one(
            store,
            m_ds,
            halt_lock_path=tmp_path / "no-halt.lock",
            opencode_prompt=lambda sid, text, delivery=None, *, id=None: (200, {"id": id}),
            capture_self_witness=lambda _: dict(_WITNESS),
            exts=_empty_exts(),
            catalog=_CATALOG,
        )
        assert res_ds["claimed"] is False
        assert res_ds["outcome"] == "not_admitted"
    finally:
        store.close()


def test_claim_writes_only_to_its_generation(tmp_path: Path) -> None:
    store = _open_store(tmp_path)
    try:
        with store.write("state") as tx:
            _seed_session(tx, "cc-mgr", role="manager")
            _seed_session(tx, "cc-gen", engine="claude", generation=3)
            mid = _insert_msg(tx, key="k-gen", to="cc-gen", body="for gen 3")

        captured_payloads: list[dict[str, Any]] = []
        res = pass_one(
            store,
            mid,
            halt_lock_path=tmp_path / "no-halt.lock",
            host_send=lambda eng, p: captured_payloads.append(dict(p)) or {"status": "written"},
            read_proc=lambda *_: "alive",
            capture_self_witness=lambda _: dict(_WITNESS),
            exts=_empty_exts(),
        )
        assert res["outcome"] == "passed"
        assert captured_payloads[0]["generation"] == 3
        row = store.read("SELECT generation FROM messages WHERE id = ?", (mid,))[0]
        assert row["generation"] == 3
    finally:
        store.close()


def test_handoff_m1_passed_before_any_seat_message(tmp_path: Path) -> None:
    store = _open_store(tmp_path)
    try:
        with store.write("state") as tx:
            _seed_session(tx, "cc-mgr", role="manager")
            _seed_program(tx, "[ap:PROG1]")
            _seed_session(
                tx,
                "cc-cond",
                engine="claude",
                role="conductor",
                program="[ap:PROG1]",
                seat="program:[ap:PROG1]",
                seat_number=1,
                holds_seat=1,
            )
            m_seat = _insert_msg(tx, key="k-seat", to="program:[ap:PROG1]", body="seat steer")
            m_handoff = _insert_msg(tx, key="k-m1", to="cc-cond", body="handoff M1")
            tx.execute("UPDATE sessions SET seat_input = ? WHERE id = 'cc-cond'", (m_handoff,))

        # Seat message is blocked before M1 passes.
        r_blocked = pass_one(
            store,
            m_seat,
            halt_lock_path=tmp_path / "no-halt.lock",
            host_send=lambda eng, p: {"status": "written"},
            read_proc=lambda *_: "alive",
            capture_self_witness=lambda _: dict(_WITNESS),
            exts=_empty_exts(),
        )
        assert r_blocked["claimed"] is False
        assert r_blocked["reason"] == "first_input_gate"

        # Handoff M1 passes first.
        r_m1 = pass_one(
            store,
            m_handoff,
            halt_lock_path=tmp_path / "no-halt.lock",
            host_send=lambda eng, p: {"status": "written"},
            read_proc=lambda *_: "alive",
            capture_self_witness=lambda _: dict(_WITNESS),
            exts=_empty_exts(),
        )
        assert r_m1["outcome"] == "passed"

        # Now seat message passes.
        r_seat = pass_one(
            store,
            m_seat,
            halt_lock_path=tmp_path / "no-halt.lock",
            host_send=lambda eng, p: {"status": "written"},
            read_proc=lambda *_: "alive",
            capture_self_witness=lambda _: dict(_WITNESS),
            exts=_empty_exts(),
        )
        assert r_seat["outcome"] == "passed"
    finally:
        store.close()


def test_first_input_gate_on_seat_input(tmp_path: Path) -> None:
    store = _open_store(tmp_path)
    try:
        with store.write("state") as tx:
            _seed_session(tx, "cc-mgr", role="manager")
            _seed_session(
                tx,
                "cc-inbox",
                engine="claude",
                role="standing",
                seat="role:inbox",
                seat_number=1,
                holds_seat=1,
            )
            m_other = _insert_msg(tx, key="k-other", to="cc-inbox", body="direct before M1")
            m_first = _insert_msg(tx, key="k-first", to="cc-inbox", body="first seat input")
            tx.execute("UPDATE sessions SET seat_input = ? WHERE id = 'cc-inbox'", (m_first,))

        r1 = pass_one(
            store,
            m_other,
            halt_lock_path=tmp_path / "no-halt.lock",
            host_send=lambda eng, p: {"status": "written"},
            read_proc=lambda *_: "alive",
            capture_self_witness=lambda _: dict(_WITNESS),
            exts=_empty_exts(),
        )
        assert r1["claimed"] is False
        assert r1["reason"] == "first_input_gate"

        r2 = pass_one(
            store,
            m_first,
            halt_lock_path=tmp_path / "no-halt.lock",
            host_send=lambda eng, p: {"status": "written"},
            read_proc=lambda *_: "alive",
            capture_self_witness=lambda _: dict(_WITNESS),
            exts=_empty_exts(),
        )
        assert r2["outcome"] == "passed"
    finally:
        store.close()


def test_nothing_claimed_while_seat_input_null(tmp_path: Path) -> None:
    store = _open_store(tmp_path)
    try:
        with store.write("state") as tx:
            _seed_session(tx, "cc-mgr", role="manager")
            _seed_session(
                tx,
                "cc-desk",
                engine="claude",
                role="standing",
                seat="role:desk",
                seat_number=1,
                holds_seat=1,
                seat_input=None,
            )
            m_seat = _insert_msg(tx, key="k-desk", to="role:desk", body="waiting item")

        res = pass_one(
            store,
            m_seat,
            halt_lock_path=tmp_path / "no-halt.lock",
            host_send=lambda eng, p: {"status": "written"},
            read_proc=lambda *_: "alive",
            capture_self_witness=lambda _: dict(_WITNESS),
            exts=_empty_exts(),
        )
        assert res["claimed"] is False
        assert res["reason"] == "nothing_claimed_while_seat_input_null"
    finally:
        store.close()


def test_mark_before_write(tmp_path: Path) -> None:
    store = _open_store(tmp_path)
    try:
        with store.write("state") as tx:
            _seed_session(tx, "cc-mgr", role="manager")
            _seed_session(tx, "cc-mark", engine="claude")
            mid = _insert_msg(tx, key="k-mark", to="cc-mark", body="verify mark")

        observed_at_write: list[dict[str, Any]] = []

        def _inspect_and_write(eng: str, payload: dict[str, Any]) -> dict[str, Any]:
            row = store.read("SELECT state, marked_at, claim_pid, native_id FROM messages WHERE id = ?", (mid,))[0]
            observed_at_write.append(dict(row))
            return {"status": "written"}

        res = pass_one(
            store,
            mid,
            halt_lock_path=tmp_path / "no-halt.lock",
            host_send=_inspect_and_write,
            read_proc=lambda *_: "alive",
            capture_self_witness=lambda _: dict(_WITNESS),
            exts=_empty_exts(),
        )
        assert res["outcome"] == "passed"
        assert len(observed_at_write) == 1
        assert observed_at_write[0]["state"] == "passing"
        assert observed_at_write[0]["marked_at"] is not None
        assert observed_at_write[0]["claim_pid"] == _WITNESS["pid"]
    finally:
        store.close()


def test_passed_records_seq_and_carry_when_holder_changed(tmp_path: Path) -> None:
    store = _open_store(tmp_path)
    try:
        with store.write("state") as tx:
            _seed_session(tx, "cc-mgr", role="manager")
            _seed_program(tx, "[ap:PROG2]")
            _seed_session(
                tx,
                "cc-h1",
                engine="claude",
                role="conductor",
                program="[ap:PROG2]",
                seat="program:[ap:PROG2]",
                seat_number=1,
                holds_seat=1,
            )
            m1 = _insert_msg(tx, key="k-h1-m1", to="cc-h1", body="M1")
            tx.execute("UPDATE messages SET state = 'passed', passed_to = 'cc-h1', passed_at = 1000.0, passed_seq = 1 WHERE id = ?", (m1,))
            tx.execute("UPDATE sessions SET seat_input = ? WHERE id = 'cc-h1'", (m1,))
            _seed_session(
                tx,
                "cc-h2",
                engine="claude",
                role="conductor",
                program="[ap:PROG2]",
                seat="program:[ap:PROG2]",
                seat_number=2,
                holds_seat=0,
            )
            m_seat = _insert_msg(tx, key="k-seat-carry", to="program:[ap:PROG2]", body="important steer")

        def _swap_holder_during_write(eng: str, payload: dict[str, Any]) -> dict[str, Any]:
            with store.write("state") as tx:
                tx.execute("UPDATE sessions SET holds_seat = 0 WHERE id = 'cc-h1'")
                tx.execute("UPDATE sessions SET holds_seat = 1 WHERE id = 'cc-h2'")
            return {"status": "written"}

        res = pass_one(
            store,
            m_seat,
            halt_lock_path=tmp_path / "no-halt.lock",
            host_send=_swap_holder_during_write,
            read_proc=lambda *_: "alive",
            capture_self_witness=lambda _: dict(_WITNESS),
            exts=_empty_exts(),
        )
        assert res["outcome"] == "passed"
        assert res["passed_seq"] == 2
        assert res["carry_id"] is not None

        carry_row = store.read("SELECT * FROM messages WHERE id = ?", (res["carry_id"],))[0]
        assert carry_row["kind"] == "carry"
        assert carry_row["carry_of"] == m_seat
        assert carry_row["to"] == "program:[ap:PROG2]"
        assert carry_row["state"] == "waiting"
    finally:
        store.close()


def test_refusal_returns_waiting_with_reason(tmp_path: Path) -> None:
    store = _open_store(tmp_path)
    try:
        with store.write("state") as tx:
            _seed_session(tx, "cc-mgr", role="manager")
            _seed_session(tx, "cc-ref", engine="claude")
            mid = _insert_msg(tx, key="k-ref", to="cc-ref", body="try me")

        res = pass_one(
            store,
            mid,
            halt_lock_path=tmp_path / "no-halt.lock",
            host_send=lambda eng, p: {"status": "refused", "code": "native_not_ready", "detail": "booting"},
            read_proc=lambda *_: "alive",
            capture_self_witness=lambda _: dict(_WITNESS),
            exts=_empty_exts(),
        )
        assert res["outcome"] == "refused"
        row = store.read("SELECT * FROM messages WHERE id = ?", (mid,))[0]
        assert row["state"] == "waiting"
        assert row["claims"] == 1
        assert row["refused_at"] is not None
        assert "native_not_ready" in (row["refused_why"] or "")
        assert row["claim_pid"] is None
        assert row["marked_at"] is None
    finally:
        store.close()


def test_opencode_pass_forwards_delivery_queue_field(tmp_path: Path) -> None:
    store = _open_store(tmp_path)
    try:
        with store.write("state") as tx:
            _seed_session(tx, "cc-mgr", role="manager")
            _seed_session(tx, "ses_q", engine="opencode", model=None, requested_model="openai/gpt-6-sol")
            mid = _insert_msg(tx, key="k-oc-q", to="ses_q", body="queued question", kind="ask", delivery="queue")

        seen: list[dict[str, Any]] = []

        def _oc_prompt(sid: str, text: str, delivery: str | None = None, *, id: str | None = None) -> tuple[int, Any]:
            seen.append({"sid": sid, "text": text, "delivery": delivery, "id": id})
            return 200, {"id": id}

        res = pass_one(
            store,
            mid,
            halt_lock_path=tmp_path / "no-halt.lock",
            opencode_prompt=_oc_prompt,
            capture_self_witness=lambda _: dict(_WITNESS),
            exts=_empty_exts(),
        )
        assert res["outcome"] == "passed"
        assert seen[0]["delivery"] == "queue"
        assert seen[0]["id"] == res["native_id"]
    finally:
        store.close()


def test_claude_host_i12_write_forwards_delivery_queue_and_steer(tmp_path: Path) -> None:
    store = _open_store(tmp_path)
    try:
        with store.write("state") as tx:
            _seed_session(tx, "cc-mgr", role="manager")
            _seed_session(tx, "cc-deliv", engine="claude")
            m_q = _insert_msg(tx, key="k-cc-q", to="cc-deliv", body="queued", kind="ask", delivery="queue")
            m_s = _insert_msg(tx, key="k-cc-s", to="cc-deliv", body="steered", kind="steer", delivery="steer")

        payloads: list[dict[str, Any]] = []
        r1 = pass_one(
            store,
            m_q,
            halt_lock_path=tmp_path / "no-halt.lock",
            host_send=lambda eng, p: payloads.append({"eng": eng, **p}) or {"status": "written"},
            read_proc=lambda *_: "alive",
            capture_self_witness=lambda _: dict(_WITNESS),
            exts=_empty_exts(),
        )
        r2 = pass_one(
            store,
            m_s,
            halt_lock_path=tmp_path / "no-halt.lock",
            host_send=lambda eng, p: payloads.append({"eng": eng, **p}) or {"status": "written"},
            read_proc=lambda *_: "alive",
            capture_self_witness=lambda _: dict(_WITNESS),
            exts=_empty_exts(),
        )
        assert r1["outcome"] == "passed"
        assert r2["outcome"] == "passed"
        assert payloads[0]["eng"] == "claude"
        assert payloads[0]["delivery"] == "queue"
        assert payloads[1]["eng"] == "claude"
        assert payloads[1]["delivery"] == "steer"
    finally:
        store.close()


def test_neon_steer_bypasses_waiting_queue_without_releasing_it_on_an_older_reply(tmp_path: Path) -> None:
    store = _open_store(tmp_path)
    try:
        with store.write("state") as tx:
            _seed_session(tx, "cc-mgr", role="manager")
            _seed_session(tx, "agy-steered", engine="antigravity", model="google/gemini-4-neon")
            first = _insert_msg(tx, key="native-first", to="agy-steered")
            queued = _insert_msg(tx, key="native-queue", to="agy-steered", delivery="queue")
            question = _insert_msg(tx, key="native-question", to="agy-steered", kind="ask", delivery="steer")
        sent = []

        def deliver(mid):
            return pass_one(
                store, mid, halt_lock_path=tmp_path / "no-halt.lock",
                host_send=lambda engine, payload: sent.append(dict(payload)) or {"status": "written"},
                read_proc=lambda *_: "alive", capture_self_witness=lambda _: dict(_WITNESS),
                exts=_empty_exts(),
            )

        assert deliver(first)["outcome"] == "passed"
        assert deliver(queued)["reason"] == "neon_prompt_open"
        assert deliver(question)["outcome"] == "passed"
        assert sent[-1]["delivery"] == "steer"
        assert f"M-{question}" in sent[-1]["text"] and "room answer" in sent[-1]["text"]
        with store.write("state") as tx:
            tx.execute("UPDATE messages SET replied_at = 1010.0 WHERE id = ?", (first,))
        assert deliver(queued)["reason"] == "neon_prompt_open"
        with store.write("state") as tx:
            tx.execute("UPDATE messages SET replied_at = 1020.0 WHERE id = ?", (question,))
        assert deliver(queued)["outcome"] == "passed"
        assert sent[-1]["delivery"] == "queue"
    finally:
        store.close()


def test_neon_queue_accepted_and_held_until_recorded_reply(tmp_path: Path) -> None:
    store = _open_store(tmp_path)
    try:
        with store.write("state") as tx:
            _seed_session(tx, "cc-mgr", role="manager")
            _seed_session(
                tx,
                "agy-one",
                engine="antigravity",
                model="google/gemini-4-neon",
                requested_model="google/gemini-4-neon",
            )
            m1 = _insert_msg(tx, key="k-n1", to="agy-one", body="first", delivery="queue")
            m2 = _insert_msg(tx, key="k-n2", to="agy-one", body="second", delivery="queue")

        sent: list[dict[str, Any]] = []
        r1 = pass_one(
            store,
            m1,
            halt_lock_path=tmp_path / "no-halt.lock",
            host_send=lambda eng, p: sent.append(dict(p)) or {"status": "written"},
            read_proc=lambda *_: "alive",
            capture_self_witness=lambda _: dict(_WITNESS),
            exts=_empty_exts(),
        )
        assert r1["outcome"] == "passed"
        assert sent[0]["delivery"] == "queue"

        # Second prompt held while first passed prompt has replied_at IS NULL.
        r2_held = pass_one(
            store,
            m2,
            halt_lock_path=tmp_path / "no-halt.lock",
            host_send=lambda eng, p: sent.append(dict(p)) or {"status": "written"},
            read_proc=lambda *_: "alive",
            capture_self_witness=lambda _: dict(_WITNESS),
            exts=_empty_exts(),
        )
        assert r2_held["claimed"] is False
        assert r2_held["reason"] == "neon_prompt_open"
        assert len(sent) == 1

        # Once host records replied_at on m1, m2 passes cleanly.
        with store.write("state") as tx:
            tx.execute("UPDATE messages SET replied_at = 1050.0 WHERE id = ?", (m1,))

        r2_ok = pass_one(
            store,
            m2,
            halt_lock_path=tmp_path / "no-halt.lock",
            host_send=lambda eng, p: sent.append(dict(p)) or {"status": "written"},
            read_proc=lambda *_: "alive",
            capture_self_witness=lambda _: dict(_WITNESS),
            exts=_empty_exts(),
        )
        assert r2_ok["outcome"] == "passed"
        assert len(sent) == 2
    finally:
        store.close()


def test_delivered_ask_and_carried_ask_include_exact_room_answer_command(tmp_path: Path) -> None:
    store = _open_store(tmp_path)
    try:
        with store.write("state") as tx:
            _seed_session(tx, "cc-mgr", role="manager")
            _seed_session(tx, "cc-asker", engine="claude")
            m_ask = _insert_msg(
                tx,
                key="k-ask",
                to="cc-asker",
                body="What is the verdict?",
                kind="ask",
                delivery="queue",
            )

        texts: list[str] = []
        r1 = pass_one(
            store,
            m_ask,
            halt_lock_path=tmp_path / "no-halt.lock",
            host_send=lambda eng, p: texts.append(p["text"]) or {"status": "written"},
            read_proc=lambda *_: "alive",
            capture_self_witness=lambda _: dict(_WITNESS),
            exts=_empty_exts(),
        )
        assert r1["outcome"] == "passed"
        expected_cmd = f"Answer this ask by running: {ROOM_ANSWER_CMD} M-{m_ask} --file <path>"
        assert texts[0].startswith(f"[M-{m_ask}]\n\n")
        assert expected_cmd in texts[0]

        # Carry of that ask must also carry the exact root ask answer command.
        with store.write("state") as tx:
            carried, _ = state_messages.carry(tx, m_ask, now=1100.0)
            assert carried is not None
            carry_id = int(carried["id"])

        r2 = pass_one(
            store,
            carry_id,
            halt_lock_path=tmp_path / "no-halt.lock",
            host_send=lambda eng, p: texts.append(p["text"]) or {"status": "written"},
            read_proc=lambda *_: "alive",
            capture_self_witness=lambda _: dict(_WITNESS),
            exts=_empty_exts(),
        )
        assert r2["outcome"] == "passed"
        assert texts[1].startswith(f"[M-{carry_id}]\n\n")
        assert expected_cmd in texts[1]
    finally:
        store.close()


def test_claim_invokes_x3_hooks_in_claim_tx_and_rolls_back_on_refusal(tmp_path: Path) -> None:
    store = _open_store(tmp_path)
    try:
        with store.write("state") as tx:
            _seed_session(tx, "cc-mgr", role="manager")
            _seed_session(tx, "cc-x3", engine="claude")
            mid = _insert_msg(tx, key="k-x3", to="cc-x3", body="explain input")

        seen_x3: list[int] = []

        def _x3_refuse(tx: Any, *, message: dict[str, Any], **_kw: Any) -> None:
            seen_x3.append(int(message["id"]))
            raise StateRefused("generation_held_to_subscription_room", "one input per generation")

        exts_refuse = CoreExtensions(hooks={"X3": [("F1", _x3_refuse)]}, store_modules={}, contexts={}, pieces=("F1",))
        writes: list[Any] = []
        res = pass_one(
            store,
            mid,
            halt_lock_path=tmp_path / "no-halt.lock",
            host_send=lambda eng, p: writes.append(p) or {"status": "written"},
            read_proc=lambda *_: "alive",
            capture_self_witness=lambda _: dict(_WITNESS),
            exts=exts_refuse,
        )
        assert res["claimed"] is False
        assert res["outcome"] == "refused_by_gate"
        assert res["reason"] == "generation_held_to_subscription_room"
        assert seen_x3 == [mid]
        assert writes == []
        row = store.read("SELECT state, claims, marked_at FROM messages WHERE id = ?", (mid,))[0]
        assert row["state"] == "waiting"
        assert row["claims"] == 0
        assert row["marked_at"] is None
    finally:
        store.close()


def test_default_pass_one_loads_declared_catalog_and_fails_loud_on_corrupt(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """WO 2 (F5): default pass_one(store, mid) loads allocator-providers.json without catalog=."""
    import allocator_providers

    store = _open_store(tmp_path)
    try:
        with store.write("state") as tx:
            _seed_session(tx, "cc-mgr", role="manager")
            _seed_program(tx, "[ap:SIGSW3]", excluded_families=["rule:no_chinese"])
            _seed_session(
                tx,
                "cc-ok",
                engine="claude",
                program="[ap:SIGSW3]",
                model="anthropic/claude-opus-5-5",
                requested_model="anthropic/claude-opus-5-5",
            )
            _seed_session(
                tx,
                "ses-ok",
                engine="opencode",
                program="[ap:SIGSW3]",
                model=None,
                requested_model="openai/gpt-6.1-sol",
            )
            _seed_session(
                tx,
                "agy-ok",
                engine="antigravity",
                program="[ap:SIGSW3]",
                model="antigravity/gemini-4-neon",
                requested_model="antigravity/gemini-4-neon",
            )
            _seed_session(
                tx,
                "ses-bad",
                engine="opencode",
                program="[ap:SIGSW3]",
                model=None,
                requested_model="ollama-cloud/deepseek-v4.1-flash",
            )
            m_cl = _insert_msg(tx, key="wo2p-cl", to="cc-ok", body="claude work")
            m_oc = _insert_msg(tx, key="wo2p-oc", to="ses-ok", body="opencode work")
            m_ag = _insert_msg(tx, key="wo2p-ag", to="agy-ok", body="neon work")
            m_ex = _insert_msg(tx, key="wo2p-ex", to="ses-bad", body="excluded work")

        # No catalog= kwarg passed: all 3 allowed engines pass through both claim and mark-tx X11 checks.
        res_cl = pass_one(
            store,
            m_cl,
            halt_lock_path=tmp_path / "no-halt.lock",
            host_send=lambda _eng, _p: {"status": "written"},
            read_proc=lambda *_: "alive",
            capture_self_witness=lambda _: dict(_WITNESS),
            exts=_empty_exts(),
        )
        assert res_cl["outcome"] == "passed"

        res_oc = pass_one(
            store,
            m_oc,
            halt_lock_path=tmp_path / "no-halt.lock",
            opencode_prompt=lambda sid, text, delivery=None, *, id=None: (200, {"id": id}),
            capture_self_witness=lambda _: dict(_WITNESS),
            exts=_empty_exts(),
        )
        assert res_oc["outcome"] == "passed"

        res_ag = pass_one(
            store,
            m_ag,
            halt_lock_path=tmp_path / "no-halt.lock",
            host_send=lambda _eng, _p: {"status": "written"},
            read_proc=lambda *_: "alive",
            capture_self_witness=lambda _: dict(_WITNESS),
            exts=_empty_exts(),
        )
        assert res_ag["outcome"] == "passed"

        res_ex = pass_one(
            store,
            m_ex,
            halt_lock_path=tmp_path / "no-halt.lock",
            opencode_prompt=lambda sid, text, delivery=None, *, id=None: (200, {"id": id}),
            capture_self_witness=lambda _: dict(_WITNESS),
            exts=_empty_exts(),
        )
        assert res_ex["claimed"] is False
        assert res_ex["outcome"] == "not_admitted"

        # Corrupt / missing catalog fails loudly with ProviderDataError.
        bad_file = tmp_path / "corrupt-providers.json"
        bad_file.write_text("{corrupt", encoding="utf-8")
        monkeypatch.setattr(allocator_providers, "DATA_PATH", bad_file)
        allocator_providers.load_provider_data.cache_clear()
        try:
            with pytest.raises(allocator_providers.ProviderDataError):
                pass_one(
                    store,
                    m_ex,
                    halt_lock_path=tmp_path / "no-halt.lock",
                    capture_self_witness=lambda _: dict(_WITNESS),
                    exts=_empty_exts(),
                )
        finally:
            allocator_providers.load_provider_data.cache_clear()
    finally:
        store.close()


def test_compose_delivered_text_names_every_rang_on_condition_even_with_caller_body(tmp_path: Path) -> None:
    """WO 4 (F20): every rang_on condition evaluated by evaluate_wake is named in delivered ring text."""
    from engine.msg.worker import compose_delivered_text

    all_non_gone = (
        "covered:done",
        "covered:partial",
        "covered:failed",
        "covered:halted",
        "covered:waiting",
        "covered:handoff",
        "deleted",
        "returned",
        "time",
    )
    for cond in all_non_gone:
        row = {"id": 101, "kind": "ring", "body": "caller supplied note", "rang_on": cond}
        text = compose_delivered_text(row, row, rang_on=cond)
        assert "this single-shot ring is spent" not in text
        assert "[M-101]" in text
        assert "caller supplied note" in text
        assert f"(rang_on: {cond})" in text

    gone_row = {"id": 102, "kind": "ring", "body": "watch note", "rang_on": "gone"}
    t_proc = compose_delivered_text(gone_row, gone_row, rang_on="gone", gone_detail="process gone")
    assert "(rang_on: gone)" in t_proc and "(process gone)" in t_proc and "watch note" in t_proc
    t_boot = compose_delivered_text(gone_row, gone_row, rang_on="gone", gone_detail="host rebooted")
    assert "(rang_on: gone)" in t_boot and "(host rebooted)" in t_boot

    # End-to-end through pass_one for covered:partial, covered:failed, and time rings with caller bodies.
    from engine.purge import schema as purge_schema

    store = _open_store(tmp_path)
    purge_schema.ensure(store)
    try:
        with store.write("state") as tx:
            _seed_session(tx, "ses_waiter", engine="opencode", role="conductor")
            _seed_session(tx, "ses_w_part", engine="opencode", role="worker")
            tx.execute("UPDATE sessions SET covered_seq = 1, stop_kind = 'partial' WHERE id = 'ses_w_part'")
            _seed_session(tx, "ses_w_fail", engine="opencode", role="worker")
            tx.execute("UPDATE sessions SET covered_seq = 1, stop_kind = 'failed' WHERE id = 'ses_w_fail'")
            m_part = _insert_msg(tx, key="work-part", to="ses_w_part", body="task p")
            tx.execute("UPDATE messages SET state = 'passed', passed_to = 'ses_w_part', passed_seq = 1 WHERE id = ?", (m_part,))
            m_fail = _insert_msg(tx, key="work-fail", to="ses_w_fail", body="task f")
            tx.execute("UPDATE messages SET state = 'passed', passed_to = 'ses_w_fail', passed_seq = 1 WHERE id = ?", (m_fail,))
            r_part = _insert_msg(tx, key="ring-part", kind="ring", to="ses_waiter", wake=f"covered:{m_part}", body="custom partial note")
            r_fail = _insert_msg(tx, key="ring-fail", kind="ring", to="ses_waiter", wake=f"covered:{m_fail}", body="custom failed note")
            r_time = _insert_msg(tx, key="ring-time", kind="ring", to="ses_waiter", wake="at:1000.0", body="custom timer note")

        seen: list[str] = []
        for mid, expected in ((r_part, "(rang_on: covered:partial)"), (r_fail, "(rang_on: covered:failed)"), (r_time, "(rang_on: time)")):
            res = pass_one(
                store,
                mid,
                halt_lock_path=tmp_path / "no-halt.lock",
                opencode_prompt=lambda _sid, text, delivery=None, *, id=None: seen.append(text) or (200, {"id": id}),
                capture_self_witness=lambda _: dict(_WITNESS),
                exts=_empty_exts(),
                clock=lambda: 1500.0,
            )
            assert res["outcome"] == "passed"
            assert expected in seen[-1]
    finally:
        store.close()


def test_deadline_claim_composes_claim_time_uncovered_inputs_via_owes_work_index(tmp_path: Path) -> None:
    """WO 4 (F26): claiming deadline:<S>:<n> reads uncovered inputs in claim tx via idx_messages_owes_work."""
    from engine.supervision import Deadlines

    store = _open_store(tmp_path)
    try:
        with store.write(("state", "supervision")) as tx:
            _seed_session(tx, "ses_inbox", engine="opencode", role="inbox", seat="role:inbox", holds_seat=1)
            _seed_session(tx, "ses_worker", engine="opencode", role="worker")
            _seed_session(tx, "ses_clean", engine="opencode", role="worker")
            tx.execute("UPDATE sessions SET covered_seq = 1, parent = 'ses_inbox' WHERE id IN ('ses_worker', 'ses_clean')")

            # Covered input (passed_seq=1 <= covered_seq=1) -> must NOT appear.
            m_cov = _insert_msg(tx, key="dl-cov", to="ses_worker", body="already covered")
            tx.execute("UPDATE messages SET state = 'passed', passed_to = 'ses_worker', passed_seq = 1 WHERE id = ?", (m_cov,))
            # Uncovered warm prompt (sender='job:oc-base-warm', passed_seq=2) -> must NOT appear.
            m_warm = _insert_msg(tx, key="dl-warm", to="ses_worker", sender="job:oc-base-warm", body="warm ping")
            tx.execute("UPDATE messages SET state = 'passed', passed_to = 'ses_worker', passed_seq = 2 WHERE id = ?", (m_warm,))
            # Uncovered ordinary input (passed_seq=3) -> MUST appear.
            m_unc1 = _insert_msg(tx, key="dl-unc1", to="ses_worker", body="work 1")
            tx.execute("UPDATE messages SET state = 'passed', passed_to = 'ses_worker', passed_seq = 3 WHERE id = ?", (m_unc1,))
            # Uncovered NULL-sender carry (passed_seq=4) -> MUST appear (consistent with owes_work).
            m_unc2 = _insert_msg(tx, key="dl-unc2", to="ses_worker", body="carry work")
            tx.execute(
                "UPDATE messages SET state = 'passed', passed_to = 'ses_worker', passed_seq = 4, sender = NULL WHERE id = ?",
                (m_unc2,),
            )
            # Clean worker has only covered + warm -> must report explicit 'none'.
            m_c1 = _insert_msg(tx, key="dl-c1", to="ses_clean", body="done")
            tx.execute("UPDATE messages SET state = 'passed', passed_to = 'ses_clean', passed_seq = 1 WHERE id = ?", (m_c1,))
            m_cw = _insert_msg(tx, key="dl-cw", to="ses_clean", sender="job:oc-base-warm", body="warm")
            tx.execute("UPDATE messages SET state = 'passed', passed_to = 'ses_clean', passed_seq = 2 WHERE id = ?", (m_cw,))

            dl_work = Deadlines.issue(
                tx,
                "ses_worker",
                1700000100.0,
                "session start",
                sender="ses_inbox",
                env={"OPENCODE_SESSION_ID": "ses_inbox"},
                now=1700000000.0,
            )
            dl_clean = Deadlines.issue(
                tx,
                "ses_clean",
                1700000100.0,
                "session start",
                sender="ses_inbox",
                env={"OPENCODE_SESSION_ID": "ses_inbox"},
                now=1700000001.0,
            )
            # Give inbox holder a passed seat_input so first-input gate admits the rings.
            m_boot = _insert_msg(tx, key="dl-inbox-boot", to="ses_inbox", body="boot")
            tx.execute("UPDATE messages SET state = 'passed', passed_to = 'ses_inbox', passed_seq = 1 WHERE id = ?", (m_boot,))
            tx.execute("UPDATE sessions SET seat_input = ? WHERE id = 'ses_inbox'", (m_boot,))

        # Verify query plan for uncovered passed inputs strictly uses idx_messages_owes_work.
        plan = " ".join(
            r[3]
            for r in store.read(
                "EXPLAIN QUERY PLAN SELECT id FROM messages "
                "WHERE passed_to = ? AND state = 'passed' "
                "AND (sender IS NULL OR sender != 'job:oc-base-warm') AND passed_seq > ? ORDER BY passed_seq ASC",
                ("ses_worker", 1),
            )
        )
        assert "idx_messages_owes_work" in plan and "SCAN messages" not in plan

        # Claim deadline ring for ses_worker at 1700000200.0; cover m_unc1 during adapter write to prove claim-time snapshot!
        delivered_work: list[str] = []

        def _oc_capture_and_cover(_sid: str, text: str, delivery: Any = None, *, id: Any = None) -> tuple[int, dict[str, Any]]:
            delivered_work.append(text)
            with store.write("state") as tx2:
                tx2.execute("UPDATE sessions SET covered_seq = 4 WHERE id = 'ses_worker'")
            return 200, {"id": id}

        res1 = pass_one(
            store,
            dl_work["deadline_id"],
            halt_lock_path=tmp_path / "no-halt.lock",
            opencode_prompt=_oc_capture_and_cover,
            capture_self_witness=lambda _: dict(_WITNESS),
            exts=_empty_exts(),
            clock=lambda: 1700000200.0,
        )
        assert res1["outcome"] == "passed"
        text1 = delivered_work[0]
        assert "ses_worker's recorded deadline 2023-11-14T22:15:00Z" in text1
        assert "passed without a later recorded renewal; as of this claim (2023-11-14T22:16:40Z), uncovered inputs:" in text1
        assert f"M-{m_unc1}, M-{m_unc2}" in text1
        assert f"M-{m_cov}" not in text1
        assert f"M-{m_warm}" not in text1
        assert "(rang_on: time)" in text1
        assert "inspect Room for uncovered inputs as of this claim" not in text1
        for banned in ("stuck", "idle", "hung", "answered"):
            assert banned not in text1.lower()

        # Claim deadline ring for ses_clean -> explicit 'uncovered inputs: none'.
        delivered_clean: list[str] = []
        res2 = pass_one(
            store,
            dl_clean["deadline_id"],
            halt_lock_path=tmp_path / "no-halt.lock",
            opencode_prompt=lambda _sid, text, delivery=None, *, id=None: delivered_clean.append(text) or (200, {"id": id}),
            capture_self_witness=lambda _: dict(_WITNESS),
            exts=_empty_exts(),
            clock=lambda: 1700000205.0,
        )
        assert res2["outcome"] == "passed"
        text2 = delivered_clean[0]
        assert "ses_clean's recorded deadline 2023-11-14T22:15:00Z" in text2
        assert "as of this claim (2023-11-14T22:16:45Z), uncovered inputs: none." in text2
        assert "(rang_on: time)" in text2
        for banned in ("stuck", "idle", "hung", "answered"):
            assert banned not in text2.lower()
    finally:
        store.close()


def test_parse_wake_admits_gone_session_and_retired_shims_removed(tmp_path: Path) -> None:
    """WO 5 (F21): parse_wake accepts gone:<session>; MailNotLive and CutoverBlocked are removed."""
    import engine.msg as engine_msg
    import engine.msg.vocab as engine_vocab
    from engine.msg import InvalidEnvelope, Mail
    from engine.purge import schema as purge_schema

    assert not hasattr(engine_msg, "MailNotLive")
    assert not hasattr(engine_msg, "CutoverBlocked")
    assert not hasattr(engine_vocab, "MailNotLive")
    assert not hasattr(engine_vocab, "CutoverBlocked")

    assert engine_vocab.parse_wake("gone:cc-123") == "gone:cc-123"
    assert engine_vocab.parse_wake("gone:ses_abc") == "gone:ses_abc"
    assert engine_vocab.parse_wake("gone:agy-456") == "gone:agy-456"
    for bad in ("gone:", "gone:   ", "gone:cc 1", "gone:role:inbox"):
        with pytest.raises(InvalidEnvelope):
            engine_vocab.parse_wake(bad)

    store = _open_store(tmp_path)
    purge_schema.ensure(store)
    try:
        with store.write("state") as tx:
            _seed_session(tx, "ses_sender", engine="opencode", role="conductor")
            _seed_session(tx, "cc-watched", engine="claude", role="worker")
        row, created = Mail(store).send(
            kind="ring",
            body="watch base loss",
            key="wo5-gone-ring-1",
            to="role:inbox",
            wake="gone:cc-watched",
            env={"OPENCODE_SESSION_ID": "ses_sender"},
        )
        assert created is True
        assert row["wake"] == "gone:cc-watched"
    finally:
        store.close()


# ==============================================================================
# OOS-1 · Single authoritative covered:/gone: wake evaluator parity
# (worker.evaluate_wake == state_messages.evaluate_wake == _wake_is_due == Room.recovery_work)
# ==============================================================================


def _seed_private_proc(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    *,
    boot_id: str = "boot-oos1-1",
    live_pids: dict[int, int] | None = None,
) -> tuple[Path, Path]:
    from engine.state import process as state_process

    proc_root = tmp_path / "proc"
    proc_root.mkdir(exist_ok=True)
    for pid, start_ticks in (live_pids or {}).items():
        pdir = proc_root / str(pid)
        pdir.mkdir(exist_ok=True)
        # Fields after ') ': state(0) + 18 fields + starttime(19)
        fields = ["S"] + ["0"] * 18 + [str(start_ticks)]
        (pdir / "stat").write_text(f"{pid} (worker) {' '.join(fields)}\n", encoding="utf-8")
    boot_path = tmp_path / "boot_id"
    boot_path.write_text(f"{boot_id}\n", encoding="utf-8")
    monkeypatch.setattr(state_process, "PROC", proc_root)
    monkeypatch.setattr(state_process, "BOOT_ID_PATH", boot_path)
    return proc_root, boot_path


def _open_store_with_purge(tmp_path: Path) -> Store:
    from engine.purge import schema as purge_schema

    store = _open_store(tmp_path)
    purge_schema.ensure(store)
    return store


def test_single_wake_evaluator_identity_and_no_duplicate_covered_logic() -> None:
    """Negative postcondition: literally ONE wake evaluator in engine.state.messages; zero duplicate covered: logic."""
    import inspect

    from engine.msg import worker as msg_worker

    assert msg_worker.evaluate_wake is state_messages.evaluate_wake
    assert not hasattr(msg_worker, "_gone_reason")
    worker_src = inspect.getsource(msg_worker)
    assert "def evaluate_wake" not in worker_src
    # Formatting and claim-time stop-note capture read covered: metadata, but never decide its wake.
    claim_src = inspect.getsource(msg_worker.check_claim_predicates)
    assert '"covered:"' not in claim_src and "'covered:'" not in claim_src
    wake_is_due_src = inspect.getsource(state_messages._wake_is_due)
    assert '"covered:"' not in wake_is_due_src and "'covered:'" not in wake_is_due_src


@pytest.mark.parametrize("engine", ["claude", "antigravity"])
@pytest.mark.parametrize("exit_kind", ["gone", "deleted"])
def test_waiting_cover_preserves_process_and_purge_exits(tmp_path, engine, exit_kind):
    store = _open_store_with_purge(tmp_path)
    try:
        with store.write(("purge", "state")) as tx:
            _seed_session(tx, "waiting-subject", engine=engine)
            mid = _insert_msg(tx, key="waiting-exit", to="waiting-subject")
            tx.execute(
                "UPDATE messages SET state='passed', passed_to='waiting-subject', passed_seq=1 WHERE id=?",
                (mid,),
            )
            tx.execute(
                "UPDATE sessions SET covered_seq=1, stop_kind='waiting' WHERE id='waiting-subject'"
            )
            if exit_kind == "deleted":
                _seed_deleted(tx, "waiting-subject", engine)
            due, rang_on, _detail = evaluate_wake(
                tx, {"wake": f"covered:{mid}", "kind": "ring"}, now=1100.0,
                read_proc=lambda *_args, **_kwargs: "gone",
            )
            assert due and rang_on == exit_kind
    finally:
        store.close()


def test_single_wake_evaluator_parity_carry_of_chains(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """worker.evaluate_wake, messages._wake_is_due, due_waiting_messages, and Room.recovery_work agree identically across multi-hop carry_of chains."""
    from engine.room import Room, _SnapshotTx

    proc_root, boot_path = _seed_private_proc(tmp_path, monkeypatch, boot_id="boot-oos1-1", live_pids={5001: 7001})
    store = _open_store_with_purge(tmp_path)
    room = Room(store, clock=lambda: 1100.0)
    try:
        with store.write("state") as tx:
            _seed_program(tx, "[ap:OOS1C]")
            _seed_session(
                tx,
                "cc-cond",
                engine="claude",
                role="conductor",
                program="[ap:OOS1C]",
                seat="program:[ap:OOS1C]",
                seat_number=1,
                holds_seat=1,
                pid=5001,
                pid_start=7001,
                boot_id="boot-oos1-1",
            )
            _seed_session(
                tx,
                "wk-carry",
                engine="claude",
                role="worker",
                program="[ap:OOS1C]",
                generation=3,
                pid=5001,
                pid_start=7001,
                boot_id="boot-oos1-1",
            )
            m1 = _insert_msg(tx, key="oos1-m1", sender="cc-cond", to="wk-carry", body="root")
            tx.execute(
                "UPDATE messages SET state = 'passed', passed_to = 'wk-carry', generation = 1, passed_seq = 1 WHERE id = ?",
                (m1,),
            )
            c1 = int(state_messages.carry(tx, m1, now=1010.0)[0]["id"])
            c2 = int(state_messages.carry(tx, c1, now=1020.0)[0]["id"])
            tx.execute("UPDATE messages SET state = 'returned', returned_why = 'session_closed' WHERE id = ?", (c1,))
            # Worker covers an unrelated later steer (covered_seq=2 >= m1.passed_seq=1) while c2 is still waiting.
            later = _insert_msg(tx, key="oos1-later", sender="cc-cond", to="wk-carry", body="later steer")
            tx.execute(
                "UPDATE messages SET state = 'passed', passed_to = 'wk-carry', generation = 3, passed_seq = 2 WHERE id = ?",
                (later,),
            )
            tx.execute("UPDATE sessions SET covered_seq = 2 WHERE id = 'wk-carry'")

            ring_id = _insert_msg(
                tx,
                key="oos1-ring-carry",
                kind="ring",
                sender="cc-cond",
                to="cc-cond",
                wake=f"covered:{m1}",
                body="watch root",
            )

        # Verify carry_of chain lookup uses idx_messages_carry_of without table scan or temp B-tree.
        plan = " ".join(
            r[3]
            for r in store.read(
                'EXPLAIN QUERY PLAN SELECT id, "to", state, passed_to, passed_seq '
                "FROM messages WHERE carry_of = ? ORDER BY id DESC LIMIT 1",
                (m1,),
            )
        )
        assert "idx_messages_carry_of" in plan
        assert "SCAN messages" not in plan
        assert "TEMP B-TREE" not in plan

        def _assert_all(expected_due: bool, expected_rang_on: str | None, expected_detail: str | None = None) -> None:
            with store.read_snapshot() as snap:
                rtx = _SnapshotTx(snap)
                for watched in (m1, c1, c2):
                    wake_str = f"covered:{watched}"
                    assert evaluate_wake(rtx, {"wake": wake_str, "kind": "ring"}, now=1100.0) == (
                        expected_due,
                        expected_rang_on,
                        expected_detail,
                    )
                    assert state_messages._wake_is_due(rtx, wake_str, 1100.0) is expected_due
                due_rows = state_messages.due_waiting_messages(rtx, ["cc-cond"], now=1100.0, limit=1)
                due_mid = due_rows[0]["id"] if due_rows else None
                assert due_mid == (ring_id if expected_due else None)
            rec = room.recovery_work("cc-cond")
            assert rec["ok"] is True
            assert rec["data"] == {
                "session": "cc-cond",
                "status": "due" if expected_due else "none",
                "message_id": ring_id if expected_due else None,
            }

        # Still waiting on c2 -> all hold False.
        _assert_all(False, None)

        # c2 passes at passed_seq=3 while covered_seq=2 -> still holds False.
        with store.write("state") as tx:
            tx.execute(
                "UPDATE messages SET state = 'passed', passed_to = 'wk-carry', generation = 3, passed_seq = 3 WHERE id = ?",
                (c2,),
            )
        _assert_all(False, None)

        # Waiting is intermediate even after the newest carry's sequence is covered.
        with store.write("state") as tx:
            tx.execute("UPDATE sessions SET covered_seq = 3, stop_kind = 'waiting' WHERE id = 'wk-carry'")
        _assert_all(False, None)

        # c2 covered with stop_kind='done' -> all agree True / covered:done.
        with store.write("state") as tx:
            tx.execute("UPDATE sessions SET stop_kind = 'done' WHERE id = 'wk-carry'")
        _assert_all(True, "covered:done")

        # Revert c2 to waiting + uncovered, then kill process (same boot -> process gone, new boot -> host rebooted).
        with store.write("state") as tx:
            tx.execute(
                "UPDATE messages SET state = 'waiting', passed_to = NULL, passed_seq = NULL WHERE id = ?",
                (c2,),
            )
            tx.execute("UPDATE sessions SET covered_seq = 2, stop_kind = NULL WHERE id = 'wk-carry'")
        (proc_root / "5001" / "stat").unlink()
        _assert_all(True, "gone", "process gone")

        boot_path.write_text("boot-oos1-2\n", encoding="utf-8")
        _assert_all(True, "gone", "host rebooted")

        # A recorded stop act keeps its owed input even when the process is gone.
        with store.write("state") as tx:
            tx.execute(
                "UPDATE sessions SET live_state = 'stopped', stop_act_generation = generation WHERE id = 'wk-carry'"
            )
        _assert_all(False, None)

        # Returned newest carry takes precedence over session state.
        with store.write("state") as tx:
            tx.execute("UPDATE sessions SET live_state = 'running', stop_act_generation = NULL WHERE id = 'wk-carry'")
            tx.execute("UPDATE messages SET state = 'returned', returned_why = 'dropped' WHERE id = ?", (c2,))
        _assert_all(True, "returned")
    finally:
        store.close()


@pytest.mark.parametrize("engine", ["claude", "antigravity", "opencode"])
@pytest.mark.parametrize("via_seat", [False, True])
def test_single_wake_evaluator_parity_pre_pass_deletion(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    engine: str,
    via_seat: bool,
) -> None:
    """Purged deletion makes covered:M due through the same three production readers."""
    from engine.room import Room, _SnapshotTx

    _seed_private_proc(tmp_path, monkeypatch, boot_id="boot-oos1-close", live_pids={5001: 7001})
    store = _open_store_with_purge(tmp_path)
    room = Room(store, clock=lambda: 1100.0)
    try:
        with store.write("state") as tx:
            _seed_program(tx, "[ap:OOS1CL]")
            _seed_session(
                tx,
                "cc-cond",
                engine="claude",
                role="conductor",
                program="[ap:OOS1CL]",
                seat="program:[ap:OOS1CL]",
                seat_number=1,
                holds_seat=1,
                pid=5001,
                pid_start=7001,
                boot_id="boot-oos1-close",
            )
            _seed_session(
                tx,
                "wk-closed",
                engine=engine,
                role="worker",
                program="[ap:OOS1CL]",
                seat="role:desk" if via_seat else None,
                seat_number=1 if via_seat else None,
                holds_seat=1 if via_seat else 0,
                pid=5001,
                pid_start=7001,
                boot_id="boot-oos1-close",
                stopped=True,
            )
            # M1 stays state='waiting' (never passed; passed_to IS NULL).
            m1 = _insert_msg(
                tx,
                key="oos1-prepass-m1",
                sender="cc-cond",
                to="role:desk" if via_seat else "wk-closed",
                body="work",
            )
            if via_seat:
                ring_id = int(
                    tx.execute(
                        """INSERT INTO messages (key, kind, sender, "to", body, wake, delivery, state, claims, created_at)
                           VALUES (?, 'ring', 'cc-cond', 'cc-cond', 'watch', ?, 'steer', 'waiting', 0, 1050.0)""",
                        ("oos1-prepass-ring", f"covered:{m1}"),
                    ).lastrowid
                )
            else:
                ring_id = _insert_msg(
                    tx,
                    key="oos1-prepass-ring",
                    kind="ring",
                    sender="cc-cond",
                    to="cc-cond",
                    wake=f"covered:{m1}",
                    body="watch",
                )

        with store.write("purge") as tx:
            _seed_deleted(tx, "wk-closed", engine)

        def _forbid_proc(*_args: Any, **_kwargs: Any) -> str:
            raise AssertionError("Purged deletion releases the wake without an OS process read.")

        with store.read_snapshot() as snap:
            rtx = _SnapshotTx(snap)
            wake_str = f"covered:{m1}"
            assert evaluate_wake(rtx, {"wake": wake_str, "kind": "ring"}, now=1100.0, read_proc=_forbid_proc) == (
                True,
                "deleted",
                None,
            )
            assert state_messages._wake_is_due(rtx, wake_str, 1100.0, read_proc=_forbid_proc) is True
            assert [
                row["id"]
                for row in state_messages.due_waiting_messages(
                    rtx, ["cc-cond"], now=1100.0, limit=1, read_proc=_forbid_proc
                )
            ] == [ring_id]

        rec = room.recovery_work("cc-cond")
        assert rec["ok"] is True
        assert rec["data"] == {"session": "cc-cond", "status": "due", "message_id": ring_id}
    finally:
        store.close()


@pytest.mark.parametrize(
    ("stop_kind", "expected_rang_on"),
    [
        ("waiting", None),
        ("done", "covered:done"),
        ("partial", "covered:partial"),
        ("failed", "covered:failed"),
        ("halted", "covered:halted"),
        ("handoff", "covered:handoff"),
        (None, "covered:done"),
    ],
)
def test_single_wake_evaluator_parity_covered_waiting_and_done(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    stop_kind: str | None,
    expected_rang_on: str | None,
) -> None:
    """Waiting holds; every actual outcome and the unchanged NULL fallback share one evaluator."""
    from engine.room import Room, _SnapshotTx

    _seed_private_proc(tmp_path, monkeypatch, boot_id="boot-oos1-cov", live_pids={5001: 7001})
    store = _open_store_with_purge(tmp_path)
    room = Room(store, clock=lambda: 1100.0)
    try:
        with store.write("state") as tx:
            _seed_program(tx, "[ap:OOS1CV]")
            _seed_session(
                tx,
                "cc-cond",
                engine="claude",
                role="conductor",
                program="[ap:OOS1CV]",
                seat="program:[ap:OOS1CV]",
                seat_number=1,
                holds_seat=1,
                pid=5001,
                pid_start=7001,
                boot_id="boot-oos1-cov",
            )
            _seed_session(
                tx,
                "wk-cov",
                engine="claude",
                role="worker",
                program="[ap:OOS1CV]",
                pid=5001,
                pid_start=7001,
                boot_id="boot-oos1-cov",
            )
            m1 = _insert_msg(tx, key="oos1-cov-m1", sender="cc-cond", to="wk-cov", body="task")
            tx.execute(
                "UPDATE messages SET state = 'passed', passed_to = 'wk-cov', generation = 1, passed_seq = 1 WHERE id = ?",
                (m1,),
            )
            ring_id = _insert_msg(
                tx,
                key="oos1-cov-ring",
                kind="ring",
                sender="cc-cond",
                to="cc-cond",
                wake=f"covered:{m1}",
                body="watch cover",
            )

        wake_str = f"covered:{m1}"
        # Before cover (covered_seq=0 < passed_seq=1): all hold False.
        with store.read_snapshot() as snap:
            rtx = _SnapshotTx(snap)
            assert evaluate_wake(rtx, {"wake": wake_str, "kind": "ring"}, now=1100.0) == (False, None, None)
            assert state_messages._wake_is_due(rtx, wake_str, 1100.0) is False
            assert state_messages.due_waiting_messages(rtx, ["cc-cond"], now=1100.0, limit=1) == []
        assert room.recovery_work("cc-cond")["data"] == {"session": "cc-cond", "status": "none", "message_id": None}

        # Coverage alone does not release an intermediate waiting stop.
        with store.write("state") as tx:
            tx.execute("UPDATE sessions SET covered_seq = 1, stop_kind = ? WHERE id = 'wk-cov'", (stop_kind,))
        with store.read_snapshot() as snap:
            rtx = _SnapshotTx(snap)
            assert evaluate_wake(rtx, {"wake": wake_str, "kind": "ring"}, now=1100.0) == (
                expected_rang_on is not None,
                expected_rang_on,
                None,
            )
            assert state_messages._wake_is_due(rtx, wake_str, 1100.0) is (expected_rang_on is not None)
            assert [row["id"] for row in state_messages.due_waiting_messages(rtx, ["cc-cond"], now=1100.0, limit=1)] == (
                [ring_id] if expected_rang_on is not None else []
            )
        assert room.recovery_work("cc-cond")["data"] == {
            "session": "cc-cond", "status": "due" if expected_rang_on is not None else "none",
            "message_id": ring_id if expected_rang_on is not None else None,
        }
    finally:
        store.close()


@pytest.mark.parametrize("engine", ["claude", "antigravity"])
@pytest.mark.parametrize("m1_state", ["waiting", "passed"])
def test_single_wake_evaluator_parity_process_gone_and_not_known(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    engine: str,
    m1_state: str,
) -> None:
    """I-9 alive, not known, process gone, and host rebooted agree identically across worker.evaluate_wake, _wake_is_due, due_waiting_messages, and Room.recovery_work."""
    from engine.room import Room, _SnapshotTx

    proc_root, boot_path = _seed_private_proc(tmp_path, monkeypatch, boot_id="boot-oos1-pg1", live_pids={5001: 7001})
    store = _open_store_with_purge(tmp_path)
    room = Room(store, clock=lambda: 1100.0)
    try:
        with store.write("state") as tx:
            _seed_program(tx, "[ap:OOS1PG]")
            _seed_session(
                tx,
                "cc-cond",
                engine="claude",
                role="conductor",
                program="[ap:OOS1PG]",
                seat="program:[ap:OOS1PG]",
                seat_number=1,
                holds_seat=1,
                pid=5001,
                pid_start=7001,
                boot_id="boot-oos1-pg1",
            )
            _seed_session(
                tx,
                "wk-pg",
                engine=engine,
                role="worker",
                program="[ap:OOS1PG]",
                pid=5001,
                pid_start=7001,
                boot_id="boot-oos1-pg1",
            )
            m1 = _insert_msg(tx, key="oos1-pg-m1", sender="cc-cond", to="wk-pg", body="work")
            if m1_state == "passed":
                tx.execute(
                    "UPDATE messages SET state = 'passed', passed_to = 'wk-pg', generation = 1, passed_seq = 1 WHERE id = ?",
                    (m1,),
                )
            ring_id = _insert_msg(
                tx,
                key="oos1-pg-ring",
                kind="ring",
                sender="cc-cond",
                to="cc-cond",
                wake=f"covered:{m1}",
                body="watch liveness",
            )

        wake_str = f"covered:{m1}"
        gone_wake = "gone:wk-pg"

        def _assert_all(expected_due: bool, expected_detail: str | None = None) -> None:
            expected_rang = "gone" if expected_due else None
            with store.read_snapshot() as snap:
                rtx = _SnapshotTx(snap)
                assert evaluate_wake(rtx, {"wake": wake_str, "kind": "ring"}, now=1100.0) == (
                    expected_due,
                    expected_rang,
                    expected_detail,
                )
                assert evaluate_wake(rtx, {"wake": gone_wake, "kind": "ring"}, now=1100.0) == (
                    expected_due,
                    expected_rang,
                    expected_detail,
                )
                assert state_messages._wake_is_due(rtx, wake_str, 1100.0) is expected_due
                assert state_messages._wake_is_due(rtx, gone_wake, 1100.0) is expected_due
                due_rows = state_messages.due_waiting_messages(rtx, ["cc-cond"], now=1100.0, limit=1)
                assert (due_rows[0]["id"] if due_rows else None) == (
                    ring_id if expected_due else None
                )
            rec = room.recovery_work("cc-cond")
            assert rec["ok"] is True
            assert rec["data"] == {
                "session": "cc-cond",
                "status": "due" if expected_due else "none",
                "message_id": ring_id if expected_due else None,
            }

        # 1. Alive -> hold False.
        _assert_all(False)

        # 2. Unreadable boot_id -> I-9 'not known' -> hold False (never collapses to gone).
        boot_path.unlink()
        _assert_all(False)

        # 3. Same boot + missing /proc/<pid>/stat -> I-9 'gone' ('process gone').
        boot_path.write_text("boot-oos1-pg1\n", encoding="utf-8")
        (proc_root / "5001" / "stat").unlink()
        _assert_all(True, "process gone")

        # 4. Different boot -> I-9 'gone' ('host rebooted').
        boot_path.write_text("boot-oos1-pg2\n", encoding="utf-8")
        _assert_all(True, "host rebooted")
    finally:
        store.close()


def test_r1_representative_pass_process_deleted_return_and_notice_delivery(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Return a deleted-target steer and deliver its real sender notice in the next pass."""
    from engine.msg.store import Mail

    _seed_private_proc(tmp_path, monkeypatch, boot_id="boot-r1-rep", live_pids={6001: 8001})
    store = _open_store_with_purge(tmp_path)
    try:
        with store.write("state") as tx:
            _seed_program(tx, "[ap:R1REP1]")
            _seed_session(
                tx,
                "cc-cond-rep",
                engine="claude",
                role="conductor",
                program="[ap:R1REP1]",
                seat="program:[ap:R1REP1]",
                seat_number=1,
                holds_seat=1,
                pid=6001,
                pid_start=8001,
                boot_id="boot-r1-rep",
            )
            _seed_session(
                tx,
                "agy-wk-rep",
                engine="antigravity",
                role="worker",
                program="[ap:R1REP1]",
                pid=6001,
                pid_start=8001,
                boot_id="boot-r1-rep",
                stopped=True,
            )
            m_first = _insert_msg(
                tx,
                key="r1-rep-first",
                kind="steer",
                sender="cc-cond-rep",
                to="cc-cond-rep",
                body="seat birth",
            )
            tx.execute(
                "UPDATE messages SET state = 'passed', passed_to = 'cc-cond-rep', generation = 1, passed_seq = 1 WHERE id = ?",
                (m_first,),
            )
            tx.execute("UPDATE sessions SET seat_input = ? WHERE id = 'cc-cond-rep'", (m_first,))
            m_lost = _insert_msg(
                tx,
                key="r1-rep-lost",
                kind="steer",
                sender="cc-cond-rep",
                to="agy-wk-rep",
                body="stage-1 veto steer",
            )

        with store.write("purge") as tx:
            _seed_deleted(tx, "agy-wk-rep", "antigravity")

        res = Mail(store, clock=lambda: 1100.0).step(
            halt_lock_path=tmp_path / "no-halt.lock",
            launch_unit=lambda _cmd: None,
            read_proc=lambda *_a, **_kw: "alive",
            exts=_empty_exts(),
            catalog=_CATALOG,
        )
        assert res["errors"] == []
        assert any(r["id"] == m_lost and r["returned_why"] == "session_deleted" for r in res["returned"])
        notice_rows = store.read(
            "SELECT id, key, sender, \"to\", kind, state, body FROM messages WHERE key = ?",
            (f"session-deleted:{m_lost}:program:[ap:R1REP1]",),
        )
        assert len(notice_rows) == 1
        nrow = notice_rows[0]
        assert nrow["sender"] == "engine"
        assert nrow["to"] == "program:[ap:R1REP1]"
        assert nrow["kind"] == "notice"
        assert "session_deleted" in nrow["body"]
        # The newly inserted notice is picked in Step 3 of the SAME pass for cc-cond-rep and delivered by pass_one!
        assert any(p["id"] == nrow["id"] and p["target_session"] == "cc-cond-rep" for p in res["picked"])

        delivered_calls: list[tuple[str, dict[str, Any]]] = []

        def _fake_host_send(eng: str, payload: dict[str, Any]) -> dict[str, Any]:
            delivered_calls.append((eng, payload))
            return {"status": "written", "native_id": "nat-r1-notice"}

        p_res = pass_one(
            store,
            nrow["id"],
            halt_lock_path=tmp_path / "no-halt.lock",
            host_send=_fake_host_send,
            read_proc=lambda *_a, **_kw: "alive",
            capture_self_witness=lambda _: dict(_WITNESS),
            exts=_empty_exts(),
            catalog=_CATALOG,
            clock=lambda: 1101.0,
        )
        assert p_res["claimed"] is True
        assert p_res["outcome"] == "passed"
        assert len(delivered_calls) == 1
        assert delivered_calls[0][0] == "claude"
        assert "session_deleted" in str(delivered_calls[0][1])
    finally:
        store.close()

