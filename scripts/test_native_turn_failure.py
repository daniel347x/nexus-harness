"""Failing-first real-owner tests for Context Split B ([ap:OTCZEW] rev 4 · [ap:EHEZUD] §4.4, [ap:6H8PMU] §6.3 #5).

Exercises the ONE core failure-supervisor router & emitter in `engine.state.messages`,
`engine.state.sessions.report_native_turn_failure`, `engine.state.sessions.record_output` (Neon),
`engine.login.fillers.x13_hook`, and `oc_room.py report-turn-failure` against real SQLite stores.
Zero live stores, zero live providers, zero side channels.
"""
from __future__ import annotations

import ast
import io
import json
from pathlib import Path
import sys
from typing import Any

import pytest

_SCRIPTS = Path(__file__).resolve().parent
if str(_SCRIPTS) not in sys.path:
    sys.path.insert(0, str(_SCRIPTS))

import oc_client
import oc_room
from engine import identity
from engine.login import fillers as login_fillers
from engine.msg import Mail, worker as msg_worker
import engine.room as room_mod
from engine.room import Room
from engine.state import (
    StateRefused,
    close_write_modules,
    messages as state_messages,
    programs as state_programs,
    resume_write_modules,
    schema as state_schema,
    sessions as state_sessions,
    start_write_modules,
)
from engine.store import Store


def _open_store(tmp_path: Path) -> Store:
    store = Store.open(tmp_path / "engine.sqlite3", create=True)
    state_schema.ensure(store)
    from engine.alloc import schema as alloc_schema
    from engine.desk import schema as desk_schema
    from engine.login import schema as login_schema
    from engine.operations import schema as operations_schema
    from engine.purge import schema as purge_schema
    from engine.supervision import schema as supervision_schema

    alloc_schema.ensure(store)
    desk_schema.ensure(store)
    login_schema.ensure(store)
    operations_schema.ensure(store)
    purge_schema.ensure(store)
    supervision_schema.ensure(store)
    return store


def _seed_program(tx: Any, prog_id: str, *, lifecycle: str = "open") -> None:
    tx.execute(
        "INSERT OR REPLACE INTO programs (id, title, kind, lifecycle, started_at, excluded_families) "
        "VALUES (?, ?, 'full', ?, 100.0, '[]')",
        (prog_id, f"Program {prog_id}", lifecycle),
    )


def _seed_session(
    tx: Any,
    sid: str,
    *,
    engine: str = "opencode",
    role: str = "worker",
    program: str | None = None,
    parent: str | None = None,
    seat: str | None = None,
    holds_seat: int = 0,
    requested_model: str | None = None,
    generation: int | None = None,
    spool: str | None = None,
    pid: int | None = None,
    pid_start: int | None = None,
    boot_id: str | None = None,
    live_state: str = "running",
    stop_act_generation: int | None = None,
    covered_seq: int = 0,
    seat_input: int | None = None,
) -> dict[str, Any]:
    # [ap:40QKKD] rev 5 §2.1: seed live_state and stop_act_generation instead of retired close_requested_at.
    tx.execute(
        """INSERT INTO sessions (
            id, engine, program, parent, role, requested_model, generation, pid, pid_start, boot_id,
            spool, read_offset, seat, holds_seat, seat_input, covered_seq,
            started_at, live_state, stop_act_generation, close_on_done
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0, ?, ?, ?, ?, 100.0, ?, ?, 0)""",
        (
            sid,
            engine,
            program,
            parent,
            role,
            requested_model,
            generation,
            pid,
            pid_start,
            boot_id,
            spool,
            seat,
            holds_seat,
            seat_input,
            covered_seq,
            live_state,
            stop_act_generation,
        ),
    )
    return dict(tx.execute("SELECT * FROM sessions WHERE id = ?", (sid,)).fetchone())


def _seed_purged(tx: Any, sid: str, *, engine: str = "opencode") -> None:
    tx.execute(
        "INSERT INTO purges (target, engine, state, plan_count, members_json) "
        "VALUES (?, ?, 'purged', 0, '[]')",
        (sid, engine),
    )


def _mark_passed(
    tx: Any,
    mid: int,
    *,
    passed_to: str,
    passed_seq: int,
    generation: int | None = None,
    native_id: str | None = None,
    state: str = "passed",
) -> None:
    tx.execute(
        """UPDATE messages
           SET state = ?, passed_to = ?, passed_seq = ?, passed_at = 110.0,
               generation = ?, native_id = ?, claims = 1
           WHERE id = ?""",
        (state, passed_to, passed_seq, generation, native_id, mid),
    )


def test_worktree_imports_resolve_from_this_checkout() -> None:
    """Prove the test runner imports this worktree's modules, not a published snapshot or primary checkout."""
    for mod in (state_messages, state_sessions, login_fillers, room_mod, oc_client, oc_room, msg_worker):
        mod_path = Path(mod.__file__).resolve()
        assert mod_path.is_relative_to(_SCRIPTS.resolve()), f"{mod.__name__} loaded from {mod_path}, expected under {_SCRIPTS}"


def test_resolve_sender_notice_target_complete_matrix(tmp_path: Path) -> None:
    """Shared resolve_sender_notice_target handles seats, running/stopped/purged sessions, programs, non-sessions, and exclusions ([ap:40QKKD] rev 5 §5.1/§5.3)."""
    store = _open_store(tmp_path)
    try:
        with store.write(("purge", "state")) as tx:
            _seed_program(tx, "[ap:POPEN1]", lifecycle="open")
            _seed_program(tx, "[ap:PSEAL1]", lifecycle="sealed")
            _seed_session(tx, "ses_cond_open", role="conductor", program="[ap:POPEN1]", seat="program:[ap:POPEN1]", holds_seat=1)
            _seed_session(tx, "ses_cond_sealed", role="conductor", program="[ap:PSEAL1]", seat="program:[ap:PSEAL1]", holds_seat=1)
            _seed_session(tx, "ses_desk_seat", role="standing", seat="role:desk", holds_seat=1)
            _seed_session(tx, "ses_w_open", role="worker", program="[ap:POPEN1]")
            # [ap:40QKKD] rev 5 §5.3: a stopped (unpurged) sender keeps its own address and wakes on mail; only purged reroutes.
            _seed_session(tx, "ses_w_stopped_openp", role="worker", program="[ap:POPEN1]", live_state="stopped")
            _seed_session(tx, "ses_w_closed_openp", role="worker", program="[ap:POPEN1]", live_state="stopped")
            _seed_purged(tx, "ses_w_closed_openp")
            _seed_session(tx, "ses_w_closed_sealp", role="worker", program="[ap:PSEAL1]", live_state="stopped")
            _seed_purged(tx, "ses_w_closed_sealp")
            _seed_session(tx, "ses_w_closed_nop", role="worker", live_state="stopped")
            _seed_purged(tx, "ses_w_closed_nop")

            fn = state_messages.resolve_sender_notice_target
            assert fn(tx, "ses_cond_open") == "program:[ap:POPEN1]"
            assert fn(tx, "ses_cond_sealed") == "role:primary"
            assert fn(tx, "ses_desk_seat") == "role:desk"
            assert fn(tx, "ses_w_open") == "ses_w_open"
            assert fn(tx, "ses_w_stopped_openp") == "ses_w_stopped_openp"
            assert fn(tx, "ses_w_closed_openp") == "program:[ap:POPEN1]"
            assert fn(tx, "ses_w_closed_sealp") == "role:primary"
            assert fn(tx, "ses_w_closed_nop") == "role:primary"
            assert fn(tx, "job:oc-boom") == "role:primary"
            assert fn(tx, None) == "role:primary"

            # Exclusion + fallback rules (single str and collection).
            assert fn(tx, "ses_w_open", exclude_to="ses_w_open", fallback_if_excluded=None) is None
            assert fn(tx, "ses_w_closed_openp", exclude_to="program:[ap:POPEN1]", fallback_if_excluded="role:primary") == "role:primary"
            assert fn(tx, "ses_w_closed_openp", exclude_to={"program:[ap:POPEN1]", "role:primary"}, fallback_if_excluded="role:primary") is None
            assert fn(tx, "ses_cond_open", exclude_to={"program:[ap:POPEN1]"}, fallback_if_excluded=None) is None
    finally:
        store.close()


def test_standing_opencode_failures_route_unconditionally_to_role_primary(tmp_path: Path) -> None:
    """Open standing role:inbox / role:desk / role:allocator failures emit keyed turn-error notice straight to role:primary."""
    store = _open_store(tmp_path)
    try:
        for seat_name, sid in (
            ("role:inbox", "ses_inbox_115"),
            ("role:desk", "ses_desk_115"),
            ("role:allocator", "ses_alloc_115"),
        ):
            with store.write("state") as tx:
                _seed_session(tx, sid, engine="opencode", role="standing", seat=seat_name, holds_seat=1)
                emitted = state_sessions.report_native_turn_failure(
                    tx,
                    session_id=sid,
                    event_id=f"evt_{sid}",
                    body=f"failure on {seat_name}",
                    env={"OPENCODE_SESSION_ID": sid},
                    now=1700000100.0,
                )
            assert len(emitted) == 1
            assert emitted[0]["created"] is True
            assert emitted[0]["to"] == "role:primary"
            assert emitted[0]["key"] == f"turn-error:{sid}:evt_{sid}:role:primary"
            row = store.read("SELECT * FROM messages WHERE id = ?", (emitted[0]["id"],))[0]
            assert row["kind"] == "notice"
            assert row["sender"] == sid
            assert row["to"] == "role:primary"
            assert row["delivery"] == "steer"
            assert row["wake"] == "now"
    finally:
        store.close()


def test_conductor_and_desk_run_route_unconditionally_even_when_seat_closed_or_unheld(tmp_path: Path) -> None:
    """Conductor -> role:inbox and desk-run -> role:desk unconditionally with F6 X14 5-min wake, zero down-seat probing."""
    store = _open_store(tmp_path)
    try:
        with store.write("state") as tx:
            _seed_program(tx, "[ap:X36V6H]", lifecycle="open")
            # Deliberately seed stopped role:inbox holder and leave role:desk completely unheld ([ap:40QKKD] rev 5 §2.1).
            _seed_session(tx, "ses_inbox_closed", engine="opencode", role="standing", seat="role:inbox", holds_seat=1, live_state="stopped")
            _seed_session(tx, "ses_cond_010", engine="opencode", role="conductor", program="[ap:X36V6H]", seat="program:[ap:X36V6H]", holds_seat=1)
            _seed_session(tx, "ses_desk_run_1", engine="opencode", role="desk-run")
            _seed_session(tx, "ses_desk_explain_1", engine="opencode", role="desk-explain")
            _seed_session(tx, "ses_mgr_fork_1", engine="opencode", role="manager_fork")

            now = 1700000100.0  # floor(now) // 300 = 5666667 -> next tick = 5666668 * 300 = 1700000400
            expected_tick = f"at:{(int(now) // 300 + 1) * 300}"

            c_emitted = state_sessions.report_native_turn_failure(
                tx, session_id="ses_cond_010", event_id="evt_cond_1", body="cond wall",
                env={"OPENCODE_SESSION_ID": "ses_cond_010"}, now=now,
            )
            d_emitted = state_sessions.report_native_turn_failure(
                tx, session_id="ses_desk_run_1", event_id="evt_drun_1", body="desk run wall",
                env={"OPENCODE_SESSION_ID": "ses_desk_run_1"}, now=now,
            )
            e_emitted = state_sessions.report_native_turn_failure(
                tx, session_id="ses_desk_explain_1", event_id="evt_dexp_1", body="desk explain wall",
                env={"OPENCODE_SESSION_ID": "ses_desk_explain_1"}, now=now,
            )
            f_emitted = state_sessions.report_native_turn_failure(
                tx, session_id="ses_mgr_fork_1", event_id="evt_mfork_1", body="mgr fork wall",
                env={"OPENCODE_SESSION_ID": "ses_mgr_fork_1"}, now=now,
            )

            assert len(c_emitted) == 1 and c_emitted[0]["to"] == "role:inbox"
            assert len(d_emitted) == 1 and d_emitted[0]["to"] == "role:desk"
            assert len(e_emitted) == 1 and e_emitted[0]["to"] == "role:primary"
            assert len(f_emitted) == 1 and f_emitted[0]["to"] == "role:primary"

            c_row = tx.execute("SELECT wake FROM messages WHERE id = ?", (c_emitted[0]["id"],)).fetchone()
            d_row = tx.execute("SELECT wake FROM messages WHERE id = ?", (d_emitted[0]["id"],)).fetchone()
            e_row = tx.execute("SELECT wake FROM messages WHERE id = ?", (e_emitted[0]["id"],)).fetchone()
            assert c_row["wake"] == expected_tick
            assert d_row["wake"] == expected_tick
            assert e_row["wake"] == "now"
    finally:
        store.close()


def test_opencode_failure_preserves_admission_coverage_and_open_state(tmp_path: Path) -> None:
    """report_native_turn_failure works with NULL spool/gen/pid, never advances covered_seq/closes/blocks Mail admission."""
    store = _open_store(tmp_path)
    try:
        with store.write("state") as tx:
            _seed_program(tx, "[ap:PMAIL1]", lifecycle="open")
            _seed_session(tx, "ses_mgr", engine="opencode", role="manager", seat="role:primary", holds_seat=1)
            _seed_session(
                tx,
                "ses_oc_w1",
                engine="opencode",
                role="worker",
                program="[ap:PMAIL1]",
                parent="ses_mgr",
                requested_model="openai/gpt-6-sol",
                generation=None,
                spool=None,
                pid=None,
                covered_seq=0,
            )
            m_prev, _ = state_messages.insert_message(
                tx, key="prev-m1", kind="steer", sender="ses_mgr", to="ses_oc_w1", body="work", delivery="steer", now=105.0,
            )
            _mark_passed(tx, m_prev["id"], passed_to="ses_oc_w1", passed_seq=1)

            emitted = state_sessions.report_native_turn_failure(
                tx,
                session_id="ses_oc_w1",
                event_id="evt_oc_w1_1",
                body="failed turn",
                env={"OPENCODE_SESSION_ID": "ses_oc_w1"},
                now=120.0,
            )
            assert len(emitted) == 1 and emitted[0]["to"] == "role:primary"

            # Verify zero auto-close, zero covered_seq mutation, zero messages.state mutation ([ap:40QKKD] rev 5 §2.1).
            s_after = tx.execute("SELECT covered_seq, live_state FROM sessions WHERE id = 'ses_oc_w1'").fetchone()
            assert s_after["covered_seq"] == 0
            assert s_after["live_state"] == "running"
            m_after = tx.execute("SELECT state FROM messages WHERE id = ?", (m_prev["id"],)).fetchone()
            assert m_after["state"] == "passed"

            # Subsequent Mail admission MUST remain completely unblocked!
            m_next, _ = state_messages.insert_message(
                tx, key="next-m2", kind="steer", sender="ses_mgr", to="ses_oc_w1", body="retry", delivery="steer", now=125.0,
            )
            ok, reason, target_sess, _rang, _gone = msg_worker.check_claim_predicates(
                tx,
                m_next,
                now=126.0,
                catalog={"models": {"openai/gpt-6-sol": {"family": "openai"}}, "rules": {}},
            )
            assert ok is True and target_sess["id"] == "ses_oc_w1", f"Mail admission was wrongly blocked after turn failure: {reason}"
    finally:
        store.close()


def test_worker_helper_uncoupled_vs_neon_carry_ring_and_primary_exempt(tmp_path: Path) -> None:
    """Workers resolve parent/program without scanning messages; Neon walks carry_of rings and escalates closed waiters; role:primary -> []."""
    store = _open_store(tmp_path)
    try:
        with store.write(("purge", "state")) as tx:
            _seed_program(tx, "[ap:PWORK1]", lifecycle="open")
            _seed_session(tx, "ses_primary", engine="opencode", role="manager", seat="role:primary", holds_seat=1)
            _seed_session(tx, "ses_cond", engine="opencode", role="conductor", program="[ap:PWORK1]", seat="program:[ap:PWORK1]", holds_seat=1)
            _seed_session(tx, "ses_lead_w", engine="opencode", role="worker", program="[ap:PWORK1]", parent="ses_cond")
            _seed_session(tx, "ses_helper", engine="opencode", role="helper", program="[ap:PWORK1]", parent="ses_lead_w")
            _seed_session(tx, "ses_unparented_prog", engine="opencode", role="worker", program="[ap:PWORK1]", parent=None)
            _seed_session(tx, "ses_standalone", engine="opencode", role="worker", program=None, parent=None)

            # Primary Manager emits zero notices (no self-loop).
            p_res = state_sessions.report_native_turn_failure(
                tx, session_id="ses_primary", event_id="evt_prim_1", body="prim fail",
                env={"OPENCODE_SESSION_ID": "ses_primary"}, now=200.0,
            )
            assert p_res == []

            # Helper of open worker -> open worker directly (even if an unrelated ring exists on messages!).
            m_h, _ = state_messages.insert_message(
                tx, key="h-in-1", kind="steer", sender="ses_cond", to="ses_helper", body="do x", delivery="steer", now=201.0,
            )
            state_messages.insert_message(
                tx, key="ring-h-1", kind="ring", sender="ses_cond", to="ses_cond", body="wait", delivery="steer",
                wake=f"covered:{m_h['id']}", now=202.0,
            )
            h_res = state_sessions.report_native_turn_failure(
                tx, session_id="ses_helper", event_id="evt_help_1", body="helper fail",
                env={"OPENCODE_SESSION_ID": "ses_helper"}, now=203.0,
            )
            assert len(h_res) == 1 and h_res[0]["to"] == "ses_lead_w"

            # [ap:40QKKD] rev 5 §5.1/§5.3: stopping ses_lead_w keeps its own address (wakes on mail);
            # purging ses_lead_w escalates via resolve_sender_notice_target to open program:[ap:PWORK1].
            tx.execute("UPDATE sessions SET live_state = 'stopped' WHERE id = 'ses_lead_w'")
            h_res_stopped = state_sessions.report_native_turn_failure(
                tx, session_id="ses_helper", event_id="evt_help_stopped", body="helper fail stopped parent",
                env={"OPENCODE_SESSION_ID": "ses_helper"}, now=204.0,
            )
            assert len(h_res_stopped) == 1 and h_res_stopped[0]["to"] == "ses_lead_w"

            _seed_purged(tx, "ses_lead_w")
            h_res2 = state_sessions.report_native_turn_failure(
                tx, session_id="ses_helper", event_id="evt_help_2", body="helper fail 2",
                env={"OPENCODE_SESSION_ID": "ses_helper"}, now=205.0,
            )
            assert len(h_res2) == 1 and h_res2[0]["to"] == "program:[ap:PWORK1]"

            # Unparented program worker -> program:[ap:PWORK1]; standalone -> role:primary.
            up_res = state_sessions.report_native_turn_failure(
                tx, session_id="ses_unparented_prog", event_id="evt_up_1", body="up fail",
                env={"OPENCODE_SESSION_ID": "ses_unparented_prog"}, now=206.0,
            )
            assert len(up_res) == 1 and up_res[0]["to"] == "program:[ap:PWORK1]"

            st_res = state_sessions.report_native_turn_failure(
                tx, session_id="ses_standalone", event_id="evt_st_1", body="st fail",
                env={"OPENCODE_SESSION_ID": "ses_standalone"}, now=207.0,
            )
            assert len(st_res) == 1 and st_res[0]["to"] == "role:primary"

            # Coupled Neon carry_of ring waiters: root M1 -> carry M2; ring 1 (open waiter), ring 2 (purged waiter in open prog -> escalates per §5.3), ring 3 (superseded).
            _seed_session(tx, "ses_waiter_open", engine="opencode", role="worker", program="[ap:PWORK1]")
            _seed_session(tx, "ses_waiter_closed", engine="opencode", role="worker", program="[ap:PWORK1]", live_state="stopped")
            _seed_purged(tx, "ses_waiter_closed")
            _seed_session(
                tx, "agy_neon_w", engine="antigravity", role="worker", program="[ap:PWORK1]", parent="ses_cond",
                generation=2, spool="/tmp/neon.bin", pid=4321, pid_start=11, boot_id="boot-1",
            )
            m_root, _ = state_messages.insert_message(
                tx, key="neon-root", kind="steer", sender="ses_cond", to="agy_neon_w", body="step 1", delivery="steer", now=209.0,
            )
            m_carry, _ = state_messages.insert_message(
                tx, key="neon-carry", kind="carry", sender="ses_cond", to="agy_neon_w", body="carried",
                delivery="steer", carry_of=m_root["id"], now=210.0,
            )
            _mark_passed(tx, m_carry["id"], passed_to="agy_neon_w", passed_seq=1, generation=2, native_id="rpc-c2")
            state_messages.insert_message(
                tx, key="ring-open-w", kind="ring", sender="ses_waiter_open", to="ses_waiter_open",
                body="r1", delivery="steer", wake=f"covered:{m_root['id']}", now=211.0,
            )
            state_messages.insert_message(
                tx, key="ring-closed-w", kind="ring", sender="ses_waiter_closed", to="ses_waiter_closed",
                body="r2", delivery="steer", wake=f"covered:{m_root['id']}", now=212.0,
            )
            r_old, _ = state_messages.insert_message(
                tx, key="ring-sup-old", kind="ring", sender="ses_standalone", to="ses_standalone",
                body="r3", delivery="steer", wake=f"covered:{m_root['id']}", now=213.0,
            )
            state_messages.insert_message(
                tx, key="ring-sup-new", kind="ring", sender="ses_standalone", to="ses_standalone",
                body="r3b", delivery="steer", wake="at:9999999999", supersedes=r_old["id"], now=214.0,
            )

            ro = state_sessions.record_output(
                tx,
                session="agy_neon_w",
                spool_generation=2,
                spool_path="/tmp/neon.bin",
                read_offset=64,
                neon_replies=[("rpc-c2", 215.0, "quota_exceeded")],
                now=216.0,
            )
            assert ro["updated"] is True
            neon_notices = tx.execute(
                'SELECT key, "to", sender, wake FROM messages WHERE key LIKE ? ORDER BY id ASC',
                (f"neon-reply-error:{m_carry['id']}:%",),
            ).fetchall()
            # Order preserved (ses_waiter_open, then closed ses_waiter_closed -> program:[ap:PWORK1]); superseded ses_standalone excluded!
            assert [(r["to"], r["key"]) for r in neon_notices] == [
                ("ses_waiter_open", f"neon-reply-error:{m_carry['id']}:ses_waiter_open"),
                ("program:[ap:PWORK1]", f"neon-reply-error:{m_carry['id']}:program:[ap:PWORK1]"),
            ]
    finally:
        store.close()


def test_standing_neon_desk_routes_to_role_primary_not_sender(tmp_path: Path) -> None:
    """Bug N1: standing Neon role:desk reply_error routes to role:primary, NEVER back to raw sender (role:inbox or closed worker)."""
    store = _open_store(tmp_path)
    try:
        with store.write("state") as tx:
            _seed_session(tx, "ses_inbox_holder", engine="opencode", role="standing", seat="role:inbox", holds_seat=1)
            _seed_session(
                tx, "agy_desk_1107", engine="antigravity", role="standing", seat="role:desk", holds_seat=1,
                generation=1, spool="/tmp/desk.bin", pid=5555, pid_start=12, boot_id="boot-d",
            )
            m_in, _ = state_messages.insert_message(
                tx, key="desk-in-1", kind="ask", sender="ses_inbox_holder", to="role:desk", body="rule on X", delivery="steer", now=300.0,
            )
            _mark_passed(tx, m_in["id"], passed_to="agy_desk_1107", passed_seq=1, generation=1, native_id="rpc-desk-1")
            state_sessions.record_output(
                tx,
                session="agy_desk_1107",
                spool_generation=1,
                spool_path="/tmp/desk.bin",
                read_offset=100,
                neon_replies=[("rpc-desk-1", 301.0, "context_wall")],
                now=302.0,
            )
            notices = tx.execute(
                'SELECT key, "to", sender FROM messages WHERE key LIKE ?',
                (f"neon-reply-error:{m_in['id']}:%",),
            ).fetchall()
            assert [(r["to"], r["key"], r["sender"]) for r in notices] == [
                ("role:primary", f"neon-reply-error:{m_in['id']}:role:primary", "claude-host"),
            ]
    finally:
        store.close()


def test_idempotence_and_distinct_events_at_covered_seq_zero(tmp_path: Path) -> None:
    """Duplicate event_id is idempotent; two distinct event_ids at covered_seq=0 emit 2 distinct notices (no episode collapse)."""
    store = _open_store(tmp_path)
    try:
        with store.write("state") as tx:
            _seed_session(tx, "ses_c010", engine="opencode", role="standing", seat="role:inbox", holds_seat=1, covered_seq=0)
            r1 = state_sessions.report_native_turn_failure(
                tx, session_id="ses_c010", event_id="evt_1", body="err 1",
                env={"OPENCODE_SESSION_ID": "ses_c010"}, now=400.0,
            )
            r1_dup = state_sessions.report_native_turn_failure(
                tx, session_id="ses_c010", event_id="evt_1", body="err 1",
                env={"OPENCODE_SESSION_ID": "ses_c010"}, now=401.0,
            )
            r2 = state_sessions.report_native_turn_failure(
                tx, session_id="ses_c010", event_id="evt_2", body="err 2",
                env={"OPENCODE_SESSION_ID": "ses_c010"}, now=402.0,
            )
            assert r1[0]["created"] is True
            assert r1_dup[0]["created"] is False and r1_dup[0]["id"] == r1[0]["id"]
            assert r2[0]["created"] is True and r2[0]["id"] != r1[0]["id"]
            count = tx.execute("SELECT COUNT(*) AS c FROM messages WHERE kind = 'notice'").fetchone()["c"]
            assert count == 2
    finally:
        store.close()


def test_oc_room_report_turn_failure_cli_open_closed_foreign_and_malformed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str],
) -> None:
    """CLI door oc_room report-turn-failure enforces validation, off-tx skip for foreign/closed, I-3 attestation, and idempotence."""
    store = _open_store(tmp_path)
    db_path = tmp_path / "engine.sqlite3"
    try:
        with store.write("state") as tx:
            _seed_session(tx, "ses_open_1", engine="opencode", role="standing", seat="role:inbox", holds_seat=1)
            # [ap:MTAN2E] rev 2: OpenCode ended_by_act reads stop_act_generation == 0.
            _seed_session(tx, "ses_closed_1", engine="opencode", role="standing", seat="role:desk", holds_seat=1, live_state="stopped", stop_act_generation=0)
    finally:
        store.close()

    # Stub native OpenCode transport leaves so zero live HTTP occurs and off-tx skip can be asserted.
    transport_calls: list[tuple[str, str]] = []

    def _stub_recent(sid: str, *, n: int = 10, type: str | None = None):
        transport_calls.append(("recent", sid))
        return []

    def _stub_models():
        transport_calls.append(("models", ""))
        return []

    monkeypatch.setattr(oc_client, "oc_recent_messages", _stub_recent)
    monkeypatch.setattr(oc_client, "oc_models", _stub_models)

    def _run_cli(payload_text: str, env: dict[str, str]) -> tuple[int, dict[str, Any]]:
        monkeypatch.setattr(sys, "stdin", io.StringIO(payload_text))
        rc = oc_room.main(["report-turn-failure", "--json", "--db", str(db_path)], env=env)
        out = capsys.readouterr().out
        return rc, json.loads(out)

    # 1. Open session -> emits keyed notice to role:primary with honest context unknown line.
    payload = {
        "session_id": "ses_open_1",
        "event_id": "evt_cli_1",
        "created_ms": 1700000500000,
        "error": {"type": "provider.invalid-request", "message": "input_too_large", "status": 400, "retry_after_ms": None},
    }
    rc, ans = _run_cli(json.dumps(payload), {"OPENCODE_SESSION_ID": "ses_open_1"})
    assert rc == 0 and ans["ok"] is True
    assert ans["data"]["emitted"] is True
    assert ans["data"]["skipped"] is None
    assert len(ans["data"]["notices"]) == 1
    assert ans["data"]["notices"][0]["key"] == "turn-error:ses_open_1:evt_cli_1:role:primary"

    check_store = Store.open(db_path, create=False)
    try:
        notice_row = check_store.read("SELECT body, sender, \"to\" FROM messages WHERE key = ?", ("turn-error:ses_open_1:evt_cli_1:role:primary",))[0]
        assert "NATIVE TURN FAILURE (OpenCode session.execution.failed observation, not authored by the agent)" in notice_row["body"]
        assert "provider.invalid-request" in notice_row["body"]
        assert "last measured context: not known" in notice_row["body"]
        assert "oc.sh room session ses_open_1" in notice_row["body"]
    finally:
        check_store.close()

    # 2. Replay same event_id -> idempotent (emitted=False, created=False).
    rc_dup, ans_dup = _run_cli(json.dumps(payload), {"OPENCODE_SESSION_ID": "ses_open_1"})
    assert rc_dup == 0 and ans_dup["ok"] is True
    assert ans_dup["data"]["emitted"] is False
    assert ans_dup["data"]["notices"][0]["created"] is False

    # 3. Act-stopped session -> skipped="session_stopped", zero notice inserted, zero live-context HTTP calls ([ap:40QKKD] rev 5 §5.3).
    transport_calls.clear()
    closed_payload = {**payload, "session_id": "ses_closed_1", "event_id": "evt_cli_closed"}
    rc_cl, ans_cl = _run_cli(json.dumps(closed_payload), {"OPENCODE_SESSION_ID": "ses_closed_1"})
    assert rc_cl == 0 and ans_cl["ok"] is True
    assert ans_cl["data"]["emitted"] is False
    assert ans_cl["data"]["skipped"] == "session_stopped"
    assert transport_calls == []

    # 4. Foreign / unrowed OpenCode session -> skipped="no_session_row", zero notice inserted, zero live-context HTTP calls.
    foreign_payload = {**payload, "session_id": "ses_foreign_999", "event_id": "evt_cli_foreign"}
    rc_fg, ans_fg = _run_cli(json.dumps(foreign_payload), {"OPENCODE_SESSION_ID": "ses_foreign_999"})
    assert rc_fg == 0 and ans_fg["ok"] is True
    assert ans_fg["data"]["emitted"] is False
    assert ans_fg["data"]["skipped"] == "no_session_row"
    assert transport_calls == []

    # 5. Identity mismatch -> exit 3 (identity_mismatch).
    rc_mm, ans_mm = _run_cli(json.dumps(payload), {"OPENCODE_SESSION_ID": "ses_other"})
    assert rc_mm == 3 and ans_mm["ok"] is False and ans_mm["code"] == "identity_mismatch"

    # 6. Malformed event_id (missing evt_ prefix) -> exit 2 (invalid_argument).
    bad_payload = {**payload, "event_id": "bad_id"}
    rc_bad, ans_bad = _run_cli(json.dumps(bad_payload), {"OPENCODE_SESSION_ID": "ses_open_1"})
    assert rc_bad == 2 and ans_bad["ok"] is False and ans_bad["code"] == "invalid_argument"

    check_store2 = Store.open(db_path, create=False)
    try:
        assert check_store2.read("SELECT COUNT(*) AS c FROM messages WHERE kind = 'notice'")[0]["c"] == 1
    finally:
        check_store2.close()


def test_oc_room_report_turn_failure_enriches_measured_context_off_tx(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str],
) -> None:
    """Real-owner enrichment: _report_turn_failure reads Room.opencode_live_context off-tx and formats measured tokens/window/model."""
    store = _open_store(tmp_path)
    db_path = tmp_path / "engine.sqlite3"
    try:
        with store.write("state") as tx:
            _seed_program(tx, "[ap:PENR1]", lifecycle="open")
            _seed_session(tx, "ses_enr_grok", engine="opencode", role="standing", seat="role:inbox", holds_seat=1)
            _seed_session(
                tx,
                "ses_enr_sol",
                engine="opencode",
                role="conductor",
                program="[ap:PENR1]",
                seat="program:[ap:PENR1]",
                holds_seat=1,
            )
    finally:
        store.close()

    in_write_tx = False
    orig_write = Store.write

    class _WriteTracker:
        def __init__(self, cm: Any) -> None:
            self._cm = cm

        def __enter__(self) -> Any:
            nonlocal in_write_tx
            in_write_tx = True
            return self._cm.__enter__()

        def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> Any:
            nonlocal in_write_tx
            try:
                return self._cm.__exit__(exc_type, exc, tb)
            finally:
                in_write_tx = False

    monkeypatch.setattr(Store, "write", lambda self, *args, **kwargs: _WriteTracker(orig_write(self, *args, **kwargs)))

    recent_calls: list[tuple[str, int, str | None, bool]] = []
    model_calls: list[bool] = []

    def _stub_recent(sid: str, *, n: int = 10, type: str | None = None) -> list[dict[str, Any]]:
        recent_calls.append((sid, n, type, in_write_tx))
        if sid == "ses_enr_grok":
            return [
                # Newer errored frame with tokens=None must be skipped in favor of the prior valid frame.
                {
                    "id": "msg_err_2",
                    "type": "assistant",
                    "finish": "error",
                    "model": {"providerID": "xai", "id": "grok-4.7"},
                    "time": {"created": 1797612440000, "completed": 1797612441000},
                    "tokens": None,
                },
                {
                    "id": "msg_ok_1",
                    "type": "assistant",
                    "finish": "stop",
                    "model": {"providerID": "xai", "id": "grok-4.7"},
                    "time": {"created": 1797612430000, "completed": 1797612435500},
                    "tokens": {"input": 1264, "output": 300, "reasoning": 0, "cache": {"read": 497792, "write": 100}},
                },
            ]
        if sid == "ses_enr_sol":
            return [
                {
                    "id": "msg_sol_1",
                    "type": "assistant",
                    "finish": "stop",
                    "model": {"providerID": "openai", "id": "gpt-6.2-sol"},
                    "time": {"created": 1797612500000, "completed": 1797612505000},
                    "tokens": {"input": 100000, "output": 1200, "reasoning": 500, "cache": {"read": 500000, "write": 20000}},
                },
            ]
        return []

    def _stub_session(sid: str) -> dict[str, Any]:
        assert not in_write_tx
        return {"id": sid, "location": {"directory": "/native/notice-context"}}

    def _stub_models(*, directory: str) -> list[dict[str, Any]]:
        assert directory == "/native/notice-context"
        model_calls.append(in_write_tx)
        return [
            {"providerID": "xai", "id": "grok-4.7", "limit": {"context": 500000, "output": 65536}},
            {"providerID": "openai", "id": "gpt-6.2-sol", "limit": {"context": 1050000, "input": 922000, "output": 128000}},
        ]

    monkeypatch.setattr(oc_client, "oc_recent_messages", _stub_recent)
    monkeypatch.setattr(oc_client, "oc_session", _stub_session)
    monkeypatch.setattr(oc_client, "oc_models", _stub_models)

    def _run_cli(payload: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps(payload)))
        rc = oc_room.main(
            ["report-turn-failure", "--json", "--db", str(db_path)],
            env={"OPENCODE_SESSION_ID": payload["session_id"]},
        )
        return rc, json.loads(capsys.readouterr().out)

    # 1. Standing Grok session: limit.context (500000), cache.write included (499156 / 500000 = 99.8%).
    rc1, ans1 = _run_cli(
        {
            "session_id": "ses_enr_grok",
            "event_id": "evt_enr_grok_1",
            "created_ms": 1797612442000,
            "error": {"type": "provider.invalid-request", "message": "input_too_large", "status": 400, "retry_after_ms": None},
        }
    )
    assert rc1 == 0 and ans1["ok"] is True and ans1["data"]["emitted"] is True
    assert ans1["data"]["notices"][0]["key"] == "turn-error:ses_enr_grok:evt_enr_grok_1:role:primary"

    # 2. Conductor Sol session: limit.input < limit.context (922000), 620000 / 922000 = 67.2%.
    rc2, ans2 = _run_cli(
        {
            "session_id": "ses_enr_sol",
            "event_id": "evt_enr_sol_1",
            "created_ms": 1797612510000,
            "error": {"type": "provider.rate-limit", "message": "rate limited", "status": 429, "retry_after_ms": 5000},
        }
    )
    assert rc2 == 0 and ans2["ok"] is True and ans2["data"]["emitted"] is True
    assert ans2["data"]["notices"][0]["key"] == "turn-error:ses_enr_sol:evt_enr_sol_1:role:inbox"

    # Prove native reads ran strictly off-transaction with bounded assistant-only Room.opencode_live_context call.
    assert recent_calls == [
        ("ses_enr_grok", 10, "assistant", False),
        ("ses_enr_sol", 10, "assistant", False),
    ]
    assert model_calls == [False, False]

    check_store = Store.open(db_path, create=False)
    try:
        grok_body = check_store.read(
            "SELECT body FROM messages WHERE key = ?",
            ("turn-error:ses_enr_grok:evt_enr_grok_1:role:primary",),
        )[0]["body"]
        assert "last measured context: 499156 / 500000 (99.8%) · model: xai/grok-4.7" in grok_body
        assert "Split A enrichment pending" not in grok_body

        sol_body = check_store.read(
            "SELECT body FROM messages WHERE key = ?",
            ("turn-error:ses_enr_sol:evt_enr_sol_1:role:inbox",),
        )[0]["body"]
        assert "last measured context: 620000 / 922000 (67.2%) · model: openai/gpt-6.2-sol" in sol_body
        assert "Split A enrichment pending" not in sol_body

        # Stored OpenCode context columns MUST remain strictly NULL (zero stored mirror).
        for sid in ("ses_enr_grok", "ses_enr_sol"):
            srow = check_store.read(
                "SELECT model, context_tokens, context_window, context_at FROM sessions WHERE id = ?",
                (sid,),
            )[0]
            assert (srow["model"], srow["context_tokens"], srow["context_window"], srow["context_at"]) == (
                None,
                None,
                None,
                None,
            )
    finally:
        check_store.close()


def test_oc_room_report_turn_failure_honest_unknown_and_read_failure_never_block_emission(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str],
) -> None:
    """Real-owner unknown/failure enrichment: transport failure, absent tokens, missing model, Room error, and exception still emit with honest not-known reason."""
    store = _open_store(tmp_path)
    db_path = tmp_path / "engine.sqlite3"
    try:
        with store.write("state") as tx:
            _seed_session(tx, "ses_unk_1", engine="opencode", role="standing", seat="role:inbox", holds_seat=1)
    finally:
        store.close()

    def _run_event(event_id: str) -> tuple[int, dict[str, Any], str]:
        payload = {
            "session_id": "ses_unk_1",
            "event_id": event_id,
            "created_ms": 1797612600000,
            "error": {"type": "provider.error", "message": "upstream failure", "status": 502, "retry_after_ms": None},
        }
        monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps(payload)))
        rc = oc_room.main(
            ["report-turn-failure", "--json", "--db", str(db_path)],
            env={"OPENCODE_SESSION_ID": "ses_unk_1"},
        )
        ans = json.loads(capsys.readouterr().out)
        verify_store = Store.open(db_path, create=False)
        try:
            body = verify_store.read(
                "SELECT body FROM messages WHERE key = ?",
                (f"turn-error:ses_unk_1:{event_id}:role:primary",),
            )[0]["body"]
        finally:
            verify_store.close()
        return rc, ans, body

    # 1. oc_recent_messages raises transport error -> Room.opencode_live_context returns not_known; notice still emits.
    def _fail_recent(sid: str, *, n: int = 10, type: str | None = None) -> list[dict[str, Any]]:
        raise RuntimeError("opencode loopback refused")

    monkeypatch.setattr(oc_client, "oc_recent_messages", _fail_recent)
    monkeypatch.setattr(oc_client, "oc_models", lambda: [])
    rc1, ans1, body1 = _run_event("evt_unk_transport")
    assert rc1 == 0 and ans1["ok"] is True and ans1["data"]["emitted"] is True
    assert "last measured context: not known (oc_recent_messages failed: opencode loopback refused)" in body1
    assert "Split A enrichment pending" not in body1

    # 2. Only errored assistant frames with tokens=None -> honest absence reason (zero fabricated zeros).
    monkeypatch.setattr(
        oc_client,
        "oc_recent_messages",
        lambda sid, *, n=10, type=None: [
            {
                "id": "msg_only_err",
                "type": "assistant",
                "finish": "error",
                "model": {"providerID": "xai", "id": "grok-4.7"},
                "time": {"created": 1797612600000, "completed": 1797612601000},
                "tokens": None,
            }
        ],
    )
    rc2, ans2, body2 = _run_event("evt_unk_notokens")
    assert rc2 == 0 and ans2["ok"] is True and ans2["data"]["emitted"] is True
    assert "last measured context: not known (no completed assistant message with valid tokens in recent 10 assistant messages)" in body2
    assert "Split A enrichment pending" not in body2

    # 3. Valid assistant frame but live oc_models() omits exact (providerID, id) -> honest model-omission reason.
    monkeypatch.setattr(oc_client, "oc_session", lambda sid: {
        "id": sid, "location": {"directory": "/native/notice-context"},
    })
    monkeypatch.setattr(
        oc_client,
        "oc_recent_messages",
        lambda sid, *, n=10, type=None: [
            {
                "id": "msg_ok_nomodel",
                "type": "assistant",
                "finish": "stop",
                "model": {"providerID": "xai", "id": "grok-4.7"},
                "time": {"created": 1797612600000, "completed": 1797612601000},
                "tokens": {"input": 1000, "output": 100, "reasoning": 0, "cache": {"read": 2000, "write": 50}},
            }
        ],
    )
    monkeypatch.setattr(oc_client, "oc_models", lambda *, directory: [])
    rc3, ans3, body3 = _run_event("evt_unk_omitted_model")
    assert rc3 == 0 and ans3["ok"] is True and ans3["data"]["emitted"] is True
    assert "last measured context: not known (live GET /api/model omits exact ('xai', 'grok-4.7'))" in body3

    # 4. Typed Room error envelope (ok=False) from Room.opencode_live_context -> honest not-known, notice still emits.
    monkeypatch.setattr(
        Room,
        "opencode_live_context",
        lambda self, sid, *, before=None: {
            "ok": False,
            "code": "unknown_coverage",
            "message": "reader floor mismatch",
            "error": {"code": "unknown_coverage", "message": "reader floor mismatch"},
        },
    )
    rc4, ans4, body4 = _run_event("evt_unk_room_err")
    assert rc4 == 0 and ans4["ok"] is True and ans4["data"]["emitted"] is True
    assert "last measured context: not known (unknown_coverage: reader floor mismatch)" in body4

    # 5. Unexpected exception escaping Room.opencode_live_context -> caught, honest not-known, notice still emits.
    def _boom_context(self: Room, sid: str, *, before: str | None = None) -> dict[str, Any]:
        raise RuntimeError("unexpected live context boom")

    monkeypatch.setattr(Room, "opencode_live_context", _boom_context)
    rc5, ans5, body5 = _run_event("evt_unk_exc")
    assert rc5 == 0 and ans5["ok"] is True and ans5["data"]["emitted"] is True
    assert "last measured context: not known (Room.opencode_live_context failed: unexpected live context boom)" in body5


def test_f1_x13_single_emitter_routing_close_fence_and_replay(tmp_path: Path) -> None:
    """F1 x13_hook uses messages.emit_turn_failure_notice with same-tx committed-close fence, :<target> key, and F6 X14 wake."""
    store = _open_store(tmp_path)
    x13 = dict(identity.load_extension_fillers().hooks_for("X13"))["F1"]
    try:
        with store.write(start_write_modules()) as tx:
            _seed_program(tx, "[ap:PX13A]", lifecycle="open")
            _seed_session(tx, "cc_primary", engine="claude", role="manager", seat="role:primary", holds_seat=1, generation=1, spool="/tmp/p.bin", pid=10, pid_start=1)
            _seed_session(tx, "cc_standing", engine="claude", role="standing", seat="role:desk", holds_seat=1, generation=1, spool="/tmp/s.bin", pid=11, pid_start=1)
            _seed_session(tx, "cc_cond", engine="claude", role="conductor", program="[ap:PX13A]", seat="program:[ap:PX13A]", holds_seat=1, generation=1, spool="/tmp/c.bin", pid=12, pid_start=1)
            _seed_session(tx, "cc_worker_p", engine="claude", role="worker", program="[ap:PX13A]", parent="cc_cond", generation=1, spool="/tmp/wp.bin", pid=13, pid_start=1)
            _seed_session(tx, "cc_worker_u", engine="claude", role="worker", generation=1, spool="/tmp/wu.bin", pid=14, pid_start=1)
            # [ap:40QKKD] rev 5 §2.1/§5.3: Claude ended_by_act is stop_act_generation == generation.
            _seed_session(tx, "cc_closed", engine="claude", role="conductor", program="[ap:PX13A]", seat="program:[ap:PX13A]", holds_seat=0, generation=1, spool="/tmp/cl.bin", pid=15, pid_start=1, live_state="stopped", stop_act_generation=1)

            now = 1700000100.0
            expected_tick = f"at:{(int(now) // 300 + 1) * 300}"

            # 1. Standing Claude seat -> role:primary (wake=now)
            state_sessions.record_output(
                tx, session="cc_standing", spool_generation=1, spool_path="/tmp/s.bin", read_offset=50,
                wire_refusal={"offset": 50, "summary": "five_hour_rejected"}, now=now,
            )
            r_stand = tx.execute("SELECT key, \"to\", wake FROM messages WHERE key = 'claude-refusal:cc_standing:1:50:role:primary'").fetchone()
            assert r_stand is not None and r_stand["to"] == "role:primary" and r_stand["wake"] == "now"

            # 2. Conductor Claude seat -> role:inbox (wake=at:<5-min tick> via F6 X14)
            state_sessions.record_output(
                tx, session="cc_cond", spool_generation=1, spool_path="/tmp/c.bin", read_offset=60,
                wire_refusal={"offset": 60, "summary": "weekly_rejected"}, now=now,
            )
            r_cond = tx.execute("SELECT key, \"to\", wake FROM messages WHERE key = 'claude-refusal:cc_cond:1:60:role:inbox'").fetchone()
            assert r_cond is not None and r_cond["to"] == "role:inbox" and r_cond["wake"] == expected_tick

            # 3. Worker with Conductor parent -> program:[ap:PX13A]
            state_sessions.record_output(
                tx, session="cc_worker_p", spool_generation=1, spool_path="/tmp/wp.bin", read_offset=70,
                wire_refusal={"offset": 70, "summary": "rejected"}, now=now,
            )
            r_wp = tx.execute("SELECT key, \"to\", wake FROM messages WHERE key = 'claude-refusal:cc_worker_p:1:70:program:[ap:PX13A]'").fetchone()
            assert r_wp is not None and r_wp["to"] == "program:[ap:PX13A]" and r_wp["wake"] == "now"

            # 4. Unparented worker -> role:primary
            state_sessions.record_output(
                tx, session="cc_worker_u", spool_generation=1, spool_path="/tmp/wu.bin", read_offset=80,
                wire_refusal={"offset": 80, "summary": "rejected"}, now=now,
            )
            r_wu = tx.execute("SELECT key, \"to\" FROM messages WHERE key = 'claude-refusal:cc_worker_u:1:80:role:primary'").fetchone()
            assert r_wu is not None and r_wu["to"] == "role:primary"

            # 5. role:primary -> zero notices (no self-loop)
            res_prim = x13(tx, session="cc_primary", generation=1, read_offset=90, wire_refusal={"offset": 90, "summary": "rejected"}, now=now)
            assert res_prim["emitted"] == [] and res_prim["sent"] is False and res_prim["duplicate"] is False

            # 6. Closed Claude session -> read_offset still advances under R32-1, ZERO refusal notices emitted!
            ro_closed = state_sessions.record_output(
                tx, session="cc_closed", spool_generation=1, spool_path="/tmp/cl.bin", read_offset=256,
                wire_refusal={"offset": 256, "summary": "late_refusal"}, now=now,
            )
            assert ro_closed["updated"] is True
            assert tx.execute("SELECT read_offset FROM sessions WHERE id = 'cc_closed'").fetchone()["read_offset"] == 256
            assert tx.execute("SELECT key FROM messages WHERE key LIKE 'claude-refusal:cc_closed:%'").fetchall() == []

            # 7. Absent session row -> zero notices emitted.
            res_absent = x13(tx, session="cc_missing", generation=1, read_offset=10, wire_refusal={"offset": 10, "summary": "nope"}, now=now)
            assert res_absent["emitted"] == [] and res_absent["sent"] is False and res_absent["duplicate"] is False

            # 8. Replay same (session, generation, offset) -> duplicate=True, zero duplicate rows.
            dup = x13(tx, session="cc_worker_u", generation=1, read_offset=80, wire_refusal={"offset": 80, "summary": "rejected"}, now=now)
            assert dup["sent"] is False and dup["duplicate"] is True and dup["key"] == "claude-refusal:cc_worker_u:1:80:role:primary"
            assert tx.execute("SELECT COUNT(*) AS c FROM messages WHERE key = 'claude-refusal:cc_worker_u:1:80:role:primary'").fetchone()["c"] == 1
    finally:
        store.close()


def test_static_ast_single_emitter_and_zero_forbidden_shortcuts() -> None:
    """Negative postconditions ([ap:J00SUI] §5.3, [ap:6H8PMU] §6.3 #5): single emitter, zero direct X13 insert, zero deadlines import."""
    # 1. fillers.py::x13_hook must NOT call insert_message directly or hardcode "role:inbox".
    fillers_src = (_SCRIPTS / "engine" / "login" / "fillers.py").read_text(encoding="utf-8")
    fillers_tree = ast.parse(fillers_src)
    x13_nodes = [n for n in ast.walk(fillers_tree) if isinstance(n, ast.FunctionDef) and n.name == "x13_hook"]
    assert len(x13_nodes) == 1
    x13_node = x13_nodes[0]
    called_attrs = {
        n.func.attr for n in ast.walk(x13_node) if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute)
    }
    string_literals = {
        n.value for n in ast.walk(x13_node) if isinstance(n, ast.Constant) and isinstance(n.value, str)
    }
    assert "insert_message" not in called_attrs
    assert "_insert_message_impl" not in called_attrs
    assert "execute" not in called_attrs
    assert "emit_turn_failure_notice" in called_attrs
    assert "role:inbox" not in string_literals

    # 2. sessions.py::record_output must NOT call _insert_message_impl directly (must delegate to emit_turn_failure_notice).
    sessions_src = (_SCRIPTS / "engine" / "state" / "sessions.py").read_text(encoding="utf-8")
    sessions_tree = ast.parse(sessions_src)
    ro_nodes = [n for n in ast.walk(sessions_tree) if isinstance(n, ast.FunctionDef) and n.name == "record_output"]
    assert len(ro_nodes) == 1
    ro_calls = {
        n.func.attr for n in ast.walk(ro_nodes[0]) if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute)
    }
    assert "_insert_message_impl" not in ro_calls
    assert "insert_message" not in ro_calls
    assert "emit_turn_failure_notice" in ro_calls

    # 3. messages.py must NOT import deadlines/supervision or reference reporting_seat_for / _seat_has_open_holder ([ap:CP00IK] Fails 2 & 3).
    messages_src = (_SCRIPTS / "engine" / "state" / "messages.py").read_text(encoding="utf-8")
    messages_tree = ast.parse(messages_src)
    imported_modules: set[str] = set()
    for node in ast.walk(messages_tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                imported_modules.add(alias.name)
        elif isinstance(node, ast.ImportFrom):
            if node.module:
                imported_modules.add(node.module)
            for alias in node.names:
                imported_modules.add(alias.name)
    assert not any("supervision" in mod or "deadlines" in mod for mod in imported_modules)
    assert "reporting_seat_for" not in messages_src
    assert "_seat_has_open_holder" not in messages_src

    # 4. oc_room.py::_report_turn_failure MUST call room.opencode_live_context directly with zero hasattr shim or direct oc_client reader.
    oc_room_src = (_SCRIPTS / "oc_room.py").read_text(encoding="utf-8")
    oc_room_tree = ast.parse(oc_room_src)
    rtf_nodes = [n for n in ast.walk(oc_room_tree) if isinstance(n, ast.FunctionDef) and n.name == "_report_turn_failure"]
    assert len(rtf_nodes) == 1
    rtf_node = rtf_nodes[0]
    rtf_attr_calls = {
        n.func.attr for n in ast.walk(rtf_node) if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute)
    }
    rtf_name_calls = {
        n.func.id for n in ast.walk(rtf_node) if isinstance(n, ast.Call) and isinstance(n.func, ast.Name)
    }
    assert "opencode_live_context" in rtf_attr_calls
    assert "oc_recent_messages" not in rtf_attr_calls
    assert "oc_models" not in rtf_attr_calls
    assert "hasattr" not in rtf_name_calls
    assert "getattr" not in rtf_name_calls
