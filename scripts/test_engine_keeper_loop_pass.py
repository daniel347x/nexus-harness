"""Targeted tests for Unit 4 4c U4-P2 single-job engine loop (`Mail.step` and `Keeper`)."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
import signal
import threading
from typing import Any

import pytest

from engine import identity
from engine.keeper import Keeper
from engine.msg.store import Mail
from engine.msg.worker import compose_delivered_text
from engine.operations import ensure as operations_ensure
from engine.purge import schema as purge_schema
from engine.room import Room
from engine.state import CoreExtensions, StateRefused
from engine.state import messages as state_messages
from engine.state import schema as state_schema
from engine.state import sessions as state_sessions
from engine.store import StaleBuildError, Store
from engine.supervision import UnitNotices, schema as supervision_schema

_CATALOG: dict[str, Any] = {
    "models": {
        "anthropic/claude-opus-5-5": {"family": "anthropic", "provider": "anthropic"},
        "openai/gpt-6-sol": {"family": "openai", "provider": "openai"},
        "google/gemini-4-neon": {"family": "google", "provider": "google"},
        "deepseek/deepseek-v4": {"family": "chinese", "provider": "deepseek"},
    },
    "ladders": {
        "safe_ladder": ["openai/gpt-6-sol", "google/gemini-4-neon"],
    },
}


def _open_store(tmp_path: Path) -> Store:
    store = Store.open(tmp_path / "engine.sqlite3", create=True)
    state_schema.ensure(store)
    supervision_schema.ensure(store)
    purge_schema.ensure(store)
    operations_ensure(store)  # [ap:40QKKD] rev 5 §2.2/§5.1: inspect_recipient calls Room.stood_down -> standing_stand_downs
    return store


def _empty_exts() -> CoreExtensions:
    return CoreExtensions(hooks={}, store_modules={}, contexts={}, pieces=())


def _real_f5_exts() -> CoreExtensions:
    return identity.load_extension_fillers()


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


def _seed_purged(store: Store, sid: str, *, engine: str = "claude") -> None:
    """Record a purged session in purges for Step 2 session_deleted proofs ([ap:40QKKD] rev 5 §2.1/§5.1)."""
    with store.write("purge") as ptx:
        ptx.execute(
            "INSERT INTO purges (target, engine, state, members_json) VALUES (?, ?, 'purged', ?)",
            (sid, engine, json.dumps([sid])),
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
    holds_seat: int = 0,
    seat_input: int | None = None,
    live_state: str = "running",
    stop_act_generation: int | None = None,
    excluded_families: list[str] | None = None,
    binding: str | None = None,
) -> None:
    if engine == "opencode":
        generation = None
        pid = None
        pid_start = None
        boot_id = None
    b_sha = hashlib.sha256(binding.encode("utf-8")).hexdigest() if binding else None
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
            ?, ?, ?, ?, ?, NULL, NULL,
            ?, NULL, ?, ?,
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
            b_sha,
            seat,
            holds_seat,
            seat_input,
            live_state,
            stop_act_generation,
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


def test_loop_makes_no_engine_call(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import oc_client

    def _boom(*_a: Any, **_kw: Any) -> Any:
        raise AssertionError("loop must never call OpenCode or Claude/Neon host")

    monkeypatch.setattr(oc_client, "oc_prompt", _boom)
    monkeypatch.setattr(oc_client, "oc_inbox", _boom)
    monkeypatch.setattr(oc_client, "oc_get", _boom)

    store = _open_store(tmp_path)
    try:
        with store.write("state") as tx:
            _seed_session(tx, "cc-mgr", role="manager")
            _seed_session(tx, "cc-worker", engine="claude")
            _seed_session(tx, "ses_oc1", engine="opencode")
            mid1 = _insert_msg(tx, key="k1", to="cc-worker")
            mid2 = _insert_msg(tx, key="k2", to="ses_oc1")

        launched: list[list[str]] = []
        res = Mail(store, clock=lambda: 1010.0).step(
            halt_lock_path=tmp_path / "no-halt.lock",
            launch_unit=lambda cmd: launched.append(cmd),
            read_proc=lambda *_a, **_kw: "alive",
            exts=_empty_exts(),
            catalog=_CATALOG,
        )
        assert not res["errors"]
        assert {item["id"] for item in res["launched"]} == {mid1, mid2}
        assert len(launched) == 2
    finally:
        store.close()


def test_settle_dead_unmarked_returns_waiting(tmp_path: Path) -> None:
    store = _open_store(tmp_path)
    try:
        with store.write("state") as tx:
            _seed_session(tx, "cc-mgr", role="manager")
            _seed_session(tx, "cc-worker", engine="claude")
            mid = _insert_msg(tx, key="k-unmarked", to="cc-worker")
            tx.execute(
                """UPDATE messages
                      SET state = 'passing', claims = 1, passed_to = 'cc-worker', generation = 1,
                          native_id = 'nid-1', claim_pid = 9001, claim_start = 111, claim_boot = 'boot-1',
                          marked_at = NULL
                    WHERE id = ?""",
                (mid,),
            )

        res = Mail(store, clock=lambda: 1020.0).step(
            halt_lock_path=tmp_path / "no-halt.lock",
            launch_unit=lambda _cmd: None,
            read_proc=lambda pid, *_a, **_kw: "gone" if pid == 9001 else "alive",
            exts=_empty_exts(),
            catalog=_CATALOG,
        )
        assert not res["errors"]
        assert any(s["id"] == mid and s["outcome"] == "waiting" for s in res["settled"])
        row = store.read("SELECT state, claim_pid, passed_to, marked_at FROM messages WHERE id = ?", (mid,))[0]
        assert row["state"] == "waiting"
        assert row["claim_pid"] is None
        assert row["passed_to"] is None
        assert row["marked_at"] is None
    finally:
        store.close()


def test_not_known_witness_not_settled(tmp_path: Path) -> None:
    store = _open_store(tmp_path)
    try:
        with store.write("state") as tx:
            _seed_session(tx, "cc-mgr", role="manager")
            _seed_session(tx, "cc-worker", engine="claude")
            mid = _insert_msg(tx, key="k-unk", to="cc-worker")
            tx.execute(
                """UPDATE messages
                      SET state = 'passing', claims = 1, passed_to = 'cc-worker', generation = 1,
                          native_id = 'nid-unk', claim_pid = 9002, claim_start = 222, claim_boot = 'boot-1',
                          marked_at = 1005.0
                    WHERE id = ?""",
                (mid,),
            )

        res = Mail(store, clock=lambda: 1020.0).step(
            halt_lock_path=tmp_path / "no-halt.lock",
            launch_unit=lambda _cmd: None,
            read_proc=lambda *_a, **_kw: "not known",
            exts=_empty_exts(),
            catalog=_CATALOG,
        )
        assert not res["errors"]
        assert res["settled"] == []
        row = store.read("SELECT state FROM messages WHERE id = ?", (mid,))[0]
        assert row["state"] == "passing"
    finally:
        store.close()


def test_settle_dead_marked_claude_not_known_with_notice(tmp_path: Path) -> None:
    store = _open_store(tmp_path)
    try:
        with store.write("state") as tx:
            _seed_session(tx, "cc-mgr", role="manager")
            _seed_session(tx, "cc-worker", engine="claude")
            mid = _insert_msg(tx, key="k-claude-dead", to="cc-worker")
            tx.execute(
                """UPDATE messages
                      SET state = 'passing', claims = 2, passed_to = 'cc-worker', generation = 1,
                          native_id = 'nid-c', claim_pid = 9003, claim_start = 333, claim_boot = 'boot-1',
                          marked_at = 1005.0
                    WHERE id = ?""",
                (mid,),
            )

        res = Mail(store, clock=lambda: 1030.0).step(
            halt_lock_path=tmp_path / "no-halt.lock",
            launch_unit=lambda _cmd: None,
            read_proc=lambda pid, *_a, **_kw: "gone" if pid == 9003 else "alive",
            exts=_empty_exts(),
            catalog=_CATALOG,
        )
        assert not res["errors"]
        assert any(s["id"] == mid and s["outcome"] == "not known" for s in res["settled"])
        row = store.read("SELECT state FROM messages WHERE id = ?", (mid,))[0]
        assert row["state"] == "not known"
        notice = store.read("SELECT sender, \"to\", kind, key FROM messages WHERE key = ?", (f"not-known:{mid}:2",))
        assert len(notice) == 1
        assert notice[0]["sender"] == "engine"
        assert notice[0]["to"] == "role:primary"
        assert notice[0]["kind"] == "notice"
    finally:
        store.close()


def test_neon_reply_recorded_settles_passed(tmp_path: Path) -> None:
    store = _open_store(tmp_path)
    try:
        with store.write("state") as tx:
            _seed_session(tx, "cc-mgr", role="manager")
            _seed_session(tx, "agy-1", engine="antigravity", model="google/gemini-4-neon", requested_model="google/gemini-4-neon")
            mid = _insert_msg(tx, key="k-neon-replied", to="agy-1")
            tx.execute(
                """UPDATE messages
                      SET state = 'passing', claims = 1, passed_to = 'agy-1', generation = 1,
                          native_id = 'nid-a', claim_pid = 9004, claim_start = 444, claim_boot = 'boot-1',
                          marked_at = 1005.0, replied_at = 1015.0
                    WHERE id = ?""",
                (mid,),
            )

        res = Mail(store, clock=lambda: 1030.0).step(
            halt_lock_path=tmp_path / "no-halt.lock",
            launch_unit=lambda _cmd: None,
            read_proc=lambda pid, *_a, **_kw: "gone" if pid == 9004 else "alive",
            exts=_empty_exts(),
            catalog=_CATALOG,
        )
        assert not res["errors"]
        assert any(s["id"] == mid and s["outcome"] == "passed" for s in res["settled"])
        row = store.read("SELECT state, passed_seq, passed_at FROM messages WHERE id = ?", (mid,))[0]
        assert row["state"] == "passed"
        assert row["passed_seq"] == 1
        assert row["passed_at"] == 1030.0
    finally:
        store.close()


def test_pick_oldest_now_per_address(tmp_path: Path) -> None:
    store = _open_store(tmp_path)
    try:
        with store.write("state") as tx:
            _seed_session(tx, "cc-mgr", role="manager")
            _seed_session(tx, "cc-w1", engine="claude")
            m1 = _insert_msg(tx, key="k-a1", to="cc-w1", body="first")
            _m2 = _insert_msg(tx, key="k-a2", to="cc-w1", body="second")

        launched: list[list[str]] = []
        res = Mail(store, clock=lambda: 1010.0).step(
            halt_lock_path=tmp_path / "no-halt.lock",
            launch_unit=lambda cmd: launched.append(cmd),
            read_proc=lambda *_a, **_kw: "alive",
            exts=_empty_exts(),
            catalog=_CATALOG,
        )
        assert [p["id"] for p in res["picked"]] == [m1]
        assert len(launched) == 1
        assert f"oc-pass-{m1}-1" in launched[0]
    finally:
        store.close()


def test_one_passing_per_session(tmp_path: Path) -> None:
    store = _open_store(tmp_path)
    try:
        with store.write("state") as tx:
            _seed_session(tx, "cc-mgr", role="manager")
            _seed_session(tx, "cc-w1", engine="claude")
            m1 = _insert_msg(tx, key="k-p1", to="cc-w1")
            _m2 = _insert_msg(tx, key="k-p2", to="cc-w1")
            tx.execute(
                """UPDATE messages
                      SET state = 'passing', claims = 1, passed_to = 'cc-w1', generation = 1,
                          native_id = 'nid-live', claim_pid = 8001, claim_start = 888, claim_boot = 'boot-1'
                    WHERE id = ?""",
                (m1,),
            )

        launched: list[list[str]] = []
        res = Mail(store, clock=lambda: 1010.0).step(
            halt_lock_path=tmp_path / "no-halt.lock",
            launch_unit=lambda cmd: launched.append(cmd),
            read_proc=lambda *_a, **_kw: "alive",
            exts=_empty_exts(),
            catalog=_CATALOG,
        )
        assert res["picked"] == []
        assert launched == []
    finally:
        store.close()


def test_excluded_holder_waits(tmp_path: Path) -> None:
    store = _open_store(tmp_path)
    try:
        with store.write("state") as tx:
            _seed_session(tx, "cc-mgr", role="manager")
            _seed_program(tx, "[ap:PROT1]", lifecycle="open", excluded_families=["chinese"])
            _seed_session(
                tx,
                "ses_ds",
                engine="opencode",
                program="[ap:PROT1]",
                model="deepseek/deepseek-v4",
                requested_model="deepseek/deepseek-v4",
            )
            mid = _insert_msg(tx, key="k-excl", to="ses_ds")

        launched: list[list[str]] = []
        res = Mail(store, clock=lambda: 1010.0).step(
            halt_lock_path=tmp_path / "no-halt.lock",
            launch_unit=lambda cmd: launched.append(cmd),
            read_proc=lambda *_a, **_kw: "alive",
            exts=_empty_exts(),
            catalog=_CATALOG,
        )
        assert res["picked"] == []
        assert launched == []
        assert store.read("SELECT state FROM messages WHERE id = ?", (mid,))[0]["state"] == "waiting"
    finally:
        store.close()


def test_dead_unmarked_claim_of_sealed_program_returned(tmp_path: Path) -> None:
    store = _open_store(tmp_path)
    try:
        with store.write("state") as tx:
            _seed_session(tx, "cc-mgr", role="manager")
            _seed_program(tx, "[ap:SEAL1]", lifecycle="sealed")
            _seed_session(tx, "cc-w", engine="claude", program="[ap:SEAL1]")
            mid = _insert_msg(tx, key="k-sealed-claim", to="cc-w")
            tx.execute(
                """UPDATE messages
                      SET state = 'passing', claims = 1, passed_to = 'cc-w', generation = 1,
                          native_id = 'nid-s', claim_pid = 9010, claim_start = 101, claim_boot = 'boot-1',
                          marked_at = NULL
                    WHERE id = ?""",
                (mid,),
            )

        res = Mail(store, clock=lambda: 1020.0).step(
            halt_lock_path=tmp_path / "no-halt.lock",
            launch_unit=lambda _cmd: None,
            read_proc=lambda pid, *_a, **_kw: "gone" if pid == 9010 else "alive",
            exts=_empty_exts(),
            catalog=_CATALOG,
        )
        assert any(s["id"] == mid and s["outcome"] == "returned" and s["returned_why"] == "sealed" for s in res["settled"])
        row = store.read("SELECT state, returned_why FROM messages WHERE id = ?", (mid,))[0]
        assert row["state"] == "returned"
        assert row["returned_why"] == "sealed"
    finally:
        store.close()


def test_no_loop_sealed_return(tmp_path: Path) -> None:
    store = _open_store(tmp_path)
    try:
        with store.write("state") as tx:
            _seed_session(tx, "cc-mgr", role="manager")
            _seed_program(tx, "[ap:SEAL2]", lifecycle="open")
            _seed_session(tx, "cc-w", engine="claude", program="[ap:SEAL2]")
            mid = _insert_msg(tx, key="k-wait-sealed", to="cc-w")
            # Simulate a waiting row whose program is sealed without touching messages directly.
            tx.execute("UPDATE programs SET lifecycle = 'sealed' WHERE id = '[ap:SEAL2]'")

        res = Mail(store, clock=lambda: 1020.0).step(
            halt_lock_path=tmp_path / "no-halt.lock",
            launch_unit=lambda _cmd: None,
            read_proc=lambda *_a, **_kw: "alive",
            exts=_empty_exts(),
            catalog=_CATALOG,
        )
        # Step 2 NEVER runs a loop sealed-program return (I-5/I-11 handles sealed programs).
        assert res["returned"] == []
        assert store.read("SELECT state FROM messages WHERE id = ?", (mid,))[0]["state"] == "waiting"
    finally:
        store.close()


def test_pass_unit_carries_halt_gate(tmp_path: Path) -> None:
    store = _open_store(tmp_path)
    try:
        with store.write("state") as tx:
            _seed_session(tx, "cc-mgr", role="manager")
            _seed_session(tx, "cc-w", engine="claude")
            mid = _insert_msg(tx, key="k-gate", to="cc-w")

        launched: list[list[str]] = []
        halt_lock = tmp_path / "halt.lock"
        Mail(store, clock=lambda: 1010.0).step(
            halt_lock_path=halt_lock,
            launch_unit=lambda cmd: launched.append(cmd),
            read_proc=lambda *_a, **_kw: "alive",
            exts=_empty_exts(),
            catalog=_CATALOG,
        )
        assert len(launched) == 1
        cmd = launched[0]
        assert f"oc-pass-{mid}-1" in cmd
        assert "-p" in cmd
        assert f"ConditionPathExists=!{halt_lock}" in cmd
        assert "--halt-incident" not in cmd
    finally:
        store.close()


def test_halt_lock_picks_only_x21_admitted_and_launches_oc_pass_recovery(tmp_path: Path) -> None:
    store = _open_store(tmp_path)
    halt_lock = tmp_path / "halt.lock"
    halt_lock.write_text(json.dumps({"state": "halted", "incident": "INC-42"}), encoding="utf-8")

    try:
        with store.write("state") as tx:
            _seed_session(tx, "cc-primary", role="manager", seat="role:primary", holds_seat=1)
            m_first = _insert_msg(tx, key="k-m1-primary", to="cc-primary")
            tx.execute("UPDATE messages SET state = 'passed', passed_at = 999.0, passed_seq = 1 WHERE id = ?", (m_first,))
            tx.execute("UPDATE sessions SET seat_input = ? WHERE id = 'cc-primary'", (m_first,))

            _seed_session(tx, "cc-rec-fork", role="manager_fork")
            _seed_session(tx, "cc-ordinary", role="worker")
            m_primary = _insert_msg(tx, key="k-tripwire", to="role:primary")
            m_rec = _insert_msg(tx, key="k-rec", to="cc-rec-fork")
            _m_ord = _insert_msg(tx, key="k-ord", to="cc-ordinary")

        def _x21_double(tx: Any, *, resolved_to: str, incident_id: str) -> None:
            assert incident_id == "INC-42"
            if state_sessions.holds(tx, resolved_to, "role:primary") or resolved_to == "cc-rec-fork":
                return
            raise StateRefused("halt_in_force", f"{resolved_to} held during {incident_id}")

        exts = CoreExtensions(hooks={"X21": [("F8", _x21_double)]}, store_modules={}, contexts={}, pieces=("F8",))
        launched: list[list[str]] = []
        res = Mail(store, clock=lambda: 1020.0).step(
            halt_lock_path=halt_lock,
            launch_unit=lambda cmd: launched.append(cmd),
            read_proc=lambda *_a, **_kw: "alive",
            exts=exts,
            catalog=_CATALOG,
        )
        assert not res["errors"]
        assert {item["id"] for item in res["picked"]} == {m_primary, m_rec}
        assert len(launched) == 2
        for cmd in launched:
            unit_arg = cmd[cmd.index("--unit") + 1]
            assert unit_arg.startswith("oc-pass-recovery-")
            assert "--halt-incident" in cmd
            assert "INC-42" in cmd
            assert not any(a.startswith("ConditionPathExists=") for a in cmd)
    finally:
        store.close()


def test_unreadable_halt_lock_fails_closed_picking_none(tmp_path: Path) -> None:
    store = _open_store(tmp_path)
    halt_lock = tmp_path / "halt.lock"
    halt_lock.write_text("{bad json", encoding="utf-8")

    try:
        with store.write("state") as tx:
            _seed_session(tx, "cc-mgr", role="manager")
            _seed_session(tx, "cc-w", engine="claude")
            _insert_msg(tx, key="k-bad-lock", to="cc-w")

        launched: list[list[str]] = []
        res = Mail(store, clock=lambda: 1020.0).step(
            halt_lock_path=halt_lock,
            launch_unit=lambda cmd: launched.append(cmd),
            read_proc=lambda *_a, **_kw: "alive",
            exts=_empty_exts(),
            catalog=_CATALOG,
        )
        assert res["halt_lock"] == "unreadable"
        assert res["picked"] == []
        assert launched == []
        assert any("halt_lock_unreadable" in e for e in res["errors"])
    finally:
        store.close()


def test_pass_writes_only_as_engine(tmp_path: Path) -> None:
    store = _open_store(tmp_path)
    try:
        with store.write("state") as tx:
            _seed_session(tx, "cc-mgr", role="manager")
            _seed_session(tx, "cc-w", engine="claude")
            mid = _insert_msg(tx, key="k-dead-claude", to="cc-w")
            tx.execute(
                """UPDATE messages
                      SET state = 'passing', claims = 1, passed_to = 'cc-w', generation = 1,
                          native_id = 'nid-e', claim_pid = 9099, claim_start = 555, claim_boot = 'boot-1',
                          marked_at = 1005.0
                    WHERE id = ?""",
                (mid,),
            )

        Mail(store, clock=lambda: 1020.0).step(
            halt_lock_path=tmp_path / "no-halt.lock",
            launch_unit=lambda _cmd: None,
            read_proc=lambda pid, *_a, **_kw: "gone" if pid == 9099 else "alive",
            exts=_empty_exts(),
            catalog=_CATALOG,
        )
        notices = store.read("SELECT sender FROM messages WHERE kind = 'notice'")
        assert len(notices) == 1
        assert notices[0]["sender"] == "engine"
    finally:
        store.close()


def test_watchdog_notify_only_from_loop_thread_after_pass_commit(tmp_path: Path) -> None:
    store = _open_store(tmp_path)
    try:
        events: list[tuple[str, int]] = []
        main_tid = threading.main_thread().ident
        keeper = Keeper(
            store,
            clock=lambda: 1000.0,
            notify=lambda payload: events.append((payload, threading.get_ident())),
            halt_lock_path=tmp_path / "no-halt.lock",
            launch_unit=lambda _cmd: None,
            read_proc=lambda *_a, **_kw: "alive",
            exts=_real_f5_exts(),
            catalog=_CATALOG,
        )
        keeper.run(passes=2, sleep=lambda _s: None)
        assert [p for p, _t in events] == ["READY=1", "WATCHDOG=1", "WATCHDOG=1"]
        assert all(tid == main_tid for _p, tid in events)
    finally:
        store.close()


def test_raise_in_any_pass_transaction_withholds_watchdog_and_is_journaled(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    store = _open_store(tmp_path)
    try:
        with store.write("state") as tx:
            _seed_session(tx, "cc-mgr", role="manager")
            # [ap:40QKKD] rev 5 §2.1/§5.1: Step 2 returns waiting rows only on purged targets.
            _seed_session(tx, "cc-closed", engine="claude", live_state="stopped", stop_act_generation=1)
            _insert_msg(tx, key="k-raise-tx", to="cc-closed")
        _seed_purged(store, "cc-closed", engine="claude")

        real_write = store.write

        def _failing_write(*args: Any, **kwargs: Any) -> Any:
            raise RuntimeError("injected-pass-tx-failure")

        monkeypatch.setattr(store, "write", _failing_write)
        notified: list[str] = []
        keeper = Keeper(
            store,
            clock=lambda: 1010.0,
            notify=notified.append,
            halt_lock_path=tmp_path / "no-halt.lock",
            launch_unit=lambda _cmd: None,
            read_proc=lambda *_a, **_kw: "alive",
            exts=_real_f5_exts(),
            catalog=_CATALOG,
        )
        keeper.run(passes=1, sleep=lambda _s: None)
        monkeypatch.setattr(store, "write", real_write)

        assert notified == ["READY=1"]
        stderr = capsys.readouterr().err
        assert "injected-pass-tx-failure" in stderr
        assert "Traceback" in stderr
    finally:
        store.close()


def test_raising_transaction_rolls_back_alone_and_the_pass_goes_on(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    store = _open_store(tmp_path)
    try:
        with store.write("state") as tx:
            _seed_session(tx, "cc-mgr", role="manager")
            # [ap:40QKKD] rev 5 §2.1/§5.1: Step 2 returns waiting rows only on purged targets (session_deleted).
            _seed_session(tx, "cc-closed-1", engine="claude", live_state="stopped", stop_act_generation=1)
            _seed_session(tx, "cc-closed-2", engine="claude", live_state="stopped", stop_act_generation=1)
            m1 = _insert_msg(tx, key="k-c1", to="cc-closed-1")
            m2 = _insert_msg(tx, key="k-c2", to="cc-closed-2")
        _seed_purged(store, "cc-closed-1", engine="claude")
        _seed_purged(store, "cc-closed-2", engine="claude")

        real_write = store.write
        calls = {"n": 0}

        from contextlib import contextmanager

        @contextmanager
        def _flaky_write(mod: Any) -> Any:
            calls["n"] += 1
            with real_write(mod) as tx:
                if calls["n"] == 1:
                    tx.execute("UPDATE messages SET refused_why = 'should-rollback' WHERE id = ?", (m1,))
                    raise RuntimeError("first-tx-fails")
                yield tx

        monkeypatch.setattr(store, "write", _flaky_write)
        res = Mail(store, clock=lambda: 1010.0).step(
            halt_lock_path=tmp_path / "no-halt.lock",
            launch_unit=lambda _cmd: None,
            read_proc=lambda *_a, **_kw: "alive",
            exts=_empty_exts(),
            catalog=_CATALOG,
        )
        monkeypatch.setattr(store, "write", real_write)

        assert len(res["errors"]) == 1
        r1 = store.read("SELECT state, refused_why FROM messages WHERE id = ?", (m1,))[0]
        r2 = store.read("SELECT state, returned_why FROM messages WHERE id = ?", (m2,))[0]
        assert r1["state"] == "waiting"
        assert r1["refused_why"] is None
        assert r2["state"] == "returned"
        assert r2["returned_why"] == "session_deleted"  # [ap:40QKKD] rev 5 §2.1/§5.1
    finally:
        store.close()


def test_no_skip_list_retry_count_or_memory_for_a_raising_row(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    store = _open_store(tmp_path)
    try:
        with store.write("state") as tx:
            _seed_session(tx, "cc-mgr", role="manager")
            # [ap:40QKKD] rev 5 §2.1/§5.1: Step 2 returns waiting rows only on purged targets.
            _seed_session(tx, "cc-closed", engine="claude", live_state="stopped", stop_act_generation=1)
            _insert_msg(tx, key="k-repeat-fail", to="cc-closed")
        _seed_purged(store, "cc-closed", engine="claude")

        attempts = {"n": 0}

        def _always_fail(*_a: Any, **_kw: Any) -> Any:
            attempts["n"] += 1
            raise RuntimeError("still-broken")

        monkeypatch.setattr(store, "write", _always_fail)
        notified: list[str] = []
        keeper = Keeper(
            store,
            clock=lambda: 1010.0,
            notify=notified.append,
            halt_lock_path=tmp_path / "no-halt.lock",
            launch_unit=lambda _cmd: None,
            read_proc=lambda *_a, **_kw: "alive",
            exts=_real_f5_exts(),
            catalog=_CATALOG,
        )
        keeper.run(passes=3, sleep=lambda _s: None)
        assert attempts["n"] == 3
        assert notified == ["READY=1"]
    finally:
        store.close()


def test_ready_sent_once_after_store_open_and_capture_armed_before_first_pass(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from engine.supervision import Deadlines

    store = _open_store(tmp_path)
    try:
        order: list[str] = []
        mail = Mail(store, clock=lambda: 1000.0)
        orig_step = mail.step
        orig_adopt = Deadlines.adopt_covered_reports

        def _recording_adopt(st: Any, **kwargs: Any) -> list[dict[str, Any]]:
            order.append("adopt_covered_reports")
            return orig_adopt(st, **kwargs)

        def _recording_step(**kwargs: Any) -> dict[str, Any]:
            order.append("pass")
            return orig_step(**kwargs)

        monkeypatch.setattr(Deadlines, "adopt_covered_reports", staticmethod(_recording_adopt))
        mail.step = _recording_step  # type: ignore[method-assign]
        keeper = Keeper(
            store,
            mail=mail,
            clock=lambda: 1000.0,
            notify=lambda msg: order.append(f"notify:{msg}"),
            halt_lock_path=tmp_path / "no-halt.lock",
            launch_unit=lambda _cmd: None,
            read_proc=lambda *_a, **_kw: "alive",
            exts=_real_f5_exts(),
            catalog=_CATALOG,
        )
        keeper.run(passes=2, sleep=lambda _s: None, arm_capture=lambda: order.append("arm_capture"))
        assert order == [
            "arm_capture",
            "adopt_covered_reports",
            "notify:READY=1",
            "pass",
            "notify:WATCHDOG=1",
            "pass",
            "notify:WATCHDOG=1",
        ]
    finally:
        store.close()


def test_loop_installs_no_sigterm_handler(tmp_path: Path) -> None:
    store = _open_store(tmp_path)
    try:
        before = signal.getsignal(signal.SIGTERM)
        keeper = Keeper(
            store,
            clock=lambda: 1000.0,
            notify=lambda _m: None,
            halt_lock_path=tmp_path / "no-halt.lock",
            launch_unit=lambda _cmd: None,
            read_proc=lambda *_a, **_kw: "alive",
            exts=_real_f5_exts(),
            catalog=_CATALOG,
        )
        keeper.run(passes=1, sleep=lambda _s: None)
        assert signal.getsignal(signal.SIGTERM) == before
    finally:
        store.close()


def test_gone_ring_names_reboot_or_process_gone_from_i9(tmp_path: Path) -> None:
    boot_file = tmp_path / "boot_id"
    boot_file.write_text("boot-current\n", encoding="utf-8")

    store = _open_store(tmp_path)
    try:
        with store.write("state") as tx:
            _seed_session(tx, "cc-mgr", role="manager")
            _seed_session(tx, "cc-same-boot", engine="claude", boot_id="boot-current")
            _seed_session(tx, "cc-old-boot", engine="claude", boot_id="boot-previous")
            _seed_session(tx, "cc-recv-1", engine="claude", boot_id="boot-current")
            _seed_session(tx, "cc-recv-2", engine="claude", boot_id="boot-current")
            r1 = _insert_msg(tx, key="ring:same", to="cc-recv-1", kind="ring", wake="gone:cc-same-boot", body="lost")
            r2 = _insert_msg(tx, key="ring:reboot", to="cc-recv-2", kind="ring", wake="gone:cc-old-boot", body="lost")

        def _oracle(pid: Any, pid_start: Any, boot_id: Any) -> str:
            if boot_id == "boot-previous" or pid == 5001:
                return "gone"
            return "alive"

        # Give receivers distinct pids so they read alive while watched targets read gone.
        with store.write("state") as tx:
            tx.execute("UPDATE sessions SET pid = 6001 WHERE id IN ('cc-recv-1', 'cc-recv-2')")

        res = Mail(store, clock=lambda: 1010.0).step(
            halt_lock_path=tmp_path / "no-halt.lock",
            launch_unit=lambda _cmd: None,
            read_proc=_oracle,
            boot_id_path=boot_file,
            exts=_empty_exts(),
            catalog=_CATALOG,
        )
        by_id = {item["id"]: item for item in res["picked"]}
        assert by_id[r1]["rang_on"] == "gone"
        assert by_id[r1]["gone_detail"] == "process gone"
        assert by_id[r2]["rang_on"] == "gone"
        assert by_id[r2]["gone_detail"] == "host rebooted"

        row1 = dict(store.read("SELECT * FROM messages WHERE id = ?", (r1,))[0])
        row2 = dict(store.read("SELECT * FROM messages WHERE id = ?", (r2,))[0])
        assert "process gone" in compose_delivered_text(row1, row1, rang_on="gone", gone_detail=by_id[r1]["gone_detail"])
        assert "host rebooted" in compose_delivered_text(row2, row2, rang_on="gone", gone_detail=by_id[r2]["gone_detail"])
    finally:
        store.close()


def test_stale_build_error_exits_75(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    store = _open_store(tmp_path)
    try:
        mail = Mail(store, clock=lambda: 1000.0)
        monkeypatch.setattr(mail, "step", lambda **_kw: (_ for _ in ()).throw(StaleBuildError("engine", 12, 11)))
        keeper = Keeper(store, mail=mail, notify=lambda _m: None)
        with pytest.raises(SystemExit) as exc:
            keeper.run(passes=1, sleep=lambda _s: None)
        assert exc.value.code == 75
    finally:
        store.close()


def test_keeper_clears_open_engine_fault_on_first_clean_pass_only(tmp_path: Path) -> None:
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
                    "invocation_id": "inv-keep-1",
                    "service_result": "watchdog",
                    "exit_code": "killed",
                    "exit_status": 6,
                    "observed_at": 1000.0,
                },
            )
        notified: list[str] = []
        keeper = Keeper(
            store,
            clock=lambda: 1100.0,
            notify=notified.append,
            halt_lock_path=tmp_path / "no-halt.lock",
            launch_unit=lambda _cmd: None,
            read_proc=lambda *_a, **_kw: "alive",
            exts=_real_f5_exts(),
            catalog=_CATALOG,
        )
        keeper.run(passes=2, sleep=lambda _s: None)
        assert notified == ["READY=1", "WATCHDOG=1", "WATCHDOG=1"]
        head = Room(store).unit_notice("system", "oc-engine.service")["data"]
        assert head["meaning"] == "all_clear"
        assert head["source"] == "completed_pass"
        assert head["reason"] == "completed_pass"
        clear_msgs = store.read("SELECT id, supersedes FROM messages WHERE key LIKE 'unit-notice:system:oc-engine.service:clear:%'")
        assert len(clear_msgs) == 1
        assert clear_msgs[0]["supersedes"] == r_fault["message_id"]
    finally:
        store.close()


def test_keeper_does_not_clear_open_engine_fault_on_error_pass(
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
                    "invocation_id": "inv-keep-err",
                    "service_result": "watchdog",
                    "exit_code": "killed",
                    "exit_status": 6,
                    "observed_at": 1000.0,
                },
            )
        mail = Mail(store, clock=lambda: 1100.0)
        monkeypatch.setattr(
            mail,
            "step",
            lambda **_kw: {"settled": [], "returned": [], "picked": [], "launched": [], "settlers_launched": [], "errors": ["injected-err"]},
        )
        notified: list[str] = []
        keeper = Keeper(store, mail=mail, clock=lambda: 1100.0, notify=notified.append)
        keeper.run(passes=1, sleep=lambda _s: None)
        assert notified == ["READY=1"]
        head = Room(store).unit_notice("system", "oc-engine.service")["data"]
        assert head["meaning"] == "fault"
        assert head["message_id"] == r_fault["message_id"]
    finally:
        store.close()


def test_default_keeper_and_mail_step_load_declared_catalog_and_fail_loud_on_corrupt(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """WO 2 (F5): default Keeper(store) and Mail(store).step() load allocator-providers.json without catalog=."""
    import allocator_providers

    store = _open_store(tmp_path)
    try:
        with store.write("state") as tx:
            _seed_session(tx, "cc-mgr", role="manager")
            _seed_program(tx, "[ap:SIGSW2]", lifecycle="open", excluded_families=["rule:no_chinese"])
            _seed_session(
                tx,
                "cc-ok",
                engine="claude",
                program="[ap:SIGSW2]",
                model="anthropic/claude-opus-5-5",
                requested_model="anthropic/claude-opus-5-5",
            )
            _seed_session(
                tx,
                "ses-ok",
                engine="opencode",
                program="[ap:SIGSW2]",
                model=None,
                requested_model="openai/gpt-6.1-sol",
            )
            _seed_session(
                tx,
                "agy-ok",
                engine="antigravity",
                program="[ap:SIGSW2]",
                model="antigravity/gemini-4-neon",
                requested_model="antigravity/gemini-4-neon",
            )
            _seed_session(
                tx,
                "ses-bad",
                engine="opencode",
                program="[ap:SIGSW2]",
                model=None,
                requested_model="ollama-cloud/deepseek-v4.1-flash",
            )
            m_cl = _insert_msg(tx, key="wo2-cl", to="cc-ok", body="claude work")
            m_oc = _insert_msg(tx, key="wo2-oc", to="ses-ok", body="opencode work")
            m_ag = _insert_msg(tx, key="wo2-ag", to="agy-ok", body="neon work")
            m_ex = _insert_msg(tx, key="wo2-ex", to="ses-bad", body="excluded work")

        # Default Mail.step (no catalog= kwarg) picks all 3 allowed engines and skips excluded Chinese model.
        step_res = Mail(store, clock=lambda: 1010.0).step(
            halt_lock_path=tmp_path / "no-halt.lock",
            launch_unit=lambda _cmd: None,
            read_proc=lambda *_a, **_kw: "alive",
            exts=_empty_exts(),
        )
        assert {p["id"] for p in step_res["picked"]} == {m_cl, m_oc, m_ag}
        assert m_ex not in {p["id"] for p in step_res["picked"]}
        assert step_res["errors"] == []

        # Default Keeper(store) (no catalog= kwarg) loads the real catalog and picks all 3 allowed engines.
        keeper = Keeper(
            store,
            clock=lambda: 1010.0,
            notify=lambda _m: None,
            halt_lock_path=tmp_path / "no-halt.lock",
            launch_unit=lambda _cmd: None,
            read_proc=lambda *_a, **_kw: "alive",
            exts=_empty_exts(),
        )
        rep = keeper.run_pass()
        assert {p["id"] for p in rep["mail"]["picked"]} == {m_cl, m_oc, m_ag}
        assert rep["errors"] == []

        # Corrupt / missing catalog fails loudly with ProviderDataError (never silently None / unproved).
        bad_file = tmp_path / "corrupt-providers.json"
        bad_file.write_text("{not valid json", encoding="utf-8")
        monkeypatch.setattr(allocator_providers, "DATA_PATH", bad_file)
        allocator_providers.load_provider_data.cache_clear()
        try:
            with pytest.raises(allocator_providers.ProviderDataError):
                Keeper(store)
            with pytest.raises(allocator_providers.ProviderDataError):
                Mail(store, clock=lambda: 1010.0).step(
                    halt_lock_path=tmp_path / "no-halt.lock",
                    launch_unit=lambda _cmd: None,
                    read_proc=lambda *_a, **_kw: "alive",
                    exts=_empty_exts(),
                )
            monkeypatch.setattr(allocator_providers, "DATA_PATH", tmp_path / "missing-providers.json")
            allocator_providers.load_provider_data.cache_clear()
            with pytest.raises(allocator_providers.ProviderDataError):
                Keeper(store)
        finally:
            allocator_providers.load_provider_data.cache_clear()
    finally:
        store.close()


def test_nonzero_launch_exit_fails_loud_and_suppresses_watchdog_for_pass_and_settler(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """WO 3 (F10): nonzero systemd-run exit is an error, never appended to launched/settlers_launched or WATCHDOG=1."""
    import subprocess
    from engine.msg import store as msg_store

    store = _open_store(tmp_path)
    try:
        with store.write("state") as tx:
            _seed_session(tx, "cc-mgr", role="manager")
            _seed_session(tx, "cc-target", engine="claude")
            _seed_session(tx, "ses-oc", engine="opencode")
            m_pass = _insert_msg(tx, key="wo3-pass", to="cc-target", body="deliver me")
            m_settle = _insert_msg(tx, key="wo3-settle", to="ses-oc", body="settle me")
            tx.execute(
                """UPDATE messages
                      SET state = 'passing', passed_to = 'ses-oc', claims = 1,
                          native_id = 'oc-nat-1', claim_pid = 99991,
                          claim_start = 12345, claim_boot = 'boot-old', marked_at = 950.0
                    WHERE id = ?""",
                (m_settle,),
            )

        def _oracle(pid: Any, *_a: Any, **_kw: Any) -> str:
            return "gone" if pid == 99991 else "alive"

        # 1. Default _default_launch_unit (launch_unit=None) with subprocess.run returning exit 1.
        monkeypatch.setattr(
            msg_store.subprocess,
            "run",
            lambda cmd, **_kw: subprocess.CompletedProcess(cmd, 1, stdout="", stderr="Failed to connect to bus"),
        )
        notified_default: list[str] = []
        keeper_default = Keeper(
            store,
            clock=lambda: 1010.0,
            notify=notified_default.append,
            halt_lock_path=tmp_path / "no-halt.lock",
            launch_unit=None,
            read_proc=_oracle,
            exts=_real_f5_exts(),
            catalog=_CATALOG,
        )
        keeper_default.run(passes=1, sleep=lambda _s: None)
        err_out = capsys.readouterr().err
        assert notified_default == ["READY=1"]  # WATCHDOG=1 suppressed!
        assert "Failed to connect to bus" in err_out

        # Direct Mail.step with default launcher records errors for both pass and settler, launches neither.
        res_default = Mail(store, clock=lambda: 1010.0).step(
            halt_lock_path=tmp_path / "no-halt.lock",
            launch_unit=None,
            read_proc=_oracle,
            exts=_empty_exts(),
            catalog=_CATALOG,
        )
        assert res_default["launched"] == []
        assert res_default["settlers_launched"] == []
        assert any(f"launch-pass:M-{m_pass}" in e and "Failed to connect to bus" in e for e in res_default["errors"])
        assert any(f"launch-settle:M-{m_settle}" in e and "Failed to connect to bus" in e for e in res_default["errors"])

        # 2. Injected launcher returning nonzero CompletedProcess directly (without raising).
        notified_inj: list[str] = []
        keeper_inj = Keeper(
            store,
            clock=lambda: 1010.0,
            notify=notified_inj.append,
            halt_lock_path=tmp_path / "no-halt.lock",
            launch_unit=lambda cmd: subprocess.CompletedProcess(cmd, 2, stdout="", stderr="unit start denied"),
            read_proc=_oracle,
            exts=_real_f5_exts(),
            catalog=_CATALOG,
        )
        keeper_inj.run(passes=1, sleep=lambda _s: None)
        err_inj = capsys.readouterr().err
        assert notified_inj == ["READY=1"]  # WATCHDOG=1 suppressed!
        assert "unit start denied" in err_inj

        res_inj = Mail(store, clock=lambda: 1010.0).step(
            halt_lock_path=tmp_path / "no-halt.lock",
            launch_unit=lambda cmd: subprocess.CompletedProcess(cmd, 2, stdout="", stderr="unit start denied"),
            read_proc=_oracle,
            exts=_empty_exts(),
            catalog=_CATALOG,
        )
        assert res_inj["launched"] == []
        assert res_inj["settlers_launched"] == []
        assert any(f"launch-pass:M-{m_pass}" in e and "exit 2: unit start denied" in e for e in res_inj["errors"])
        assert any(f"launch-settle:M-{m_settle}" in e and "exit 2: unit start denied" in e for e in res_inj["errors"])

        # 3. Positive control: returncode 0 appends both and sends WATCHDOG=1.
        notified_ok: list[str] = []
        keeper_ok = Keeper(
            store,
            clock=lambda: 1010.0,
            notify=notified_ok.append,
            halt_lock_path=tmp_path / "no-halt.lock",
            launch_unit=lambda cmd: subprocess.CompletedProcess(cmd, 0, stdout="", stderr=""),
            read_proc=_oracle,
            exts=_real_f5_exts(),
            catalog=_CATALOG,
        )
        keeper_ok.run(passes=1, sleep=lambda _s: None)
        assert notified_ok == ["READY=1", "WATCHDOG=1"]
        res_ok = Mail(store, clock=lambda: 1010.0).step(
            halt_lock_path=tmp_path / "no-halt.lock",
            launch_unit=lambda cmd: subprocess.CompletedProcess(cmd, 0, stdout="", stderr=""),
            read_proc=_oracle,
            exts=_empty_exts(),
            catalog=_CATALOG,
        )
        assert [x["id"] for x in res_ok["launched"]] == [m_pass]
        assert [x["id"] for x in res_ok["settlers_launched"]] == [m_settle]
        assert res_ok["errors"] == []
    finally:
        store.close()


# ==============================================================================
# [ap:AOSNVP] R1 · Mail.step Step 2 session_closed sender return notifications
# ==============================================================================


def test_step2_session_closed_sender_target_resolution_and_exclusions(tmp_path: Path) -> None:
    """R1: Step 2 notifies resolved sender target once on steer/ask/answer/carry returns; excludes warm, self, notice/ring, and superseded."""
    store = _open_store(tmp_path)
    try:
        with store.write("state") as tx:
            _seed_program(tx, "[ap:R1OPEN]", lifecycle="open")
            _seed_program(tx, "[ap:R1SEAL]", lifecycle="sealed")

            # Purged Neon recipient ([ap:40QKKD] rev 5 §2.1/§5.1: Step 2 returns waiting rows on purged targets only).
            _seed_session(tx, "agy-closed", engine="antigravity", role="worker", program="[ap:R1OPEN]", live_state="stopped", stop_act_generation=1)

            # Senders covering every target-resolution branch:
            # 1. Open program seat holder -> program:[ap:R1OPEN]
            _seed_session(tx, "cc-cond-open", role="conductor", program="[ap:R1OPEN]", seat="program:[ap:R1OPEN]", holds_seat=1)
            # 2. Seated Conductor of sealed program -> role:primary
            _seed_session(tx, "cc-cond-seal", role="conductor", program="[ap:R1SEAL]", seat="program:[ap:R1SEAL]", holds_seat=1)
            # 3. Replaced standing role:desk holder -> role:desk (current holder)
            _seed_session(tx, "cc-desk-old", role="desk", seat="role:desk", holds_seat=0, live_state="stopped", stop_act_generation=1)
            _seed_session(tx, "cc-desk-cur", role="desk", seat="role:desk", holds_seat=1)
            # 4. Open unseated sender -> its session id
            _seed_session(tx, "cc-unseated-open", role="worker", program="[ap:R1OPEN]")
            # 5. Purged unseated sender of open program -> program:[ap:R1OPEN] ([ap:40QKKD] rev 5 §5.1/§5.3)
            _seed_session(tx, "cc-unseated-closed-open", role="worker", program="[ap:R1OPEN]", live_state="stopped", stop_act_generation=1)
            # 6. Purged unseated sender of sealed program -> role:primary ([ap:40QKKD] rev 5 §5.1/§5.3)
            _seed_session(tx, "cc-unseated-closed-seal", role="worker", program="[ap:R1SEAL]", live_state="stopped", stop_act_generation=1)
            # 7. Primary seat holder (needed so primary notices exist cleanly)
            _seed_session(tx, "cc-primary", role="manager", seat="role:primary", holds_seat=1)

            # Returnable kinds: steer, ask, answer, carry
            m1 = _insert_msg(tx, key="r1-cond-open", kind="steer", sender="cc-cond-open", to="agy-closed", body="s1")
            m2 = _insert_msg(tx, key="r1-cond-seal", kind="ask", sender="cc-cond-seal", to="agy-closed", body="s2")
            m3 = _insert_msg(tx, key="r1-desk-old", kind="steer", sender="cc-desk-old", to="agy-closed", body="s3")
            m4 = _insert_msg(tx, key="r1-unseat-open", kind="steer", sender="cc-unseated-open", to="agy-closed", body="s4")
            m5 = _insert_msg(tx, key="r1-unseat-c-open", kind="steer", sender="cc-unseated-closed-open", to="agy-closed", body="s5")
            m6 = _insert_msg(tx, key="r1-unseat-c-seal", kind="steer", sender="cc-unseated-closed-seal", to="agy-closed", body="s6")
            m7 = _insert_msg(tx, key="r1-nonsess", kind="steer", sender="job:oc-boom", to="agy-closed", body="s7")

            # Answer kind (replied to ask by agy-closed)
            ask_id = _insert_msg(tx, key="r1-ask-src", kind="ask", sender="agy-closed", to="cc-unseated-open", body="q")
            m8_ans = int(
                state_messages.insert_message(
                    tx,
                    key="r1-ans",
                    kind="answer",
                    sender="cc-unseated-open",
                    to="agy-closed",
                    reply_to=ask_id,
                    body="a",
                    delivery="steer",
                )[0]["id"]
            )

            # Exclusions (ZERO session-closed notices):
            # - warm sender
            m_warm = _insert_msg(tx, key="r1-warm", kind="steer", sender="job:oc-base-warm", to="agy-closed", body="w")
            # - self-target (sender == closed target)
            m_self = _insert_msg(tx, key="r1-self", kind="steer", sender="agy-closed", to="agy-closed", body="self")
            # - notice and ring kinds
            m_note = _insert_msg(tx, key="r1-note", kind="notice", sender="engine", to="agy-closed", body="n")
            m_ring = _insert_msg(tx, key="r1-ring", kind="ring", sender="cc-cond-open", to="agy-closed", wake="at:500", body="r")
            # - superseded return
            m_sup = _insert_msg(tx, key="r1-sup-1", kind="steer", sender="cc-cond-open", to="agy-closed", body="sup")
            tx.execute(
                """INSERT INTO messages(key, kind, sender, "to", body, supersedes, wake, delivery, created_at, state, claims)
                   VALUES ('r1-sup-2', 'steer', 'cc-cond-open', 'cc-unseated-open', 'new', ?, 'now', 'steer', 1001.0, 'waiting', 0)""",
                (m_sup,),
            )

        # [ap:40QKKD] rev 5 §2.1/§5.1/§5.3: purge target and purged unseated senders.
        _seed_purged(store, "agy-closed", engine="antigravity")
        _seed_purged(store, "cc-unseated-closed-open", engine="claude")
        _seed_purged(store, "cc-unseated-closed-seal", engine="claude")

        res = Mail(store, clock=lambda: 1050.0).step(
            halt_lock_path=tmp_path / "no-halt.lock",
            launch_unit=lambda _cmd: None,
            read_proc=lambda *_a, **_kw: "alive",
            exts=_empty_exts(),
            catalog=_CATALOG,
        )
        assert res["errors"] == []

        # [ap:40QKKD] rev 5 §5.1: Step 2 emits keyed session-deleted:<mid>:<target> notices with returned_why='session_deleted'.
        notices = store.read(
            "SELECT key, sender, \"to\", body FROM messages WHERE key LIKE 'session-deleted:%' ORDER BY id ASC"
        )
        by_key = {row["key"]: dict(row) for row in notices}
        expected = {
            f"session-deleted:{m1}:program:[ap:R1OPEN]": ("program:[ap:R1OPEN]", "steer"),
            f"session-deleted:{m2}:role:primary": ("role:primary", "ask"),
            f"session-deleted:{m3}:role:desk": ("role:desk", "steer"),
            f"session-deleted:{m4}:cc-unseated-open": ("cc-unseated-open", "steer"),
            f"session-deleted:{m5}:program:[ap:R1OPEN]": ("program:[ap:R1OPEN]", "steer"),
            f"session-deleted:{m6}:role:primary": ("role:primary", "steer"),
            f"session-deleted:{m7}:role:primary": ("role:primary", "steer"),
            f"session-deleted:{m8_ans}:cc-unseated-open": ("cc-unseated-open", "answer"),
            # Purged unseated self-sender in open program resolves to its open program Conductor (never to purged agy-closed itself).
            f"session-deleted:{m_self}:program:[ap:R1OPEN]": ("program:[ap:R1OPEN]", "steer"),
        }
        assert set(by_key) == set(expected)
        for key, (exp_to, exp_kind) in expected.items():
            row = by_key[key]
            assert row["sender"] == "engine"
            assert row["to"] == exp_to
            assert row["to"] != "agy-closed"
            assert "session_deleted" in row["body"]  # [ap:40QKKD] rev 5 §5.1
            assert exp_kind in row["body"]

        for excluded_mid in (m_warm, m_note, m_ring, m_sup):
            assert not any(k.startswith(f"session-deleted:{excluded_mid}:") for k in by_key)
    finally:
        store.close()


def test_step2_session_closed_ring_dedup_ownership_and_multihop_carry_chain(tmp_path: Path) -> None:
    """R1: Open-holder seat/session rings suppress duplicate notices across full carry chains; closed/replaced/sealed/watcher/superseded rings do not."""
    from engine.msg.worker import evaluate_wake

    store = _open_store(tmp_path)
    try:
        with store.write("state") as tx:
            _seed_program(tx, "[ap:R1P1]", lifecycle="open")
            _seed_program(tx, "[ap:R1P2]", lifecycle="open")
            _seed_program(tx, "[ap:R1PS]", lifecycle="sealed")
            _seed_session(tx, "cc-primary", role="manager", seat="role:primary", holds_seat=1)

            # Purged Neon workers ([ap:40QKKD] rev 5 §2.1/§5.1)
            _seed_session(tx, "agy-c1", engine="antigravity", role="worker", program="[ap:R1P1]", live_state="stopped", stop_act_generation=1)
            _seed_session(tx, "agy-c2", engine="antigravity", role="worker", program="[ap:R1P1]", live_state="stopped", stop_act_generation=1)
            _seed_session(tx, "agy-c3", engine="antigravity", role="worker", program="[ap:R1P2]", live_state="stopped", stop_act_generation=1)

            # Open seated Conductor (holds_seat=1) -> owns session-addressed ring (dispatch_two_tx pattern) AND seat-addressed ring
            _seed_session(tx, "cc-cond-1", role="conductor", program="[ap:R1P1]", seat="program:[ap:R1P1]", holds_seat=1)
            # Another unrelated watcher
            _seed_session(tx, "cc-watcher", role="worker", program="[ap:R1P1]")

            # Case A: Open current holder owns session-addressed ring -> 0 notices, ring wakes via evaluate_wake
            m_sess_ring = _insert_msg(tx, key="r1-a-msg", kind="steer", sender="cc-cond-1", to="agy-c1", body="a")
            r_sess = _insert_msg(
                tx, key="r1-a-ring", kind="ring", sender="cc-cond-1", to="cc-cond-1", wake=f"covered:{m_sess_ring}", body="w"
            )

            # Case B: Open current holder owns seat-addressed ring -> 0 notices
            m_seat_ring = _insert_msg(tx, key="r1-b-msg", kind="steer", sender="cc-cond-1", to="agy-c1", body="b")
            r_seat = _insert_msg(
                tx, key="r1-b-ring", kind="ring", sender="cc-cond-1", to="program:[ap:R1P1]", wake=f"covered:{m_seat_ring}", body="w"
            )

            # Case C: Different watcher owns ring -> watcher ring wakes AND sender STILL gets 1 notice
            m_other_watch = _insert_msg(tx, key="r1-c-msg", kind="steer", sender="cc-cond-1", to="agy-c1", body="c")
            r_watcher = _insert_msg(
                tx, key="r1-c-ring", kind="ring", sender="cc-watcher", to="cc-watcher", wake=f"covered:{m_other_watch}", body="w"
            )

            # Case D: Superseded ring on sender does NOT suppress notice
            m_sup_ring_msg = _insert_msg(tx, key="r1-d-msg", kind="steer", sender="cc-cond-1", to="agy-c1", body="d")
            r_sup_old = _insert_msg(
                tx, key="r1-d-ring-old", kind="ring", sender="cc-cond-1", to="cc-cond-1", wake=f"covered:{m_sup_ring_msg}", body="old"
            )
            tx.execute(
                """INSERT INTO messages(key, kind, sender, "to", body, supersedes, wake, delivery, created_at, state, claims)
                   VALUES ('r1-d-ring-new', 'ring', 'cc-cond-1', 'cc-cond-1', 'new', ?, 'at:9999', 'steer', 1001.0, 'waiting', 0)""",
                (r_sup_old,),
            )

            # Case E: Replaced OPEN holder (holds_seat=0) with session ring -> must NOT suppress successor's notice!
            _seed_session(tx, "cc-cond-replaced", role="conductor", program="[ap:R1P2]", seat="program:[ap:R1P2]", holds_seat=0)
            _seed_session(tx, "cc-cond-succ", role="conductor", program="[ap:R1P2]", seat="program:[ap:R1P2]", holds_seat=1)
            m_replaced = _insert_msg(tx, key="r1-e-msg", kind="steer", sender="cc-cond-replaced", to="agy-c3", body="e")
            _insert_msg(
                tx, key="r1-e-ring", kind="ring", sender="cc-cond-replaced", to="cc-cond-replaced", wake=f"covered:{m_replaced}", body="w"
            )

            # Case F: Former stopped/purged holder (holds_seat=0) with session ring -> must NOT suppress successor's notice!
            _seed_session(
                tx, "cc-desk-closed", role="desk", seat="role:desk", holds_seat=0, live_state="stopped", stop_act_generation=1
            )
            _seed_session(tx, "cc-desk-live", role="desk", seat="role:desk", holds_seat=1)
            m_closed_sender = _insert_msg(tx, key="r1-f-msg", kind="steer", sender="cc-desk-closed", to="agy-c1", body="f")
            _insert_msg(
                tx, key="r1-f-ring", kind="ring", sender="cc-desk-closed", to="cc-desk-closed", wake=f"covered:{m_closed_sender}", body="w"
            )

            # Case G: Open Conductor of SEALED program (holds_seat=1, target falls back to role:primary) with session ring -> MUST NOT suppress role:primary notice!
            _seed_session(tx, "cc-cond-sealed-open", role="conductor", program="[ap:R1PS]", seat="program:[ap:R1PS]", holds_seat=1)
            m_sealed_fb = _insert_msg(tx, key="r1-g-msg", kind="steer", sender="cc-cond-sealed-open", to="agy-c1", body="g")
            _insert_msg(
                tx,
                key="r1-g-ring",
                kind="ring",
                sender="cc-cond-sealed-open",
                to="cc-cond-sealed-open",
                wake=f"covered:{m_sealed_fb}",
                body="w",
            )

            # Case H: Multi-hop carry chain M1 -> M2 -> M3 (carry_of=M1) with sender session ring on INTERMEDIATE M2!
            m_h1 = _insert_msg(tx, key="r1-h-m1", kind="steer", sender="cc-cond-1", to="agy-c2", body="hop1")
            tx.execute(
                "UPDATE messages SET state = 'passed', passed_to = 'agy-c2', passed_seq = 1, generation = 1 WHERE id = ?",
                (m_h1,),
            )
            m_h2 = int(state_messages.carry(tx, m_h1, now=910.0)[0]["id"])
            tx.execute(
                "UPDATE messages SET state = 'passed', passed_to = 'agy-c2', passed_seq = 2, generation = 2 WHERE id = ?",
                (m_h2,),
            )
            m_h3 = int(state_messages.carry(tx, m_h2, now=920.0)[0]["id"])
            # Ring watches INTERMEDIATE hop m_h2 (neither root m_h1 nor returned m_h3)!
            r_mid_hop = _insert_msg(
                tx, key="r1-h-ring-m2", kind="ring", sender="cc-cond-1", to="cc-cond-1", wake=f"covered:{m_h2}", body="watch m2"
            )

        # [ap:40QKKD] rev 5 §2.1/§5.1: Step 2 returns waiting rows only on purged targets.
        for purged_sid, purged_eng in (
            ("agy-c1", "antigravity"),
            ("agy-c2", "antigravity"),
            ("agy-c3", "antigravity"),
            ("cc-desk-closed", "claude"),
        ):
            _seed_purged(store, purged_sid, engine=purged_eng)

        res = Mail(store, clock=lambda: 1050.0).step(
            halt_lock_path=tmp_path / "no-halt.lock",
            launch_unit=lambda _cmd: None,
            read_proc=lambda *_a, **_kw: "alive",
            exts=_empty_exts(),
            catalog=_CATALOG,
        )
        assert res["errors"] == []

        # [ap:40QKKD] rev 5 §5.1: Step 2 emits keyed session-deleted:<mid>:<target> notices.
        notices = store.read("SELECT key, \"to\" FROM messages WHERE key LIKE 'session-deleted:%'")
        by_key = {row["key"]: row["to"] for row in notices}

        # Suppressed (open holder's own session ring, seat ring, and intermediate-hop carry ring):
        assert not any(k.startswith(f"session-deleted:{m_sess_ring}:") for k in by_key)
        assert not any(k.startswith(f"session-deleted:{m_seat_ring}:") for k in by_key)
        assert not any(k.startswith(f"session-deleted:{m_h3}:") for k in by_key)

        # Emitted (other watcher, superseded ring, replaced open holder, former purged holder, sealed-program fallback):
        assert by_key[f"session-deleted:{m_other_watch}:program:[ap:R1P1]"] == "program:[ap:R1P1]"
        assert by_key[f"session-deleted:{m_sup_ring_msg}:program:[ap:R1P1]"] == "program:[ap:R1P1]"
        assert by_key[f"session-deleted:{m_replaced}:program:[ap:R1P2]"] == "program:[ap:R1P2]"
        assert by_key[f"session-deleted:{m_closed_sender}:role:desk"] == "role:desk"
        assert by_key[f"session-deleted:{m_sealed_fb}:role:primary"] == "role:primary"

        # Verify actual evaluate_wake wakes every real ring once with rang_on='returned'.
        with store.read_snapshot() as snap:
            from engine.room import _SnapshotTx

            rtx = _SnapshotTx(snap)
            for rid in (r_sess, r_seat, r_watcher, r_mid_hop):
                row = rtx.execute("SELECT * FROM messages WHERE id = ?", (rid,)).fetchone()
                assert evaluate_wake(rtx, dict(row), now=1050.0) == (True, "returned", None)

        # Verify EXPLAIN QUERY PLAN uses existing indexes with zero SCAN messages.
        eqp_carry = " ".join(
            r[3]
            for r in store.read(
                "EXPLAIN QUERY PLAN SELECT id FROM messages WHERE carry_of = ? ORDER BY id ASC",
                (m_h1,),
            )
        )
        assert "idx_messages_carry_of" in eqp_carry
        assert "SCAN messages" not in eqp_carry

        eqp_rings = " ".join(
            r[3]
            for r in store.read(
                'EXPLAIN QUERY PLAN SELECT id, carry_of FROM messages '
                'WHERE "to" = ? AND state = \'waiting\' '
                "AND kind = 'ring' AND wake IN (?, ?, ?) ORDER BY id ASC",
                ("program:[ap:R1P1]", f"covered:{m_h1}", f"covered:{m_h2}", f"covered:{m_h3}"),
            )
        )
        assert (
            "idx_messages_to_wake_id" in eqp_rings or "idx_messages_to_state_id" in eqp_rings
        ), eqp_rings
        assert "SCAN messages" not in eqp_rings
    finally:
        store.close()


# ==============================================================================
# A22 · Real Keeper startup F5 adoption precedes READY and is not a pass ([ap:2NMN5L] rev 3)
# ==============================================================================


def test_startup_adoption_precedes_ready_and_is_not_a_pass(tmp_path: Path) -> None:
    """A22: Real Keeper.run adopts direct & R/A/C/B cohorts before READY, preserves current-uncovered control, fails loud on missing F5/schema."""
    from test_engine_supervision_deadline_lifecycle import build_pinned_old_cohort_db

    db_path, meta = build_pinned_old_cohort_db(tmp_path, "combined_keeper_ready")
    store = Store.open(db_path, create=False)
    try:
        order: list[str] = []
        ready_heads: dict[str, Any] = {}
        mail = Mail(store, clock=lambda: 3000.0)
        orig_step = mail.step

        def _recording_step(**kwargs: Any) -> dict[str, Any]:
            order.append("pass")
            return orig_step(**kwargs)

        mail.step = _recording_step  # type: ignore[method-assign]

        def _notify(msg: str) -> None:
            order.append(f"notify:{msg}")
            if msg == "READY=1":
                room = Room(store)
                ready_heads["direct"] = room.deadline(meta["direct_worker"])["data"]
                ready_heads["racb"] = room.deadline(meta["racb_worker"])["data"]
                ready_heads["neg"] = room.deadline(meta["neg_worker"])["data"]

        keeper = Keeper(
            store,
            mail=mail,
            clock=lambda: 3000.0,
            notify=_notify,
            halt_lock_path=tmp_path / "no-halt.lock",
            launch_unit=lambda _cmd: None,
            read_proc=lambda *_a, **_kw: "alive",
            catalog=_CATALOG,
        )
        keeper.run(passes=2, sleep=lambda _s: None, arm_capture=lambda: order.append("arm_capture"))

        # Exact order: capture -> READY once -> exactly 2 requested passes (adoption is NOT a pass!).
        assert order == ["arm_capture", "notify:READY=1", "pass", "notify:WATCHDOG=1", "pass", "notify:WATCHDOG=1"]
        assert keeper.number == 2

        # Both direct-covered and R/A/C/B handled-carry subjects ALREADY had committed heads at READY!
        assert ready_heads["direct"]["deadline_n"] == 2
        assert ready_heads["direct"]["message"]["state"] == "waiting"
        assert ready_heads["direct"]["message"]["supersedes"] == meta["direct_r"]
        assert ready_heads["direct"]["message"]["wake"] == f"at:{meta['direct_until']}"
        assert ready_heads["direct"]["message"]["to"] == "program:[ap:OLDPRG]"

        assert ready_heads["racb"]["deadline_n"] == 2
        assert ready_heads["racb"]["message"]["state"] == "waiting"
        assert ready_heads["racb"]["message"]["supersedes"] == meta["racb_r"]
        assert ready_heads["racb"]["message"]["wake"] == f"at:{meta['racb_until']}"
        assert ready_heads["racb"]["message"]["to"] == "program:[ap:OLDPRG]"

        # Current uncovered-member control retained its original head!
        assert ready_heads["neg"]["deadline_n"] == 1
        assert ready_heads["neg"]["deadline_id"] == meta["neg_r"]
    finally:
        store.close()

    # Required F5 binding failure (empty exts without F5 context) propagates BEFORE READY!
    store_missing_f5 = _open_store(tmp_path / "missing_f5")
    try:
        notified_f5: list[str] = []
        with pytest.raises(StateRefused) as err_f5:
            Keeper(
                store_missing_f5,
                clock=lambda: 3000.0,
                notify=notified_f5.append,
                halt_lock_path=tmp_path / "no-halt.lock",
                launch_unit=lambda _c: None,
                exts=_empty_exts(),
                catalog=_CATALOG,
            ).run(passes=0, sleep=lambda _s: None)
        assert err_f5.value.code == "required_piece_missing:F5"
        assert notified_f5 == []
    finally:
        store_missing_f5.close()

    # Missing supervision schema read failure propagates BEFORE READY (no healthy empty fallback!).
    store_no_sup = Store.open(tmp_path / "no_sup" / "engine.sqlite3", create=True)
    state_schema.ensure(store_no_sup)
    try:
        notified_sup: list[str] = []
        with pytest.raises(Exception):
            Keeper(
                store_no_sup,
                clock=lambda: 3000.0,
                notify=notified_sup.append,
                halt_lock_path=tmp_path / "no-halt.lock",
                launch_unit=lambda _c: None,
                catalog=_CATALOG,
            ).run(passes=0, sleep=lambda _s: None)
        assert notified_sup == []
    finally:
        store_no_sup.close()


