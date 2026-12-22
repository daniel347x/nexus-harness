"""Fail-first real-owner proofs for [ap:DDYLG4] Spec · rev 3 (LOCK [ap:GJKLY3], re-veto [ap:E8ESBC]).

Proves P1–P4 over real Store, Room, Mail, MailWorker (pass_one), state.messages (resolve_not_known),
claude_headless.host (NativeSession.send), engine.login.fillers, oc_engage, and oc_engine:
  P1: RESEARCH.explain delivers a second input cleanly on g1 (zero 5s oc-pass spin, resolve_not_known admits),
      while F1 X1 keeps RESEARCH.explain subscription-only (refuses extra-usage-only start & unknown-quota follow-up).
  P2: Deletion test & protection preservation: F1 X3 and X15 deleted from registry and code, X4(phase='send')
      deleted from fillers.py and host.py pre_write_guard, X4(phase='initialize'), Neon generation_held_neon_not_known,
      HELD_TO_SUBSCRIPTION_ROOM_ROWS (for X1), and manager/manager_fork/note_writer subscription rules all stay intact.
  P3: oc_engage reads worker Room.recipient_disposition(sid, delivery='steer', live=False) and marks non-deliverable
      workers (flood-held, purged) askable=False while propagating non-not_found Room errors.
  P4: oc_engine._main(['pass-one', ...]) non-JSON journal line includes reason/refused_why/returned_why and detail.
"""
from __future__ import annotations

import asyncio
import hashlib
import json
from pathlib import Path
import sys
import types
from typing import Any

import pytest

SCRIPTS = Path(__file__).resolve().parent
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import oc_engage  # noqa: E402
import oc_engine  # noqa: E402
from claude_headless import accounts, host as host_mod  # noqa: E402
from engine import identity  # noqa: E402
from engine.login import fillers as login_fillers  # noqa: E402
from engine.msg import worker as msg_worker  # noqa: E402
from engine.msg.store import Mail  # noqa: E402
from engine.room import Room  # noqa: E402
from engine.state import (  # noqa: E402
    StateRefused,
    cutover,
    messages as state_messages,
    process as state_process,
    resume_write_modules,
    sessions as state_sessions,
    start_write_modules,
)
from engine.store import Store  # noqa: E402


EMAIL_A = "Dan.Alpha@Example.COM"
ID_A = accounts.email_identity(EMAIL_A)
SCOPE_A = "acct-aaaa-1111/org-aaaa-9999"


def _write_cfg(tmp_path: Path, **overrides: Any) -> Path:
    cfg = tmp_path / ".oc_config.json"
    data: dict[str, Any] = {
        "claude_max_seats": 50,
        "claude_quota_seven_day": 0.97,
        "max_live_manager_forks": 12,
        "fork_context_limit": 0.65,
        "claude_login_warn_lead_s": 86400,
        "claude_signin_reminder_days": 7,
    }
    data.update(overrides)
    cfg.write_text(json.dumps(data), encoding="utf-8")
    return cfg


def _ok_preflight(
    cfg: Path,
    *,
    seven_day: float = 25.0,
    extra_enabled: bool = False,
    profile_ok: bool = True,
    observed_scope: str | None = SCOPE_A,
    usage: dict[str, Any] | None = None,
) -> dict[str, Any]:
    return {
        "config_path": str(cfg),
        "label": "personal",
        "login": ID_A,
        "login_dir": "default",
        "login_scope": SCOPE_A,
        "engine_auth": {
            "loggedIn": True,
            "authMethod": "claude.ai",
            "apiProvider": "firstParty",
            "email": EMAIL_A,
            "accountId": "acct-id",
            "subscriptionType": "max",
            "loginExpiresAt": "2026-12-20T00:00:00Z",
        },
        "profile_ok": profile_ok,
        "observed_scope": observed_scope,
        "usage": (
            {
                "seven_day": {"utilization": seven_day},
                "five_hour": {"utilization": 10.0},
                "extra_usage": {"is_enabled": extra_enabled, "monthly_limit": 10000, "used_credits": 100},
            }
            if usage is None and profile_ok
            else usage
        ),
    }


def _open_store(tmp_path: Path, name: str = "engine.sqlite3") -> Store:
    store = Store.open(tmp_path / name, create=True)
    for _schema_name, ensure_fn in cutover.KEPT_SCHEMA_ENSURERS:
        ensure_fn(store)
    return store


def _base_core_row(
    sid: str,
    *,
    engine: str = "claude",
    role: str = "worker",
    program: str | None = None,
    seat: str | None = None,
    boot_id: str = "boot-f1-rev3",
) -> dict[str, Any]:
    return {
        "id": sid,
        "engine": engine,
        "role": role,
        "program": program,
        "program_kind": "program" if program is not None else "freestanding",
        "seat": seat,
        "requested_model": "anthropic/claude-opus-5-5" if engine == "claude" else "antigravity/gemini-4-neon",
        "generation": 1,
        "boot_id": boot_id,
        "binding_sha256": hashlib.sha256(f"bind-{sid}".encode("utf-8")).hexdigest(),
        "run_dir": f"/tmp/run/{sid}",
        "cwd": f"/tmp/run/{sid}",
        "effort": "high",
        "started_at": 1000.0,
        "close_on_done": 0,
    }


def _setup_fake_proc(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    *,
    alive_pids: tuple[tuple[int, int], ...] = ((4242, 100),),
    boot_id: str = "boot-f1-rev3",
) -> str:
    fake_proc = tmp_path / "proc"
    fake_proc.mkdir(exist_ok=True)
    fake_boot = tmp_path / "boot_id"
    fake_boot.write_text(boot_id + "\n", encoding="utf-8")
    for pid, pid_start in alive_pids:
        pdir = fake_proc / str(pid)
        pdir.mkdir(exist_ok=True)
        (pdir / "stat").write_text(f"{pid} (agent) S " + "0 " * 18 + f"{pid_start}\n", encoding="utf-8")
    monkeypatch.setattr(state_process, "PROC", fake_proc)
    monkeypatch.setattr(state_process, "BOOT_ID_PATH", fake_boot)
    return boot_id


def test_p1_research_explain_delivers_second_input_on_g1_and_keeps_x1_extra_usage_guard(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """P1: RESEARCH.explain second input delivers cleanly on g1 with zero spins while X1 stays subscription-only."""
    cfg = _write_cfg(tmp_path)
    boot_id = _setup_fake_proc(tmp_path, monkeypatch, alive_pids=((4242, 100),))
    store = _open_store(tmp_path, "p1.sqlite3")
    try:
        with store.write(start_write_modules()) as tx:
            state_sessions.start(
                tx,
                core_row=_base_core_row("cc-mgr", role="manager", seat="role:primary", boot_id=boot_id),
                preflight=_ok_preflight(cfg, seven_day=98.0),
            )
            tx.execute("UPDATE sessions SET holds_seat = 1 WHERE id = 'cc-mgr'")
            state_sessions.start(
                tx,
                core_row=_base_core_row("cc-exp", role="worker", boot_id=boot_id),
                start_args={"row": "RESEARCH.explain"},
                preflight=_ok_preflight(cfg, seven_day=20.0),
            )
            tx.execute(
                "UPDATE sessions SET pid = 4242, pid_start = 100, model = 'anthropic/claude-opus-5-5' WHERE id = 'cc-exp'"
            )

            m1, _ = state_messages.insert_message(
                tx,
                key="p1:m1",
                kind="ask",
                sender="cc-mgr",
                to="cc-exp",
                body="first input",
                delivery="steer",
                wake="now",
            )
            tx.execute(
                "UPDATE messages SET state = 'passed', passed_to = 'cc-exp', generation = 1, claims = 1 WHERE id = ?",
                (m1["id"],),
            )
            m2, _ = state_messages.insert_message(
                tx,
                key="p1:m2",
                kind="answer",
                sender="cc-mgr",
                to="cc-exp",
                body="second input answer",
                delivery="steer",
                wake="now",
            )

        # (a) Room.recipient_disposition, Mail.step, and pass_one agree: M-2 delivers cleanly on g1 in one pass.
        room = Room.over(store)
        disp = room.recipient_disposition("cc-exp", delivery="steer", live=False)
        assert disp["ok"] is True
        assert disp["data"]["disposition"] == "deliverable"
        assert disp["data"]["deliverable_now"] is True

        launched: list[list[str]] = []
        step1 = Mail(store).step(
            now=1100.0,
            halt_lock_path=tmp_path / "no-halt.lock",
            launch_unit=lambda cmd: launched.append(list(cmd)) or types.SimpleNamespace(returncode=0, stdout="", stderr=""),
        )
        assert [p["id"] for p in step1["picked"]] == [m2["id"]]
        assert len(launched) == 1

        sent: list[tuple[str, dict[str, Any]]] = []
        res = msg_worker.pass_one(
            store,
            m2["id"],
            halt_lock_path=tmp_path / "no-halt.lock",
            host_send=lambda eng, payload: sent.append((eng, dict(payload))) or {"status": "written"},
            capture_self_witness=lambda _p: {"pid": 9001, "pid_start": 10, "boot_id": boot_id},
        )
        assert res["claimed"] is True
        assert res["outcome"] == "passed"
        assert len(sent) == 1 and sent[0][0] == "claude" and sent[0][1]["generation"] == 1

        # Next Mail.step picks nothing (zero 5-second spin).
        step2 = Mail(store).step(
            now=1105.0,
            halt_lock_path=tmp_path / "no-halt.lock",
            launch_unit=lambda cmd: launched.append(list(cmd)) or types.SimpleNamespace(returncode=0, stdout="", stderr=""),
        )
        assert step2["picked"] == []
        assert len(launched) == 1

        # (a2) resolve_not_known admits drop and resend on current-generation RESEARCH.explain without X15 hold.
        mgr_env = {
            "CC_CONTEXT_EXECUTION_ID": "cc-mgr",
            "CC_CONTEXT_GENERATION": "1",
            "CC_CONTEXT_BINDING": "bind-cc-mgr",
        }
        with store.write("state") as tx:
            m3, _ = state_messages.insert_message(
                tx, key="p1:nk-resend", kind="steer", sender="cc-mgr", to="cc-exp", body="nk1", delivery="steer", wake="now",
            )
            tx.execute(
                "UPDATE messages SET state = 'not known', passed_to = 'cc-exp', generation = 1, claims = 1 WHERE id = ?",
                (m3["id"],),
            )
            r_resend = state_messages.resolve_not_known(tx, id=m3["id"], action="resend", caller="cc-mgr", env=mgr_env)
            assert r_resend["state"] == "waiting"

            m4, _ = state_messages.insert_message(
                tx, key="p1:nk-drop", kind="steer", sender="cc-mgr", to="cc-exp", body="nk2", delivery="steer", wake="now",
            )
            tx.execute(
                "UPDATE messages SET state = 'not known', passed_to = 'cc-exp', generation = 1, claims = 1 WHERE id = ?",
                (m4["id"],),
            )
            r_drop = state_messages.resolve_not_known(tx, id=m4["id"], action="drop", caller="cc-mgr", env=mgr_env)
            assert r_drop["state"] == "returned" and r_drop["returned_why"] == "dropped"

        # (b) X1 extra-usage and unknown-quota follow-up protections remain intact on RESEARCH.explain.
        with pytest.raises(StateRefused) as extra_exc:
            with store.write(start_write_modules()) as tx:
                state_sessions.start(
                    tx,
                    core_row=_base_core_row("cc-exp-extra", role="worker", boot_id=boot_id),
                    start_args={"row": "RESEARCH.explain"},
                    preflight=_ok_preflight(cfg, seven_day=99.0, extra_enabled=True),
                )
        assert extra_exc.value.code == "quota_exhausted"

        with store.write("state") as tx:
            tx.execute("UPDATE sessions SET drained_generation = 1 WHERE id = 'cc-exp'")
        with pytest.raises(StateRefused) as unk_exc:
            with store.write(resume_write_modules()) as tx:
                state_sessions.next_generation(
                    tx,
                    session="cc-exp",
                    expected_generation=1,
                    boot_id=boot_id,
                    binding_sha256=hashlib.sha256(b"bind-cc-exp-g2").hexdigest(),
                    start_args={"follow_up": True},
                    preflight=_ok_preflight(cfg, profile_ok=False, observed_scope=None, usage=None),
                )
        assert unk_exc.value.code == "quota_not_known"
    finally:
        store.close()


def test_p2_one_input_hold_deleted_whole_and_other_protections_preserved(tmp_path: Path) -> None:
    """P2: Deletion test on F1 X3/X4(send)/X15 + host.py pre_write_guard; keeps X1, X4(initialize), Neon hold & roles."""
    exts = identity.load_extension_fillers()
    assert {p for p, _ in exts.hooks_for("X3")} == {"F5"}
    assert {p for p, _ in exts.hooks_for("X15")} == set()
    f1_ifaces = {iface for iface in ("X1", "X3", "X4", "X13", "X15") if exts.get_hook("F1", iface) is not None}
    assert f1_ifaces == {"X1", "X4", "X13"}
    assert not hasattr(login_fillers, "_check_held_generation_one_input")
    assert not hasattr(login_fillers, "ONE_INPUT_PER_GENERATION_ROWS")
    assert not hasattr(login_fillers, "held_generation_blocker")
    assert login_fillers.HELD_TO_SUBSCRIPTION_ROOM_ROWS == frozenset({"RESEARCH.explain"})

    # X4(phase='initialize') stays intact; X4(phase='send') is removed.
    x4 = exts.get_hook("F1", "X4")
    assert x4 is not None
    assert x4(
        phase="initialize",
        expected_identity=ID_A,
        expected_scope=SCOPE_A,
        reply={"account": {"email": EMAIL_A.lower()}, "stored_login_organization_uuid": "org-aaaa-9999"},
    )["ok"] is True
    with pytest.raises(StateRefused) as bad_org:
        x4(
            phase="initialize",
            expected_identity=ID_A,
            expected_scope=SCOPE_A,
            reply={"account": {"email": EMAIL_A}, "stored_login_organization_uuid": "org-WRONG"},
        )
    assert bad_org.value.code == "initialize_org_mismatch"
    with pytest.raises(StateRefused) as bad_phase:
        x4(phase="send", session="cc-exp", generation=1)
    assert bad_phase.value.code == "invalid_argument"

    # Real NativeSession.send pre_write_guard writes a second input on live RESEARCH.explain g1 without X4(send).
    cfg = _write_cfg(tmp_path)
    store = _open_store(tmp_path, "p2.sqlite3")
    try:
        with store.write("neon_gate") as tx:
            tx.execute(
                "INSERT INTO neon_gate (id, state, set_at, set_by, version) "
                "VALUES (1, 'open', '2026-12-21T00:00:00Z', 'cc-test-seed', 1)"
            )
        with store.write(start_write_modules()) as tx:
            state_sessions.start(
                tx,
                core_row=_base_core_row("cc-mgr", role="manager", seat="role:primary"),
                preflight=_ok_preflight(cfg, seven_day=98.0),
            )
            tx.execute("UPDATE sessions SET holds_seat = 1 WHERE id = 'cc-mgr'")
            state_sessions.start(
                tx,
                core_row=_base_core_row("cc-exp", role="worker"),
                start_args={"row": "RESEARCH.explain"},
                preflight=_ok_preflight(cfg, seven_day=20.0),
            )
            tx.execute(
                "UPDATE sessions SET pid = 4242, pid_start = 100, model = 'anthropic/claude-opus-5-5' WHERE id = 'cc-exp'"
            )
            m1, _ = state_messages.insert_message(
                tx, key="p2:m1", kind="ask", sender="cc-mgr", to="cc-exp", body="first", delivery="steer", wake="now",
            )
            tx.execute(
                "UPDATE messages SET state = 'passed', passed_to = 'cc-exp', generation = 1, claims = 1 WHERE id = ?",
                (m1["id"],),
            )
            m2, _ = state_messages.insert_message(
                tx, key="p2:m2", kind="answer", sender="cc-mgr", to="cc-exp", body="second", delivery="steer", wake="now",
            )
            tx.execute(
                """UPDATE messages
                   SET state = 'passing', passed_to = 'cc-exp', generation = 1, claims = 1,
                       native_id = 'nat-p2-2', claim_pid = 777, claim_start = 888, claim_boot = 'boot-f1-rev3',
                       marked_at = 1050.0
                   WHERE id = ?""",
                (m2["id"],),
            )

            # Also seed a Neon session with current-gen not known message to verify Neon hold remains intact.
            state_sessions.start(
                tx,
                core_row=_base_core_row("agy-1", engine="antigravity", role="worker"),
            )
            mn, _ = state_messages.insert_message(
                tx, key="p2:nk-agy", kind="steer", sender="cc-mgr", to="agy-1", body="neon nk", delivery="steer", wake="now",
            )
            tx.execute(
                "UPDATE messages SET state = 'not known', passed_to = 'agy-1', generation = 1, claims = 1 WHERE id = ?",
                (mn["id"],),
            )
            mgr_env = {
                "CC_CONTEXT_EXECUTION_ID": "cc-mgr",
                "CC_CONTEXT_GENERATION": "1",
                "CC_CONTEXT_BINDING": "bind-cc-mgr",
            }
            with pytest.raises(StateRefused) as neon_exc:
                state_messages.resolve_not_known(tx, id=mn["id"], action="drop", caller="cc-mgr", env=mgr_env)
            assert neon_exc.value.code == "generation_held_neon_not_known"

        written_frames: list[bytes] = []

        class _FakeStdin:
            def write(self, data: bytes) -> None:
                written_frames.append(data)

            async def drain(self) -> None:
                return None

        async def _connect() -> None:
            return None

        h = host_mod.Host(root=tmp_path / "host", socket_path=tmp_path / "host.sock", engine_store=store)

        async def _run_send() -> dict[str, Any]:
            sess = host_mod.NativeSession(
                h,
                execution_id="cc-exp",
                sid="native-cc-exp",
                generation=1,
                applied_model="anthropic/claude-opus-5-5",
                spool_path=str(tmp_path / "spool.bin"),
                run_dir=str(tmp_path / "run"),
                process=types.SimpleNamespace(returncode=None, pid=4242, stdin=_FakeStdin(), connect=_connect),
            )
            sess.ready = True
            sess.input_stream_known = True
            writer_task = asyncio.create_task(sess.writer())
            try:
                return await asyncio.wait_for(
                    sess.send(
                        generation=1,
                        message_id=m2["id"],
                        native_id="nat-p2-2",
                        witness={"pid": 777, "pid_start": 888, "boot_id": "boot-f1-rev3"},
                        text="second input frame",
                        delivery="steer",
                    ),
                    timeout=5.0,
                )
            finally:
                sess.writes.put_nowait(None)
                await asyncio.wait_for(writer_task, timeout=5.0)

        try:
            send_res = asyncio.run(_run_send())
        finally:
            h.close_stores()
        assert send_res["status"] == "written", send_res
        assert len(written_frames) == 1

        # Manager, manager_fork, and note_writer subscription-only policies remain intact.
        metrics = {"seven_day_utilization": 0.99, "max_window_utilization": 0.99, "extra_usage_room": True}
        assert accounts.subscription_eligibility(metrics, seven_day_limit=0.97, role="manager")["subscription_only"] is True
        assert accounts.subscription_eligibility(metrics, seven_day_limit=0.97, role="manager_sub")["subscription_only"] is True
        assert accounts.subscription_eligibility(metrics, seven_day_limit=0.97, role="manager_fork")["subscription_only"] is True
        assert accounts.subscription_eligibility(metrics, seven_day_limit=0.97, role="worker", app_act="note_writer")["subscription_only"] is True
    finally:
        store.close()


def test_p3_oc_engage_worker_disposition_reads_room_recipient_disposition(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """P3: oc_engage reads Room.recipient_disposition(sid, live=False) per open worker and fails loud on Room errors."""
    boot_id = _setup_fake_proc(
        tmp_path,
        monkeypatch,
        alive_pids=((5101, 201), (5102, 202), (5103, 203), (5104, 204)),
    )
    store = _open_store(tmp_path, "p3.sqlite3")
    try:
        with store.write("state") as tx:
            tx.execute(
                "INSERT INTO programs (id, kind, title, started_at, lifecycle) VALUES ('[ap:ENGF1H]', 'full', 'F1 Engage', 1000.0, 'open')"
            )
            for sid, eng, role, seat, holds, pid, pstart, started in (
                ("cc-cond", "claude", "conductor", "program:[ap:ENGF1H]", 1, 5101, 201, 1000.0),
                ("agy-work-ok", "antigravity", "worker", None, 0, 5102, 202, 1010.0),
                ("agy-work-flood", "antigravity", "worker", None, 0, 5103, 203, 1020.0),
                ("agy-work-purged", "antigravity", "worker", None, 0, 5104, 204, 1030.0),
            ):
                tx.execute(
                    """INSERT INTO sessions (
                        id, engine, program, role, seat, seat_number, holds_seat,
                        covered_seq, close_on_done, started_at, live_state, generation,
                        pid, pid_start, boot_id,
                        context_tokens, context_window, context_target
                    ) VALUES (?, ?, '[ap:ENGF1H]', ?, ?, ?, ?, 0, 0, ?, 'running', 1, ?, ?, ?, 10000, 200000, 0.75)""",
                    (sid, eng, role, seat, 1 if holds else None, holds, started, pid, pstart, boot_id),
                )
            notice_id = tx.execute(
                """INSERT INTO messages (key, kind, sender, "to", body, wake, delivery, created_at, state, claims)
                   VALUES ('flood-hold:agy-work-flood:1', 'notice', 'engine', 'role:primary', 'flood held', 'now', 'steer', 1050.0, 'waiting', 0)"""
            ).lastrowid
        with store.write("operations") as tx:
            tx.execute(
                """INSERT INTO flood_holds (
                    target, state, episode, held_at, trigger_count, notice_message_id, released_through
                ) VALUES ('agy-work-flood', 'held', 1, 1050.0, 55, ?, 0)""",
                (notice_id,),
            )
        with store.write("purge") as tx:
            tx.execute(
                "INSERT INTO purges (target, engine, state, members_json) VALUES ('agy-work-purged', 'antigravity', 'purged', '[]')"
            )

        room = Room.over(store)
        look = oc_engage.read_program(room, "[ap:ENGF1H]")
        assert look["error"] is None
        workers, hidden = oc_engage.workers_of(look)
        assert hidden == 0
        by_sid = {w["session"]: w for w in workers}

        assert by_sid["agy-work-ok"]["askable"] is True
        assert by_sid["agy-work-flood"]["askable"] is False
        assert "flood" in by_sid["agy-work-flood"]["status"].lower()
        assert by_sid["agy-work-purged"]["askable"] is False
        assert by_sid["agy-work-purged"]["status"] == "deleted"

        # Non-not_found Room error on worker recipient_disposition propagates loudly via _check_room.
        orig_rd = room.recipient_disposition

        def _failing_worker_rd(target: str, *, delivery: str = "steer", live: bool = True, tx: Any = None) -> dict[str, Any]:
            if target == "agy-work-ok":
                return {
                    "ok": False,
                    "code": "unknown_coverage",
                    "message": "stale reader floor",
                    "error": {"code": "unknown_coverage", "message": "stale reader floor"},
                }
            return orig_rd(target, delivery=delivery, live=live, tx=tx)

        monkeypatch.setattr(room, "recipient_disposition", _failing_worker_rd)
        with pytest.raises(RuntimeError, match=r"Room\.recipient_disposition failed \(unknown_coverage\)"):
            oc_engage.read_program(room, "[ap:ENGF1H]")
    finally:
        store.close()


def test_p4_oc_engine_pass_one_prints_reason_and_detail(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """P4: oc_engine pass-one non-JSON journal line includes reason/refused_why/returned_why and detail."""
    store = _open_store(tmp_path, "p4.sqlite3")
    try:
        # 1. End-to-end real pass_one through oc_engine._main on an unadmitted waiting message (future wake).
        with store.write("state") as tx:
            tx.execute(
                "INSERT INTO programs (id, kind, title, started_at, lifecycle) VALUES ('[ap:PO0001]', 'full', 'PO', 1000.0, 'open')"
            )
            tx.execute(
                """INSERT INTO sessions (id, engine, role, holds_seat, started_at, live_state, generation, covered_seq, close_on_done)
                   VALUES ('cc-sender', 'claude', 'worker', 0, 1000.0, 'running', 1, 0, 0)"""
            )
            mid_future, _ = state_messages.insert_message(
                tx,
                key="p4:future",
                kind="steer",
                sender="cc-sender",
                to="program:[ap:PO0001]",
                body="not ready",
                delivery="steer",
                wake="at:2099-01-01T00:00:00Z",
            )

        class _NoCloseStore:
            def __enter__(self) -> Store:
                return store

            def __exit__(self, *_a: Any) -> bool:
                return False

        monkeypatch.setattr(Store, "open", classmethod(lambda cls, *a, **kw: _NoCloseStore()))
        monkeypatch.setattr(oc_engine, "_load_provider_catalog", lambda: {"models": {}})
        monkeypatch.setattr(msg_worker, "DEFAULT_HALT_LOCK", tmp_path / "no-halt.lock")

        rc_real = oc_engine._main(["pass-one", str(mid_future["id"])])
        assert rc_real == 0
        out_real = capsys.readouterr().out.strip()
        assert out_real.startswith(f"pass-one M-{mid_future['id']}: not_admitted (")
        assert "no_target_holder" in out_real

        # 2. Formatting matrix across refused_by_gate (reason + detail), refused (refused_why),
        #    returned (returned_why), and passed (no parenthetical).
        cases = [
            (
                {"claimed": False, "outcome": "refused_by_gate", "message_id": 42, "reason": "custom_x3", "detail": "gate blocked"},
                "pass-one M-42: refused_by_gate (custom_x3: gate blocked)",
            ),
            (
                {"claimed": True, "outcome": "refused", "message_id": 43, "refused_why": "session_closing: exited"},
                "pass-one M-43: refused (session_closing: exited)",
            ),
            (
                {"claimed": True, "outcome": "returned", "message_id": 44, "returned_why": "sealed"},
                "pass-one M-44: returned (sealed)",
            ),
            (
                {"claimed": True, "outcome": "passed", "message_id": 45},
                "pass-one M-45: passed",
            ),
        ]
        for payload, expected in cases:
            monkeypatch.setattr(msg_worker, "pass_one", lambda _s, _m, _p=payload, **_kw: dict(_p))
            rc = oc_engine._main(["pass-one", str(payload["message_id"])])
            assert rc == 0
            assert capsys.readouterr().out.strip() == expected
    finally:
        store.close()
