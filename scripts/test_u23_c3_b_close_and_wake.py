"""Units 2+3 Chain 3 Chunk b r1 tests proving WO-2, WO-4, WO-5, and WO-6 ([ap:12AOJ4]).

Strict live-data isolation: private pytest tmp_path SQLite stores only; zero live store,
host, OpenCode, ~/.claude*, ~/.gemini*, or live Workflowy touches.
"""
from __future__ import annotations

import ctypes
import hashlib
import json
import os
from pathlib import Path
import struct
import sys
import threading
import time
from typing import Any

import pytest

SCRIPTS = Path(__file__).resolve().parent
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import oc_backend
import oc_client
import oc_handoff
import oc_pause
import oc_room
import oc_seal
import oc_view_run
from engine import identity, prog as engine_prog
from engine.alloc.store import Allocator
from engine.desk import schema as desk_schema
from engine.dev_roots import schema as dev_roots_schema
from engine.login import schema as login_schema
from engine.operations import schema as operations_schema
from engine.prog.boom import Boom
from engine.purge import schema as purge_schema
from engine.room import BoomRunNotFoundError, Room, RoomWatchError, _IN_Q_OVERFLOW, _INOTIFY_EVENT_HDR
from engine.state import messages as state_messages, process as state_process, schema as state_schema
from engine.store import Store, StoreError
from engine.supervision import schema as supervision_schema


_CATALOG = {
    "models": {
        "anthropic/claude-opus-5-5": {"family": "claude"},
        "openai/gpt-6.1-sol": {"family": "openai"},
        "deepseek/deepseek-4.1": {"family": "deepseek"},
        "antigravity/gemini-4-neon": {"family": "gemini"},
    },
    "rules": {
        "no_chinese": ["deepseek", "qwen", "glm"],
    },
}


def _open_full_store(db_path: Path) -> Store:
    """Open a private file-backed Store with every schema needed by real config/field_ownership.toml fillers."""
    store = Store.open(db_path, create=True)
    state_schema.ensure(store)
    purge_schema.ensure(store)
    supervision_schema.ensure(store)
    login_schema.ensure(store)
    operations_schema.ensure(store)
    dev_roots_schema.ensure(store)
    desk_schema.ensure(store)
    engine_prog.ensure(store)
    Allocator(store)
    return store


def _seed_program(
    store: Store,
    pid: str,
    *,
    kind: str = "full",
    lifecycle: str = "open",
    exclusions_json: str = "[]",
    started_by: str = "ses_mgr",
) -> None:
    with store.write("state") as tx:
        tx.execute(
            """INSERT INTO programs (id, kind, title, lifecycle, excluded_families, started_at, started_by)
               VALUES (?, ?, 'Chunk B Prog', ?, ?, 100.0, ?)""",
            (pid, kind, lifecycle, exclusions_json, started_by),
        )


def _seed_session(
    store: Store,
    sid: str,
    *,
    engine: str = "opencode",
    role: str = "worker",
    program: str | None = "[ap:CHKB01]",
    program_kind: str = "program",
    seat: str | None = None,
    holds_seat: int = 0,
    seat_number: int | None = None,
    generation: int | None = 1,
    pid: int | None = None,
    pid_start: str | None = None,
    boot_id: str | None = None,
    binding_secret: str | None = None,
    covered_seq: int = 0,
    live_state: str = "running",
    stop_act_generation: int | None = None,
    purged: bool = False,
    model: str | None = None,
    requested_model: str | None = None,
    run_dir: str | None = None,
    cwd: str | None = None,
    effort: str | None = None,
) -> dict[str, str]:
    binding_sha = (
        hashlib.sha256(binding_secret.encode("utf-8")).hexdigest()
        if binding_secret is not None
        else None
    )
    if engine in ("claude", "antigravity"):
        if boot_id is None:
            boot_id = "boot-test"
        if run_dir is None:
            run_dir = f"/tmp/run-{sid}"
        if cwd is None:
            cwd = "/tmp"
        if effort is None:
            effort = "high"
        if binding_sha is None:
            binding_secret = f"secret-{sid}"
            binding_sha = hashlib.sha256(binding_secret.encode("utf-8")).hexdigest()
    if stop_act_generation is None and live_state == "stopped" and engine != "opencode":
        stop_act_generation = generation
    with store.write("state") as tx:
        tx.execute(
            """INSERT INTO sessions (
                id, engine, program, program_kind, socket, parent, role,
                model, requested_model, generation, pid, pid_start, boot_id, binding_sha256,
                seat, seat_number, holds_seat, covered_seq, started_at,
                live_state, last_activity_at, stop_act_generation,
                run_dir, cwd, effort, close_on_done
            ) VALUES (?, ?, ?, ?, '[ap:SCK001]', NULL, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 100.0, ?, 100.0, ?, ?, ?, ?, 0)""",
            (
                sid,
                engine,
                program,
                program_kind,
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
                covered_seq,
                live_state,
                stop_act_generation,
                run_dir,
                cwd,
                effort,
            ),
        )
    if purged:
        with store.write("purge") as tx:
            tx.execute(
                """INSERT INTO purges (target, engine, state, members_json, ended_at, why)
                   VALUES (?, ?, 'purged', '[]', '2026-12-20T00:00:00Z', 'test_purged')""",
                (sid, engine),
            )
    if engine == "claude":
        assert binding_secret is not None
        return {
            "CC_CONTEXT_EXECUTION_ID": sid,
            "CC_CONTEXT_GENERATION": str(generation or 1),
            "CC_CONTEXT_BINDING": binding_secret,
        }
    if engine == "antigravity":
        assert binding_secret is not None
        return {
            "AGY_CONTEXT_EXECUTION_ID": sid,
            "AGY_CONTEXT_GENERATION": str(generation or 1),
            "AGY_CONTEXT_BINDING": binding_secret,
        }
    return {"OPENCODE_SESSION_ID": sid}


def _live_witness() -> dict[str, Any]:
    w = state_process.capture_witness(os.getpid())
    assert w is not None
    return w


def _fake_wf_factory(calls: list[tuple[str, str, dict[str, Any]]], *, ap_id: str = "[ap:SEAL77]"):
    class _WF:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *args: Any):
            return False

        async def call(self, family: str, verb: str, params: dict[str, Any]) -> str:
            calls.append((family, verb, dict(params)))
            if (family, verb) == ("anchor", "point.capture"):
                return json.dumps({"success": True, "detail": {"ap_id": ap_id}})
            return json.dumps({"success": True})

    return _WF


# ==============================================================================
# WO-2 · Room.await_boom_runs & BoomRunNotFoundError on real Store + Room + Boom
# ==============================================================================


def test_wo2_await_boom_runs_real_store_terminal_wake_no_lock_held_and_overflow(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Real Store+Room+Boom: immediate terminal return, wake on boom.wake with zero Store lock held, and IN_Q_OVERFLOW re-read."""
    assert hasattr(Room, "await_boom_runs")

    # 1. In-memory store fails closed with RoomWatchError.
    mem = Store.memory()
    try:
        state_schema.ensure(mem)
        Boom.ensure(mem)
        with pytest.raises(RoomWatchError, match="file-backed"):
            Room.over(mem).await_boom_runs(["r1"])
    finally:
        mem.close()

    # 2. Missing prog_boom_runs table surfaces StoreError (unknown_coverage), never silent success.
    bare_db = tmp_path / "bare" / "engine.sqlite3"
    with Store.open(bare_db, create=True) as bare_store:
        state_schema.ensure(bare_store)
        with pytest.raises(StoreError, match="unknown_coverage"):
            Room.over(bare_store).await_boom_runs(["r1"])

    db_path = tmp_path / "wo2_boom" / "engine.sqlite3"
    with _open_full_store(db_path) as store:
        boom = Boom(store)
        boom.register_program("prog-u1", "[ap:BM0001]")
        witness = _live_witness()
        room = Room.over(store)

        # Validation refusals.
        with pytest.raises(ValueError, match="invalid_argument"):
            room.await_boom_runs([])
        with pytest.raises(ValueError, match="invalid_argument"):
            room.await_boom_runs("not-a-list")  # type: ignore[arg-type]
        with pytest.raises(ValueError, match="invalid_argument"):
            room.await_boom_runs(["  "])

        # Seed three runs: one already terminal, two non-terminal.
        r_done = boom.enqueue_run(
            program_uuid="prog-u1", program="[ap:BM0001]", account_key="done",
            is_standing=True, mode="summary", kind="full",
            config_model="anthropic/claude-opus-5-5", config_effort="high", config_policy="standard",
        )["run"]["run_id"]
        boom.cancel_run(r_done, reason="pre_terminal")

        r_fail = boom.enqueue_run(
            program_uuid="prog-u1", program="[ap:BM0001]", account_key="fail",
            is_standing=False, mode="tools", kind="full",
            config_model="anthropic/claude-opus-5-5", config_effort="high", config_policy="standard",
        )["run"]["run_id"]
        assert boom.claim_run(r_fail, witness)["status"] == "claimed"

        r_ready = boom.enqueue_run(
            program_uuid="prog-u1", program="[ap:BM0001]", account_key="ready",
            is_standing=False, mode="summary", kind="full",
            config_model="anthropic/claude-opus-5-5", config_effort="high", config_policy="standard",
        )["run"]["run_id"]
        assert boom.claim_run(r_ready, witness)["status"] == "claimed"

        # Immediate return on already-terminal run without blocking or sleeping.
        monkeypatch.setattr(time, "sleep", lambda *_a, **_k: pytest.fail("await_boom_runs must never sleep"))
        imm = room.await_boom_runs([r_done, r_done])
        assert list(imm.keys()) == [r_done]
        assert imm[r_done]["state"] == "cancelled"

        # Missing run id(s) fail loudly with BoomRunNotFoundError naming every missing id.
        with pytest.raises(BoomRunNotFoundError) as missing_exc:
            room.await_boom_runs([r_done, "missing-a", "missing-b"])
        assert "missing-a" in str(missing_exc.value)
        assert "missing-b" in str(missing_exc.value)

        # Wake on boom.wake while proving: (1) store._lock is NOT held during os.read, (2) IN_Q_OVERFLOW re-reads.
        real_read = os.read
        lock_free_while_blocking: list[bool] = []
        entered_block = threading.Event()
        read_calls = {"count": 0}

        def _hooked_read(fd: int, n: int) -> bytes:
            read_calls["count"] += 1
            # Store lock must NOT be held while blocking in os.read (U9K-1).
            acquired = store._lock.acquire(blocking=False)
            if acquired:
                store._lock.release()
            lock_free_while_blocking.append(acquired)
            if read_calls["count"] == 1:
                # First wake simulates kernel IN_Q_OVERFLOW -> triggers a full re-read pass cleanly.
                return _INOTIFY_EVENT_HDR.pack(-1, _IN_Q_OVERFLOW, 0, 0)
            entered_block.set()
            return real_read(fd, n)

        monkeypatch.setattr(os, "read", _hooked_read)

        thread_errors: list[BaseException] = []

        def _commit_terminal() -> None:
            try:
                assert entered_block.wait(timeout=5.0)
                res_f = boom.fail_run(
                    r_fail,
                    owner_witness=witness,
                    failed_stage="writer",
                    error_code="simulated",
                    error_detail="failed cleanly",
                )
                assert res_f["applied"] is True
                res_r = boom.finish_no_generation(r_ready, owner_witness=witness, reason="ok")
                assert res_r["applied"] is True
            except BaseException as exc:  # noqa: BLE001 — wake blocked test thread loudly on fixture bug
                thread_errors.append(exc)
                (db_path.parent / "boom.wake").unlink(missing_ok=True)

        t = threading.Thread(target=_commit_terminal, daemon=True)
        t.start()
        out = oc_view_run.await_boom_runs([("prog-u1", r_fail), ("prog-u1", r_ready)], room=room)
        t.join(timeout=5.0)
        assert not thread_errors, thread_errors
        assert not t.is_alive()
        assert list(out.keys()) == [r_fail, r_ready]
        assert out[r_fail]["state"] == "failed"
        assert out[r_ready]["state"] == "ready"
        assert read_calls["count"] >= 2
        assert lock_free_while_blocking and all(lock_free_while_blocking)


def test_wo2_await_boom_runs_raises_room_watch_error_on_doorbell_delete(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Deleting boom.wake while Room.await_boom_runs blocks closes the watch fd and raises RoomWatchError."""
    db_path = tmp_path / "wo2_del" / "engine.sqlite3"
    with _open_full_store(db_path) as store:
        boom = Boom(store)
        boom.register_program("prog-d", "[ap:BMDEL1]")
        rid = boom.enqueue_run(
            program_uuid="prog-d", program="[ap:BMDEL1]", account_key="summary",
            is_standing=True, mode="summary", kind="full",
            config_model="anthropic/claude-opus-5-5", config_effort="high", config_policy="standard",
        )["run"]["run_id"]
        room = Room.over(store)

        real_read = os.read
        blocked = threading.Event()

        def _signal_block(fd: int, n: int) -> bytes:
            blocked.set()
            return real_read(fd, n)

        monkeypatch.setattr(os, "read", _signal_block)

        def _delete_doorbell() -> None:
            assert blocked.wait(timeout=5.0)
            (db_path.parent / "boom.wake").unlink()

        t = threading.Thread(target=_delete_doorbell, daemon=True)
        t.start()
        with pytest.raises(RoomWatchError, match="deleted, moved, or unwatched"):
            room.await_boom_runs([rid])
        t.join(timeout=5.0)
        assert not t.is_alive()


# ==============================================================================
# WO-4 · oc_room seal -> oc_seal.seal, close -> full I-8, pause -> oc_pause.act
# ==============================================================================


def test_wo4_room_seal_delegates_to_oc_seal_stops_all_engines_and_refuses_rerun(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """oc.sh room seal delegates to oc_seal.seal, stops Claude/Neon/OpenCode sessions, and refuses already_sealed on rerun."""
    db_path = tmp_path / "wo4_seal" / "engine.sqlite3"
    prog = "[ap:SEAL44]"
    with _open_full_store(db_path) as store:
        _seed_program(store, prog, lifecycle="open")
        mgr_env = _seed_session(
            store, "ses_mgr_seal", engine="opencode", role="manager",
            program=None, program_kind="freestanding", seat="role:primary", holds_seat=1, seat_number=1,
        )
        _seed_session(store, "ses_oc_w", engine="opencode", role="worker", program=prog, generation=1)
        _seed_session(store, "cc-cl-w", engine="claude", role="worker", program=prog, generation=2)
        _seed_session(store, "agy-ne-w", engine="antigravity", role="worker", program=prog, generation=3)

    oc_stops: list[str] = []
    host_calls: list[tuple[str, dict[str, Any]]] = []
    wf_calls: list[tuple[str, str, dict[str, Any]]] = []

    class _FakeHost:
        def call(self, method: str, **params: Any) -> dict[str, Any]:
            host_calls.append((method, dict(params)))
            return {"status": "orphans_ended", "code": None, "pids": [], "detail": "stopped"}

    monkeypatch.setattr(oc_client, "oc_interrupt", lambda sid: (oc_stops.append(sid) or (200, "ok")))
    monkeypatch.setattr(oc_backend, "connect", lambda **kw: _FakeHost())

    seal_spy: list[str] = []
    real_seal = oc_seal.seal

    async def _wrapped_seal(*args: Any, **kwargs: Any) -> dict[str, Any]:
        seal_spy.append(str(kwargs.get("program")))
        return await real_seal(*args, **kwargs)

    monkeypatch.setattr(oc_seal, "seal", _wrapped_seal)

    rc = oc_room.main(
        ["seal", prog, "--db", str(db_path), "--json"],
        env=mgr_env,
        wf_factory=_fake_wf_factory(wf_calls, ap_id="[ap:SEAL88]"),
    )
    out = json.loads(capsys.readouterr().out)
    assert rc == 0
    assert out["ok"] is True
    assert seal_spy == [prog]
    assert out["data"]["sealed"] is True
    assert out["data"]["seal_ap"] == "[ap:SEAL88]"
    assert oc_stops == ["ses_oc_w"]
    with _open_full_store(db_path) as store:
        receipts = {
            sid: Room.over(store).stop_receipts(sid)["items"][0] for sid in ("cc-cl-w", "agy-ne-w")
        }
    assert ("close_session", {
        "session_id": "cc-cl-w", "generation": 2, "stop_id": receipts["cc-cl-w"]["stop_id"],
    }) in host_calls
    assert ("antigravity", {
        "operation": "close", "session_id": "agy-ne-w", "generation": 3, "stop_id": receipts["agy-ne-w"]["stop_id"],
    }) in host_calls
    assert any((f, v) == ("anchor", "point.capture") for f, v, _p in wf_calls)

    # Second seal refuses already_sealed with recovery cohort details.
    rc2 = oc_room.main(
        ["seal", prog, "--db", str(db_path), "--json"],
        env=mgr_env,
        wf_factory=_fake_wf_factory(wf_calls, ap_id="[ap:SEAL89]"),
    )
    out2 = json.loads(capsys.readouterr().out)
    assert rc2 != 0
    assert out2["ok"] is False
    assert out2["error"]["code"] == "already_sealed"
    # Lifecycle §2.2 and §8.2, M-26864: seal reports its stopped-session cohort.
    assert "stopped_sessions_not_gone" in (out2.get("data") or {})


def test_wo4_room_close_runs_full_i8_wait_for_no_passing_and_engine_stop(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """oc.sh room close commits close_write_modules() + X6, waits for passing messages, then stops the engine."""
    db_path = tmp_path / "wo4_close" / "engine.sqlite3"
    prog = "[ap:CLS001]"
    with _open_full_store(db_path) as store:
        _seed_program(store, prog)
        mgr_env = _seed_session(
            store, "ses_mgr_cls", engine="opencode", role="manager",
            program=None, program_kind="freestanding", seat="role:primary", holds_seat=1, seat_number=1,
        )
        _seed_session(store, "cc-target", engine="claude", role="worker", program=prog, generation=4)
        with store.write("state") as tx:
            msg, _ = state_messages.insert_message(
                tx, key="cls-pass-1", kind="steer", sender="ses_mgr_cls", to="cc-target",
                body="work", delivery="steer",
            )
            tx.execute(
                "UPDATE messages SET state = 'passing', passed_to = 'cc-target' WHERE id = ?",
                (msg["id"],),
            )
            passing_mid = msg["id"]

    order: list[str] = []
    stop_calls: list[tuple[str, dict[str, Any]]] = []

    class _FakeHost:
        def call(self, method: str, **params: Any) -> dict[str, Any]:
            order.append(f"host:{method}")
            stop_calls.append((method, dict(params)))
            return {"status": "already_absent", "code": None, "pids": [], "detail": "gone"}

    monkeypatch.setattr(oc_backend, "connect", lambda **kw: _FakeHost())

    # Settle the passing message from a separate Store handle once wait_for_no_passing enters watch.
    from engine.state import sessions as state_sessions

    real_wait = state_sessions.wait_for_no_passing

    def _observed_wait(store_arg: Store, *, session: str, **kw: Any) -> None:
        order.append("wait_start")
        # The act-stop mark must already be durably committed before wait_for_no_passing (no purge-pending row).
        row_data = Room.over(store_arg).session(session, live=False)["data"]
        assert row_data["live_state"] == "stopped"
        assert row_data["ended_by_act"] is True
        assert row_data["stop_act_generation"] == 4
        assert not store_arg.read("SELECT target, state FROM purges WHERE target = ?", (session,))

        def _settle() -> None:
            with Store.open(db_path, create=False) as s2:
                with s2.write("state") as tx:
                    tx.execute("UPDATE messages SET state = 'passed', passed_seq = 1 WHERE id = ?", (passing_mid,))
            order.append("settled")

        t = threading.Thread(target=_settle, daemon=True)
        t.start()
        real_wait(store_arg, session=session, **kw)
        t.join(timeout=5.0)
        order.append("wait_done")

    monkeypatch.setattr(state_sessions, "wait_for_no_passing", _observed_wait)

    rc = oc_room.main(["close", "cc-target", "--db", str(db_path), "--json"], env=mgr_env)
    out = json.loads(capsys.readouterr().out)
    assert rc == 0
    assert out["ok"] is True
    assert out["data"]["session"] == "cc-target"
    assert out["data"]["engine"] == "claude"
    assert out["data"]["generation"] == 4
    assert out["data"]["changed"] is True
    assert out["data"]["status"] == "stopped"
    assert out["data"]["stop_result"]["status"] == "already_absent"
    presented = oc_room.present(out, "close")
    assert "session:cc-target · stopped · as of " in presented
    assert "close requested" not in presented
    assert order == ["wait_start", "settled", "wait_done", "host:close_session"]
    assert stop_calls == [("close_session", {
        "session_id": "cc-target", "generation": 4, "stop_id": out["data"]["stop_id"],
    })]

    # Text-mode idempotent repeat shows stopped/already_stopped cleanly without retired wording.
    rc2 = oc_room.main(["close", "cc-target", "--db", str(db_path)], env=mgr_env)
    out2_txt = capsys.readouterr().out
    assert rc2 == 0
    assert "session:cc-target · " in out2_txt
    assert "already closed" not in out2_txt
    assert "close requested" not in out2_txt


@pytest.mark.parametrize("engine", ["claude", "antigravity"])
@pytest.mark.parametrize(
    "reply,expected_tokens",
    [
        (
            {"status": "close_stuck", "code": "close_stuck", "pids": [4242], "detail": "1 pid remaining"},
            ("close_stuck", "4242", "1 pid remaining"),
        ),
        (
            {"status": "not_known", "code": "process_not_known", "pids": [], "detail": "witness invalid"},
            ("not_known", "process_not_known", "witness invalid"),
        ),
        (
            {"status": "scope_stop_failed", "code": "scope_kill_refused", "pids": [909], "detail": "unit populated"},
            ("scope_stop_failed", "scope_kill_refused", "909", "unit populated"),
        ),
    ],
)
def test_wo4_room_close_reports_unsettled_stop_files_desk_ask_and_exits_zero(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
    engine: str,
    reply: dict[str, Any],
    expected_tokens: tuple[str, ...],
) -> None:
    """oc.sh room close reports unsettled close_stuck/scope_stop_failed/not_known receipts, files one Desk ask, and exits 0 (§4.1)."""
    db_path = tmp_path / f"wo4_unsettled_{engine}.sqlite3"
    prog = "[ap:CLSF01]"
    sid = "cc-stuck" if engine == "claude" else "agy-stuck"
    with _open_full_store(db_path) as store:
        _seed_program(store, prog)
        mgr_env = _seed_session(
            store, "ses_mgr_f", engine="opencode", role="manager",
            program=None, program_kind="freestanding", seat="role:primary", holds_seat=1, seat_number=1,
        )
        _seed_session(store, sid, engine=engine, role="worker", program=prog, generation=2)

    class _UnsettledHost:
        def call(self, method: str, **params: Any) -> dict[str, Any]:
            return dict(reply)

    monkeypatch.setattr(oc_backend, "connect", lambda **kw: _UnsettledHost())
    rc = oc_room.main(["close", sid, "--db", str(db_path), "--json"], env=mgr_env)
    out = json.loads(capsys.readouterr().out)
    code = reply.get("code")
    suffix = f":{code}" if code and code != reply["status"] else ""
    expected_key = f"lifecycle-unsettled:{sid}:2:stop_{reply['status']}{suffix}"
    assert rc == 0
    assert out["ok"] is True
    assert out["data"]["status"] == "stopped"
    assert out["data"]["stop_result"]["status"] == reply["status"]
    assert out["data"]["desk_item"] == expected_key
    presented = oc_room.present(out, "close")
    assert f"session:{sid} · stopped · unsettled {reply['status']}" in presented
    assert f"desk {expected_key}" in presented
    for token in expected_tokens:
        assert token in presented
    with Store.open(db_path, create=False) as store:
        data = Room.over(store).session(sid, live=False)["data"]
        assert data["live_state"] == "stopped"
        assert data["ended_by_act"] is True
        assert data["stop_act_generation"] == 2
        asks = store.read('SELECT key, kind, sender, "to" FROM messages WHERE "to" = ?', ("role:desk",))
        assert len(asks) == 1
        assert dict(asks[0]) == {
            "key": expected_key,
            "kind": "ask",
            "sender": "ses_mgr_f",
            "to": "role:desk",
        }


def test_wo4_room_close_surfaces_malformed_stop_reply_loudly(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """oc.sh room close still exits non-zero with engine_stop_failed on malformed native replies and files no Desk ask."""
    db_path = tmp_path / "wo4_malformed.sqlite3"
    prog = "[ap:CLSF02]"
    with _open_full_store(db_path) as store:
        _seed_program(store, prog)
        mgr_env = _seed_session(
            store, "ses_mgr_m", engine="opencode", role="manager",
            program=None, program_kind="freestanding", seat="role:primary", holds_seat=1, seat_number=1,
        )
        _seed_session(store, "cc-malformed", engine="claude", role="worker", program=prog, generation=2)

    class _BadHost:
        def call(self, method: str, **params: Any) -> dict[str, Any]:
            return {"status": "unexpected", "code": "weird", "pids": [9], "detail": "bad reply"}

    monkeypatch.setattr(oc_backend, "connect", lambda **kw: _BadHost())
    rc = oc_room.main(["close", "cc-malformed", "--db", str(db_path), "--json"], env=mgr_env)
    out = json.loads(capsys.readouterr().out)
    assert rc != 0
    assert out["ok"] is False
    assert out["error"]["code"] == "engine_stop_failed"
    assert "unexpected" in out["error"]["message"]
    with Store.open(db_path, create=False) as store:
        data = Room.over(store).session("cc-malformed", live=False)["data"]
        assert data["live_state"] == "stopped" and data["ended_by_act"] is True
        assert store.read('SELECT id FROM messages WHERE "to" = ?', ("role:desk",)) == []


def test_wo4_room_pause_and_unpause_delegate_through_oc_pause(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """oc.sh room pause/unpause share Unit 5 oc_pause.act (validation, set_pause, post-commit card sync)."""
    db_path = tmp_path / "wo4_pause" / "engine.sqlite3"
    prog = "[ap:PAUS01]"
    with _open_full_store(db_path) as store:
        _seed_program(store, prog)
        mgr_env = _seed_session(
            store, "ses_mgr_p", engine="opencode", role="manager",
            program=None, program_kind="freestanding", seat="role:primary", holds_seat=1, seat_number=1,
        )

    act_calls: list[bool] = []
    real_act = oc_pause.act

    async def _spy_act(args: Any, reply: Any, **kw: Any) -> int:
        act_calls.append(bool(args.clear))
        return await real_act(args, reply, **kw)

    monkeypatch.setattr(oc_pause, "act", _spy_act)
    wf_calls: list[tuple[str, str, dict[str, Any]]] = []

    # Past --until refused by oc_pause.check_args (exit 2 invalid_argument).
    rc_past = oc_room.main(
        ["pause", prog, "--until", "2000-01-01T00:00:00Z", "--db", str(db_path), "--json"],
        env=mgr_env,
        wf_factory=_fake_wf_factory(wf_calls),
    )
    out_past = json.loads(capsys.readouterr().out)
    assert rc_past == 2
    assert out_past["ok"] is False and out_past["error"]["code"] == "invalid_argument"

    rc_p = oc_room.main(
        ["pause", prog, "--why", "waiting on review", "--ref", "[ap:REF001]", "--db", str(db_path), "--json"],
        env=mgr_env,
        wf_factory=_fake_wf_factory(wf_calls),
    )
    out_p = json.loads(capsys.readouterr().out)
    assert rc_p == 0 and out_p["ok"] is True
    assert out_p["data"]["paused_until"] == "forever"
    assert out_p["data"]["pause_why"] == "waiting on review"
    assert out_p["data"]["pause_ref"] == "[ap:REF001]"

    rc_u = oc_room.main(
        ["unpause", prog, "--db", str(db_path), "--json"],
        env=mgr_env,
        wf_factory=_fake_wf_factory(wf_calls),
    )
    out_u = json.loads(capsys.readouterr().out)
    assert rc_u == 0 and out_u["ok"] is True
    assert out_u["data"]["paused_until"] is None
    assert act_calls == [False, True]


# ==============================================================================
# WO-5 · messages._wake_is_due("covered:M") carry_of, I-9 gone, closed, not known
# ==============================================================================


@pytest.mark.parametrize("engine", ["claude", "antigravity"])
@pytest.mark.parametrize("m1_state", ["waiting", "passed"])
def test_wo5_case_a_dead_gone_worker_makes_covered_ring_due(
    tmp_path: Path,
    engine: str,
    m1_state: str,
) -> None:
    """Case (a): dead (I-9 gone) worker with uncovered passed or waiting M1 makes covered:M1 due."""
    db_path = tmp_path / f"wo5_a_{engine}_{m1_state}.sqlite3"
    prog = "[ap:WO5A01]"
    with _open_full_store(db_path) as store:
        _seed_program(store, prog)
        _seed_session(
            store, "cc-cond", engine="claude", role="conductor",
            program=prog, seat=f"program:{prog}", holds_seat=1, seat_number=1,
        )
        # Mismatched boot_id => real I-9 read_process returns "gone" deterministically.
        _seed_session(
            store, "wk-dead", engine=engine, role="worker", program=prog,
            pid=999999, pid_start="12345", boot_id="00000000-0000-0000-0000-00000000dead",
            covered_seq=0,
        )
        with store.write("state") as tx:
            m1, _ = state_messages.insert_message(
                tx, key="m1-dead", kind="steer", sender="cc-cond", to="wk-dead",
                body="task", delivery="steer",
            )
            if m1_state == "passed":
                tx.execute(
                    "UPDATE messages SET state = 'passed', passed_to = 'wk-dead', passed_seq = 1 WHERE id = ?",
                    (m1["id"],),
                )
            ring, _ = state_messages.insert_message(
                tx, key=f"ring:cc-cond:{m1['id']}", kind="ring", sender="cc-cond",
                to="cc-cond", body="wake", wake=f"covered:{m1['id']}", delivery="steer",
            )
            due_rows = state_messages.due_waiting_messages(tx, ["cc-cond"], now=200.0, limit=1)
            assert [row["id"] for row in due_rows] == [ring["id"]]

        rec = Room.over(store).recovery_work("cc-cond")
        assert rec["ok"] is True
        assert rec["data"]["status"] == "due"
        assert rec["data"]["message_id"] == ring["id"]


@pytest.mark.parametrize("engine,pid,pid_start,boot_id", [
    ("claude", None, None, "boot-1"),
    ("antigravity", None, None, "boot-1"),
    ("opencode", None, None, None),
])
def test_wo5_case_b_not_known_process_holds_covered_ring_false(
    tmp_path: Path,
    engine: str,
    pid: int | None,
    pid_start: str | None,
    boot_id: str | None,
) -> None:
    """Case (b): worker whose process reads 'not known' holds covered:M1 as False."""
    db_path = tmp_path / f"wo5_b_{engine}.sqlite3"
    prog = "[ap:WO5B01]"
    with _open_full_store(db_path) as store:
        _seed_program(store, prog)
        _seed_session(
            store, "cc-cond", engine="claude", role="conductor",
            program=prog, seat=f"program:{prog}", holds_seat=1, seat_number=1,
        )
        _seed_session(
            store, "wk-unk", engine=engine, role="worker", program=prog,
            pid=pid, pid_start=pid_start, boot_id=boot_id, covered_seq=0,
        )
        with store.write("state") as tx:
            m1, _ = state_messages.insert_message(
                tx, key="m1-unk", kind="steer", sender="cc-cond", to="wk-unk",
                body="task", delivery="steer",
            )
            tx.execute(
                "UPDATE messages SET state = 'passed', passed_to = 'wk-unk', passed_seq = 1 WHERE id = ?",
                (m1["id"],),
            )
            state_messages.insert_message(
                tx, key=f"ring:cc-cond:{m1['id']}", kind="ring", sender="cc-cond",
                to="cc-cond", body="wake", wake=f"covered:{m1['id']}", delivery="steer",
            )
            assert state_messages.due_waiting_messages(tx, ["cc-cond"], now=200.0, limit=1) == []

        rec = Room.over(store).recovery_work("cc-cond")
        assert rec["ok"] is True
        assert rec["data"] == {"session": "cc-cond", "status": "none", "message_id": None}


@pytest.mark.parametrize("via_seat", [False, True])
def test_wo5_case_c_act_stopped_holds_and_purged_worker_makes_waiting_covered_ring_due(
    tmp_path: Path, via_seat: bool
) -> None:
    """Case (c): act-stopped worker holds covered:M1 false (§5.3), while purged worker makes it due even while M1 is waiting."""
    db_path = tmp_path / f"wo5_c_{via_seat}.sqlite3"
    prog = "[ap:WO5C01]"
    live = _live_witness()
    with _open_full_store(db_path) as store:
        _seed_program(store, prog)
        _seed_session(
            store, "cc-cond", engine="claude", role="conductor",
            program=prog, seat=f"program:{prog}", holds_seat=1, seat_number=1,
        )
        _seed_session(
            store, "wk-closed", engine="claude", role="worker", program=prog,
            seat="role:desk" if via_seat else None,
            holds_seat=1 if via_seat else 0,
            seat_number=1 if via_seat else None,
            pid=live["pid"], pid_start=str(live["pid_start"]), boot_id=live["boot_id"],
            live_state="stopped",
        )
        with store.write("state") as tx:
            m1, _ = state_messages.insert_message(
                tx, key="m1-closed", kind="steer", sender="cc-cond",
                to="role:desk" if via_seat else "wk-closed",
                body="task", delivery="steer",
            )
            # M1 is still state='waiting' (passed_to IS NULL)!
            if via_seat:
                # insert_message refuses seat-addressed covered:M rings (§5.5); seed waiting ring directly
                # to prove evaluate_wake's held-seat lookup (UNIQUE sessions(seat) WHERE holds_seat = 1).
                ring_id = tx.execute(
                    """INSERT INTO messages (key, kind, sender, "to", body, wake, delivery, state, claims, created_at)
                       VALUES (?, 'ring', 'cc-cond', 'cc-cond', 'wake', ?, 'steer', 'waiting', 0, 150.0)""",
                    (f"ring:cc-cond:{m1['id']}", f"covered:{m1['id']}"),
                ).lastrowid
            else:
                ring, _ = state_messages.insert_message(
                    tx, key=f"ring:cc-cond:{m1['id']}", kind="ring", sender="cc-cond",
                    to="cc-cond", body="wake", wake=f"covered:{m1['id']}", delivery="steer",
                )
                ring_id = ring["id"]
            # Act-stopped target still owes M1 and wakes to take it -> covered:M1 holds false.
            assert state_messages.due_waiting_messages(tx, ["cc-cond"], now=200.0, limit=1) == []

        rec_stopped = Room.over(store).recovery_work("cc-cond")
        assert rec_stopped["ok"] is True
        assert rec_stopped["data"] == {"session": "cc-cond", "status": "none", "message_id": None}

        # Once the worker is purged, covered:M1 fires deleted immediately even while M1 is waiting.
        with store.write("purge") as ptx:
            ptx.execute(
                """INSERT INTO purges (target, engine, state, members_json, ended_at, why)
                   VALUES ('wk-closed', 'claude', 'purged', '[]', '2026-12-20T00:00:00Z', 'test_purged')"""
            )
        with store.write("state") as tx:
            assert [row["id"] for row in state_messages.due_waiting_messages(tx, ["cc-cond"], now=200.0, limit=1)] == [ring_id]

        rec = Room.over(store).recovery_work("cc-cond")
        assert rec["ok"] is True
        assert rec["data"]["status"] == "due"
        assert rec["data"]["message_id"] == ring_id


def test_wo5_case_d_carried_m1_holds_false_until_carry_covered_returned_closed_or_gone(tmp_path: Path) -> None:
    """Case (d): M1 passed on gen 1 (passed_seq=1), carried as waiting C1, gen 2 covers later steer (covered_seq=2) -> stays False until C1 settles."""
    db_path = tmp_path / "wo5_d.sqlite3"
    prog = "[ap:WO5D01]"
    live = _live_witness()
    with _open_full_store(db_path) as store:
        _seed_program(store, prog)
        _seed_session(
            store, "cc-cond", engine="claude", role="conductor",
            program=prog, seat=f"program:{prog}", holds_seat=1, seat_number=1,
        )
        _seed_session(
            store, "wk-carry", engine="claude", role="worker", program=prog,
            generation=2,
            pid=live["pid"], pid_start=str(live["pid_start"]), boot_id=live["boot_id"],
            covered_seq=2,  # Covered a later gen-2 steer (passed_seq=2) AFTER M1's gen-1 passed_seq=1!
        )
        with store.write("state") as tx:
            m1, _ = state_messages.insert_message(
                tx, key="m1-root", kind="steer", sender="cc-cond", to="wk-carry",
                body="gen-1 work", delivery="steer",
            )
            tx.execute(
                "UPDATE messages SET state = 'passed', passed_to = 'wk-carry', passed_seq = 1, generation = 1 WHERE id = ?",
                (m1["id"],),
            )
            carry_res = state_messages.carry(tx, m1["id"])
            assert carry_res is not None
            c1, created = carry_res
            assert created is True and c1["carry_of"] == m1["id"] and c1["state"] == "waiting"

            ring, _ = state_messages.insert_message(
                tx, key=f"ring:cc-cond:{m1['id']}", kind="ring", sender="cc-cond",
                to="cc-cond", body="wake", wake=f"covered:{m1['id']}", delivery="steer",
            )
            # Must stay False even though covered_seq (2) >= M1.passed_seq (1) because newest carry C1 is still waiting!
            assert state_messages.due_waiting_messages(tx, ["cc-cond"], now=200.0, limit=1) == []

        rec_wait = Room.over(store).recovery_work("cc-cond")
        assert rec_wait["ok"] is True and rec_wait["data"]["status"] == "none"

        # Passing C1 at passed_seq=3 while covered_seq=2 still stays False.
        with store.write("state") as tx:
            tx.execute(
                "UPDATE messages SET state = 'passed', passed_to = 'wk-carry', passed_seq = 3, generation = 2 WHERE id = ?",
                (c1["id"],),
            )
            assert state_messages.due_waiting_messages(tx, ["cc-cond"], now=200.0, limit=1) == []

        # Once C1 itself is covered (covered_seq=3 >= 3), ring becomes due!
        with store.write("state") as tx:
            tx.execute("UPDATE sessions SET covered_seq = 3 WHERE id = 'wk-carry'")
            assert [row["id"] for row in state_messages.due_waiting_messages(tx, ["cc-cond"], now=200.0, limit=1)] == [ring["id"]]
        assert Room.over(store).recovery_work("cc-cond")["data"]["message_id"] == ring["id"]

        # Reset covered_seq back to 2 and mark C1 returned -> also makes ring due!
        with store.write("state") as tx:
            tx.execute("UPDATE sessions SET covered_seq = 2 WHERE id = 'wk-carry'")
            tx.execute("UPDATE messages SET state = 'returned', returned_why = 'dropped' WHERE id = ?", (c1["id"],))
            assert [row["id"] for row in state_messages.due_waiting_messages(tx, ["cc-cond"], now=200.0, limit=1)] == [ring["id"]]
        assert Room.over(store).recovery_work("cc-cond")["data"]["message_id"] == ring["id"]


# ==============================================================================
# WO-6 · oc_handoff._close_successor_on_failure with real repo X22 fillers
# ==============================================================================


def test_wo6_close_successor_on_failure_real_store_repo_x22_fillers(tmp_path: Path) -> None:
    """WO-6 direct + end-to-end contended handoff against real repo config/field_ownership.toml X22 fillers."""
    # Verify real repo config/field_ownership.toml is active with F5 on X22 and no X6 fillers (§5.5).
    exts = identity.load_extension_fillers()
    x22_pieces = {piece for piece, _hook in exts.hooks_for("X22")}
    assert "F5" in x22_pieces
    assert list(exts.hooks_for("X6")) == []

    db_path = tmp_path / "wo6_handoff" / "engine.sqlite3"
    prog = "[ap:HND601]"
    live = _live_witness()
    with _open_full_store(db_path) as store:
        _seed_program(store, prog, exclusions_json='["rule:no_chinese"]')
        out_env = _seed_session(
            store, "cc-out", engine="claude", role="conductor", program=prog,
            seat=f"program:{prog}", holds_seat=1, seat_number=1, generation=1,
            pid=live["pid"], pid_start=str(live["pid_start"]), boot_id=live["boot_id"],
            model="anthropic/claude-opus-5-5", requested_model="anthropic/claude-opus-5-5",
        )
        # Seed covered input M1 for outgoing stop.
        with store.write("state") as tx:
            m1, _ = state_messages.insert_message(
                tx, key="hnd-m1", kind="steer", sender="engine", to="cc-out",
                body="first input", delivery="steer",
            )
            tx.execute(
                "UPDATE messages SET state = 'passed', passed_to = 'cc-out', passed_seq = 1 WHERE id = ?",
                (m1["id"],),
            )

        # Part A: direct _close_successor_on_failure on a Claude successor with integer generation=3.
        _seed_session(
            store, "cc-succ-direct", engine="claude", role="conductor", program=prog,
            seat=f"program:{prog}", holds_seat=0, generation=3,
            pid=live["pid"], pid_start=str(live["pid_start"]), boot_id=live["boot_id"],
            model="anthropic/claude-opus-5-5", requested_model="anthropic/claude-opus-5-5",
        )
        direct_stops: list[tuple[str, dict[str, Any]]] = []

        class _DirectHost:
            def call(self, method: str, **params: Any) -> dict[str, Any]:
                direct_stops.append((method, dict(params)))
                return {"status": "already_absent"}

        res = oc_handoff._close_successor_on_failure(
            store,
            successor_id="cc-succ-direct",
            successor_engine="claude",
            caller_id="cc-out",
            env=out_env,
            host=_DirectHost(),
        )
        assert res == {"closed_row": True, "close_error": None}
        succ_row = Room.over(store).session("cc-succ-direct", live=False)["data"]
        assert succ_row["live_state"] == "stopped"
        assert succ_row["ended_by_act"] is True
        assert succ_row["stop_act_generation"] == 3
        purge_rows = store.read("SELECT target, state FROM purges WHERE target = ?", ("cc-succ-direct",))
        assert purge_rows == []
        assert direct_stops == [("close_session", {
            "session_id": "cc-succ-direct", "generation": 3,
            "stop_id": Room.over(store).stop_receipts("cc-succ-direct")["items"][0]["stop_id"],
        })]

        # Part B: end-to-end contended execute_handoff (seat holder flips before Step 4 -> holder_changed -> _close_successor_on_failure).
        contend_stops: list[tuple[str, dict[str, Any]]] = []

        class _ContendedHost:
            def call(self, method: str, **params: Any) -> dict[str, Any]:
                if method == "launch":
                    _seed_session(
                        store, "cc-succ-contended", engine="claude", role="conductor", program=prog,
                        seat=f"program:{prog}", holds_seat=0, generation=2,
                        pid=live["pid"], pid_start=str(live["pid_start"]), boot_id=live["boot_id"],
                        model="anthropic/claude-opus-5-5", requested_model="anthropic/claude-opus-5-5",
                    )
                    # Simulate a concurrent handoff winning the seat right before Step 4's sessions.seat!
                    _seed_session(
                        store, "cc-winner", engine="claude", role="conductor", program=prog,
                        seat=f"program:{prog}", holds_seat=0, generation=1,
                        pid=live["pid"], pid_start=str(live["pid_start"]), boot_id=live["boot_id"],
                    )
                    with store.write("state") as tx:
                        tx.execute("UPDATE sessions SET holds_seat = 0 WHERE id = 'cc-out'")
                        tx.execute("UPDATE sessions SET holds_seat = 1, seat_number = 2 WHERE id = 'cc-winner'")
                    return {
                        "execution_id": "cc-succ-contended",
                        "generation": 2,
                        "model": "anthropic/claude-opus-5-5",
                        "route_supported": True,
                    }
                contend_stops.append((method, dict(params)))
                return {"status": "already_absent"}

        with pytest.raises(oc_backend.SeatError) as handoff_exc:
            oc_handoff.execute_handoff(
                program=prog,
                covers=m1["id"],
                model="anthropic/claude-opus-5-5",
                variant="high",
                no_wait=True,
                store=store,
                room=Room.over(store),
                host=_ContendedHost(),
                catalog=_CATALOG,
                env=out_env,
            )
        # Step 4 failed with true domain refusal holder_changed (never missing_store_module!).
        assert handoff_exc.value.code == "holder_changed"
        # _close_successor_on_failure stopped cc-succ-contended with X22 (zero purge row) AND passed integer generation=2!
        cont_row = Room.over(store).session("cc-succ-contended", live=False)["data"]
        assert cont_row["live_state"] == "stopped"
        assert cont_row["ended_by_act"] is True
        assert cont_row["stop_act_generation"] == 2
        cont_purges = store.read("SELECT target, state FROM purges WHERE target = ?", ("cc-succ-contended",))
        assert cont_purges == []
        assert contend_stops == [("close_session", {
            "session_id": "cc-succ-contended", "generation": 2,
            "stop_id": Room.over(store).stop_receipts("cc-succ-contended")["items"][0]["stop_id"],
        })]
