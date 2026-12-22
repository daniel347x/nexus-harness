"""Range 2A real-owner tests for delivery-aware recipient disposition, Room.ask_obligation,
stored reply_to correlation, and CLI/engage convergence ([ap:TDTYRZ] rev 4).

Covers R2.1-R2.3 and R2.5-R2.9 over real Store / Room / Mail / MailWorker / sessions /
oc_steer / oc_ask / oc_room / oc_engage owners. Does NOT test deferred Range 2B (R2.4
Mail.step program-blocked: notice) or Range 4 Desk.commit_ruling changes; seeds
authoritative recorded rulings directly into desk_rulings where needed for B2 precedence.
"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
import sys
from typing import Any

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))

import oc_ask  # noqa: E402
import oc_engage  # noqa: E402
import oc_room  # noqa: E402
import oc_steer  # noqa: E402
from engine import identity  # noqa: E402
from engine.desk import schema as desk_schema  # noqa: E402
from engine.msg import vocab, worker  # noqa: E402
from engine.msg.store import Mail  # noqa: E402
from engine.room import Room  # noqa: E402
from engine.state import (  # noqa: E402
    VALID_EXTENSION_INTERFACES,
    cutover,
    messages as state_messages,
    process as state_process,
    sessions as state_sessions,
)
from engine.store import Store  # noqa: E402


def _sha256(secret: str) -> str:
    return hashlib.sha256(secret.encode("utf-8")).hexdigest()


def _setup_fake_proc(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    *,
    alive_pids: tuple[tuple[int, int], ...] = ((7701, 8801),),
    boot_id: str = "boot-r2a-1",
) -> str:
    fake_proc = tmp_path / "proc"
    fake_proc.mkdir(exist_ok=True)
    fake_boot = tmp_path / "boot_id"
    fake_boot.write_text(boot_id + "\n", encoding="utf-8")
    for pid, pid_start in alive_pids:
        pdir = fake_proc / str(pid)
        pdir.mkdir(exist_ok=True)
        stat_line = f"{pid} (agent) S " + "0 " * 18 + f"{pid_start}\n"
        (pdir / "stat").write_text(stat_line, encoding="utf-8")
    monkeypatch.setattr(state_process, "PROC", fake_proc)
    monkeypatch.setattr(state_process, "BOOT_ID_PATH", fake_boot)
    return boot_id


def _open_store(tmp_path: Path, name: str = "r2a.sqlite3") -> Store:
    store = Store.open(tmp_path / name, create=True)
    for _schema_name, ensure_fn in cutover.KEPT_SCHEMA_ENSURERS:
        ensure_fn(store)
    return store


def _seed_program(
    store: Store,
    prog_id: str,
    *,
    kind: str = "full",
    lifecycle: str | None = "open",
    title: str = "Range 2A Program",
) -> None:
    with store.write("state") as tx:
        tx.execute(
            """INSERT INTO programs (id, kind, title, started_at, started_by, excluded_families, lifecycle)
               VALUES (?, ?, ?, 1000.0, 'ses_seed', '[]', ?)""",
            (prog_id, kind, title, lifecycle),
        )


def _seed_purged(store: Store, sid: str, *, engine: str = "opencode") -> None:
    with store.write("purge") as tx:
        tx.execute(
            "INSERT OR REPLACE INTO purges (target, engine, state, members_json) VALUES (?, ?, 'purged', '[]')",
            (sid, engine),
        )


def _seed_session(
    store: Store,
    sid: str,
    *,
    engine: str = "opencode",
    role: str = "worker",
    program: str | None = None,
    socket: str | None = None,
    seat: str | None = None,
    seat_number: int | None = None,
    holds_seat: int = 0,
    seat_input: int | None = None,
    covered_seq: int = 0,
    live_state: str = "running",
    stop_act_generation: int | None = None,
    generation: int | None = None,
    pid: int | None = None,
    pid_start: int | None = None,
    boot_id: str | None = None,
    model: str | None = None,
    requested_model: str | None = None,
    context_tokens: int | None = None,
    context_window: int | None = None,
    context_at: float | None = None,
    context_target: float | None = None,
) -> dict[str, str]:
    eff_gen = generation if generation is not None else (1 if engine in ("claude", "antigravity") else None)
    eff_stop_gen = (
        stop_act_generation
        if stop_act_generation is not None
        else (eff_gen if live_state == "stopped" and engine in ("claude", "antigravity") else None)
    )
    secret = f"sec-{sid}" if engine in ("claude", "antigravity") else None
    bhash = _sha256(secret) if secret else None
    run_dir = "/tmp/run-r2a" if engine in ("claude", "antigravity") else None

    with store.write("state") as tx:
        tx.execute(
            """INSERT INTO sessions (
                id, engine, program, socket, parent, role,
                model, requested_model,
                generation, pid, pid_start, boot_id, binding_sha256, run_dir,
                seat, seat_number, holds_seat, seat_input, covered_seq,
                context_tokens, context_window, context_at, context_target,
                started_at, live_state, stop_act_generation, last_activity_at, program_kind, close_on_done
            ) VALUES (?, ?, ?, ?, NULL, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 1000.0, ?, ?, 1000.0, ?, 0)""",
            (
                sid,
                engine,
                program,
                socket,
                role,
                model,
                requested_model or model,
                eff_gen,
                pid,
                pid_start,
                boot_id,
                bhash,
                run_dir,
                seat,
                seat_number,
                holds_seat,
                seat_input,
                covered_seq,
                context_tokens,
                context_window,
                context_at,
                context_target,
                live_state,
                eff_stop_gen,
                "program" if program else "freestanding",
            ),
        )

    if engine == "claude":
        return {
            "CC_CONTEXT_EXECUTION_ID": sid,
            "CC_CONTEXT_GENERATION": str(eff_gen or 1),
            "CC_CONTEXT_BINDING": secret or "",
        }
    if engine == "antigravity":
        return {
            "AGY_CONTEXT_EXECUTION_ID": sid,
            "AGY_CONTEXT_GENERATION": str(eff_gen or 1),
            "AGY_CONTEXT_BINDING": secret or "",
        }
    return {"OPENCODE_SESSION_ID": sid}


def _seed_passed_seat_input(store: Store, sid: str, to_addr: str, *, key: str, replied_at: float | None = 1005.0) -> int:
    with store.write("state") as tx:
        m1, _ = state_messages.insert_message(
            tx, key=key, kind="steer", sender="engine", to=to_addr, body="M1 startup", delivery="steer"
        )
        tx.execute(
            "UPDATE messages SET state = 'passed', passed_to = ?, generation = 1, passed_seq = 1, passed_at = 1001.0, replied_at = ? WHERE id = ?",
            (sid, replied_at, m1["id"]),
        )
        tx.execute("UPDATE sessions SET seat_input = ? WHERE id = ?", (m1["id"], sid))
    return int(m1["id"])


def _seed_recorded_ruling(
    store: Store,
    *,
    run_id: str,
    ruling_id: str,
    root_message_id: int,
    state: str = "active",
    found_answer_id: int | None = None,
) -> None:
    with store.write("desk") as tx:
        tx.execute(
            """INSERT OR IGNORE INTO desk_runs (
                run_id, desk_label, desk_session, dispatcher, state, m1_message_id, started_at, legacy_imported
            ) VALUES (?, 'Desk-900', 'ses_desk_run', 'ses_desk', 'finished', 1, 1000.0, 0)""",
            (run_id,),
        )
        seq = int(tx.execute("SELECT COALESCE(MAX(updated_seq), 0) + 1 FROM desk_rulings").fetchone()[0])
        tx.execute(
            """INSERT INTO desk_rulings (
                ruling_id, run_id, item_ref, outcome, state, authority_rev, authority_actor,
                written_at_ms, written_day, root_message_id, deliver,
                answer_message_id, found_answer_id, ruling_message_id,
                legacy_imported, updated_seq, updated_at_ms
            ) VALUES (?, ?, ?, 'settled', ?, 1, 'desk', 1797600000000, '2026-12-18', ?, 'recorded',
                      NULL, ?, NULL, 0, ?, 1797600000000)""",
            (ruling_id, run_id, f"M-{root_message_id}", state, root_message_id, found_answer_id, seq),
        )


# ------------------------------------------------------------------ R2.1


def test_room_recipient_disposition_delivery_aware_and_closed_absent_holders(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """R2.1: Room.recipient_disposition covers full lifecycle truth table, 38d5b2e59 Neon matrix,
    scheduled_period_s, orthogonal last_turn_failed advisory, and typed errors."""
    boot_id = _setup_fake_proc(tmp_path, monkeypatch, alive_pids=((7701, 8801),))
    store = _open_store(tmp_path, "r21.sqlite3")
    try:
        # Programs across lifecycle / holder states
        _seed_program(store, "[ap:P21CLS]", lifecycle="open")
        _seed_session(
            store,
            "ses_stopped_oc",
            engine="opencode",
            role="conductor",
            program="[ap:P21CLS]",
            seat="program:[ap:P21CLS]",
            seat_number=1,
            holds_seat=1,
            live_state="stopped",
        )
        _seed_passed_seat_input(store, "ses_stopped_oc", "program:[ap:P21CLS]", key="m1:stopped_oc")

        _seed_program(store, "[ap:P21STP]", lifecycle="open")
        _seed_session(
            store,
            "cc-stopped-cond",
            engine="claude",
            role="conductor",
            program="[ap:P21STP]",
            seat="program:[ap:P21STP]",
            seat_number=1,
            holds_seat=1,
            pid=7701,
            pid_start=8801,
            boot_id=boot_id,
            live_state="stopped",
        )
        _seed_passed_seat_input(store, "cc-stopped-cond", "program:[ap:P21STP]", key="m1:stopped_cc")

        _seed_program(store, "[ap:P21DEL]", lifecycle="open")
        _seed_session(
            store,
            "ses_del_oc",
            engine="opencode",
            role="conductor",
            program="[ap:P21DEL]",
            seat="program:[ap:P21DEL]",
            seat_number=1,
            holds_seat=1,
            live_state="stopped",
        )
        _seed_purged(store, "ses_del_oc", engine="opencode")

        _seed_program(store, "[ap:P21NOH]", lifecycle="open")
        _seed_program(store, "[ap:P21SEA]", lifecycle="sealed")
        _seed_program(store, "[ap:P21NUL]", lifecycle=None)
        _seed_program(store, "[ap:P21OPN]", lifecycle="open")
        _seed_session(
            store,
            "ses_open_oc",
            engine="opencode",
            role="conductor",
            program="[ap:P21OPN]",
            seat="program:[ap:P21OPN]",
            seat_number=2,
            holds_seat=1,
            model="openai/gpt-6.1-sol",
            context_tokens=50_000,
            context_window=872_000,
        )
        _seed_passed_seat_input(store, "ses_open_oc", "program:[ap:P21OPN]", key="m1:open_oc")

        # Standing seat with stopped holder (role:primary) and unheld scheduled seat (role:inbox)
        _seed_session(
            store,
            "cc-pri-stopped",
            engine="claude",
            role="manager",
            seat="role:primary",
            seat_number=500,
            holds_seat=1,
            pid=7701,
            pid_start=8801,
            boot_id=boot_id,
            live_state="stopped",
        )

        # Direct sessions: purged, claude gone, claude not known, awaiting first input, Neon delivery matrix, Neon reply_error
        _seed_session(store, "ses_direct_del", engine="opencode", live_state="stopped")
        _seed_purged(store, "ses_direct_del", engine="opencode")
        _seed_session(
            store, "cc-gone", engine="claude", pid=99999, pid_start=1111, boot_id=boot_id
        )
        _seed_session(store, "cc-nk", engine="claude", pid=None, pid_start=None, boot_id=boot_id)
        _seed_program(store, "[ap:P21AW1]", lifecycle="open")
        _seed_session(
            store,
            "ses_await_m1",
            engine="opencode",
            role="conductor",
            program="[ap:P21AW1]",
            seat="program:[ap:P21AW1]",
            seat_number=1,
            holds_seat=1,
            seat_input=None,
        )

        # Neon 1: busy with passed unreplied prompt (replied_at IS NULL)
        _seed_session(
            store,
            "agy-busy",
            engine="antigravity",
            pid=7701,
            pid_start=8801,
            boot_id=boot_id,
            model="antigravity/gemini-4-neon",
        )
        with store.write("state") as tx:
            m_b, _ = state_messages.insert_message(
                tx, key="agy-busy-p1", kind="steer", sender="ses_open_oc", to="agy-busy", body="work", delivery="steer"
            )
            tx.execute(
                "UPDATE messages SET state = 'passed', passed_to = 'agy-busy', generation = 1, passed_seq = 1, replied_at = NULL WHERE id = ?",
                (m_b["id"],),
            )

        # Neon 2: prior uncertain state='not known' on current generation
        _seed_session(
            store,
            "agy-uncertain",
            engine="antigravity",
            pid=7701,
            pid_start=8801,
            boot_id=boot_id,
        )
        with store.write("state") as tx:
            m_u, _ = state_messages.insert_message(
                tx, key="agy-unc-1", kind="steer", sender="ses_open_oc", to="agy-uncertain", body="unc", delivery="steer"
            )
            tx.execute(
                "UPDATE messages SET state = 'not known', passed_to = 'agy-uncertain', generation = 1, marked_at = 1010.0 WHERE id = ?",
                (m_u["id"],),
            )

        # Neon 3: in-flight state='passing' on current generation
        _seed_session(
            store,
            "agy-passing",
            engine="antigravity",
            pid=7701,
            pid_start=8801,
            boot_id=boot_id,
        )
        with store.write("state") as tx:
            m_p, _ = state_messages.insert_message(
                tx, key="agy-pass-1", kind="steer", sender="ses_open_oc", to="agy-passing", body="ing", delivery="steer"
            )
            tx.execute(
                "UPDATE messages SET state = 'passing', passed_to = 'agy-passing', generation = 1, marked_at = 1010.0 WHERE id = ?",
                (m_p["id"],),
            )

        # Neon 4: idle with latest current-gen reply_error IS NOT NULL -> deliverable + advisories=['last_turn_failed']
        _seed_session(
            store,
            "agy-err",
            engine="antigravity",
            pid=7701,
            pid_start=8801,
            boot_id=boot_id,
        )
        with store.write("state") as tx:
            m_e, _ = state_messages.insert_message(
                tx, key="agy-err-1", kind="steer", sender="ses_open_oc", to="agy-err", body="err", delivery="steer"
            )
            tx.execute(
                "UPDATE messages SET state = 'passed', passed_to = 'agy-err', generation = 1, passed_seq = 1, "
                "replied_at = 1020.0, reply_error = 'provider timeout' WHERE id = ?",
                (m_e["id"],),
            )

        # Avoid live OpenCode HTTP probes while simulating idle display
        monkeypatch.setattr("engine.room._read_opencode_active", lambda: set())
        monkeypatch.setattr("oc_client.oc_recent_messages", lambda _sid, *, n=20, type=None: [])
        monkeypatch.setattr("oc_client.oc_models", lambda: [])

        room = Room.over(store)

        # Stopped OpenCode program holder stays deliverable (pass_one marks it running before oc_prompt)
        r_cls = room.recipient_disposition("program:[ap:P21CLS]", delivery="steer", live=True)
        assert r_cls["ok"] is True
        d_cls = r_cls["data"]
        assert d_cls["disposition"] == "deliverable"
        assert d_cls["deliverable_now"] is True
        assert d_cls["action_needed"] == "none"
        assert d_cls["holder"] == "ses_stopped_oc"
        assert d_cls["holder_state"]["live_state"] == "stopped"
        assert d_cls["scheduled_period_s"] is None

        # Stopped Claude program holder holds for wake
        r_stp = room.recipient_disposition("program:[ap:P21STP]", delivery="steer", live=True)
        assert r_stp["ok"] is True
        d_stp = r_stp["data"]
        assert d_stp["disposition"] == "stopped"
        assert d_stp["deliverable_now"] is False
        assert d_stp["action_needed"] == "wake"
        assert d_stp["holder"] == "cc-stopped-cond"
        assert d_stp["holder_state"]["live_state"] == "stopped"
        assert d_stp["holder_state"]["ended_by_act"] is True

        # Purged program holder reports target_deleted
        r_del = room.recipient_disposition("program:[ap:P21DEL]", delivery="steer", live=True)
        assert r_del["ok"] is True
        assert r_del["data"]["disposition"] == "target_deleted"
        assert r_del["data"]["deliverable_now"] is False
        assert r_del["data"]["action_needed"] == "none"

        # Open program with no holder
        r_noh = room.recipient_disposition("program:[ap:P21NOH]")
        assert r_noh["ok"] is True
        assert r_noh["data"]["disposition"] == "no_holder"
        assert r_noh["data"]["deliverable_now"] is False
        assert r_noh["data"]["action_needed"] == "resume_required"
        assert r_noh["data"]["holder"] is None

        # Sealed program
        r_sea = room.recipient_disposition("program:[ap:P21SEA]")
        assert r_sea["ok"] is True
        assert r_sea["data"]["disposition"] == "program_sealed"
        assert r_sea["data"]["deliverable_now"] is False
        assert r_sea["data"]["action_needed"] == "reopen_and_resume"
        assert r_sea["data"]["program_lifecycle"] == "sealed"

        # Null lifecycle program
        r_nul = room.recipient_disposition("program:[ap:P21NUL]")
        assert r_nul["ok"] is True
        assert r_nul["data"]["disposition"] == "lifecycle_not_recorded"
        assert r_nul["data"]["action_needed"] == "declare_lifecycle"

        # Standing seats: scheduled role:inbox (300) vs role:primary (None)
        r_inb = room.recipient_disposition("role:inbox")
        assert r_inb["ok"] is True
        assert r_inb["data"]["disposition"] == "no_holder"
        assert r_inb["data"]["action_needed"] == "seat_recovery_or_launch"
        assert r_inb["data"]["scheduled_period_s"] == 300

        r_pri = room.recipient_disposition("role:primary")
        assert r_pri["ok"] is True
        assert r_pri["data"]["disposition"] == "stopped"
        assert r_pri["data"]["action_needed"] == "wake"
        assert r_pri["data"]["scheduled_period_s"] is None

        # Direct purged, Claude gone, Claude not known, awaiting first input, deliverable
        assert room.recipient_disposition("ses_direct_del")["data"]["disposition"] == "target_deleted"
        r_gone = room.recipient_disposition("cc-gone")
        assert r_gone["data"]["disposition"] == "stopped"
        assert r_gone["data"]["deliverable_now"] is False
        assert r_gone["data"]["action_needed"] == "wake"

        r_nk = room.recipient_disposition("cc-nk")
        assert r_nk["data"]["disposition"] == "process_not_known"
        assert r_nk["data"]["deliverable_now"] is None
        assert r_nk["data"]["action_needed"] == "inspect"

        r_aw = room.recipient_disposition("program:[ap:P21AW1]")
        assert r_aw["data"]["disposition"] == "awaiting_first_input"
        assert r_aw["data"]["deliverable_now"] is False
        assert r_aw["data"]["action_needed"] == "wait"

        r_opn = room.recipient_disposition("program:[ap:P21OPN]")
        assert r_opn["data"]["disposition"] == "deliverable"
        assert r_opn["data"]["deliverable_now"] is True
        assert r_opn["data"]["action_needed"] == "none"
        assert r_opn["data"]["advisories"] == []

        # Neon 38d5b2e59 delivery matrix
        r_b_steer = room.recipient_disposition("agy-busy", delivery="steer")
        assert r_b_steer["data"]["disposition"] == "deliverable"
        assert r_b_steer["data"]["deliverable_now"] is True
        assert r_b_steer["data"]["blocking_state"] is None
        assert r_b_steer["data"]["delivery"] == "steer"

        r_b_queue = room.recipient_disposition("agy-busy", delivery="queue")
        assert r_b_queue["data"]["disposition"] == "neon_prompt_open"
        assert r_b_queue["data"]["deliverable_now"] is False
        assert r_b_queue["data"]["blocking_state"] == "passed"
        assert r_b_queue["data"]["action_needed"] == "wait"
        assert r_b_queue["data"]["delivery"] == "queue"

        for dkind in ("steer", "queue"):
            ru = room.recipient_disposition("agy-uncertain", delivery=dkind)
            assert ru["data"]["disposition"] == "neon_prompt_open"
            assert ru["data"]["deliverable_now"] is False
            assert ru["data"]["blocking_state"] == "not known"
            assert ru["data"]["action_needed"] == "inspect"

            rp = room.recipient_disposition("agy-passing", delivery=dkind)
            assert rp["data"]["disposition"] == "neon_prompt_open"
            assert rp["data"]["deliverable_now"] is False
            assert rp["data"]["blocking_state"] == "passing"
            assert rp["data"]["action_needed"] == "wait"

        # Orthogonal advisory last_turn_failed NEVER blocks deliverability
        r_err = room.recipient_disposition("agy-err", delivery="steer")
        assert r_err["data"]["disposition"] == "deliverable"
        assert r_err["data"]["deliverable_now"] is True
        assert r_err["data"]["advisories"] == ["last_turn_failed"]

        # Typed errors: invalid delivery & missing program/session
        assert room.recipient_disposition("agy-busy", delivery="later")["code"] == "invalid_argument"
        assert room.recipient_disposition("agy-busy", delivery=None)["code"] == "invalid_argument"  # type: ignore[arg-type]
        assert room.recipient_disposition("program:[ap:NOPE01]")["code"] == "not_found"
        assert room.recipient_disposition("ses_missing_row")["code"] == "not_found"
    finally:
        store.close()


# ------------------------------------------------------------------ R2.2


def test_steer_ask_room_send_answer_surface_holder_closed_without_dropping_ruling(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """R2.2: oc_steer, oc_ask, oc_room._mail_send, oc_room._mail_answer surface holder_closed
    without dropping the ruling, preserve keyed retry & silence on passed keyed retry,
    and emit advisory-only program-holder context warning without refusing."""
    _setup_fake_proc(tmp_path, monkeypatch)
    monkeypatch.setattr("engine.room._read_opencode_active", lambda: set())
    monkeypatch.setattr(
        "oc_client.oc_recent_messages",
        lambda sid, *, n=20, type=None: (
            [
                {
                    "id": "msg_r22_ctx",
                    "type": "assistant",
                    "time": {"created": 1_797_353_999_000, "completed": 1_797_354_000_000},
                    "finish": "stop",
                    "model": {"providerID": "openai", "id": "gpt-6.1-sol"},
                    "tokens": {
                        "input": 700_000,
                        "output": 0,
                        "reasoning": 0,
                        "cache": {"read": 0, "write": 0},
                    },
                }
            ]
            if sid == "ses_cond_ctx" and type == "assistant"
            else []
        ),
    )
    monkeypatch.setattr(
        "oc_client.oc_models",
        lambda *, directory: [{"providerID": "openai", "id": "gpt-6.1-sol", "limit": {"context": 872_000}}],
    )
    monkeypatch.setattr("oc_client.oc_session", lambda sid: {
        "id": sid, "location": {"directory": "/native/mail-context"},
    })
    store = _open_store(tmp_path, "r22.sqlite3")
    try:
        mgr_env = _seed_session(
            store,
            "ses_mgr_r22",
            engine="opencode",
            role="manager",
            seat="role:primary",
            seat_number=510,
            holds_seat=1,
            socket="[ap:MGR510]",
        )
        _seed_program(store, "[ap:P22CLS]", lifecycle="open")
        _seed_session(
            store,
            "cc-cond-stp",
            engine="claude",
            role="conductor",
            program="[ap:P22CLS]",
            seat="program:[ap:P22CLS]",
            seat_number=1,
            holds_seat=1,
            live_state="stopped",
        )
        _seed_program(store, "[ap:P22NOH]", lifecycle="open")
        _seed_session(store, "ses_asker_del", engine="opencode", live_state="stopped")
        _seed_purged(store, "ses_asker_del", engine="opencode")
        # Program with open Conductor past its refusal line -> advisory context warning ONLY (never refuses!)
        _seed_program(store, "[ap:P22CTX]", lifecycle="open")
        _seed_session(
            store,
            "ses_cond_ctx",
            engine="opencode",
            role="conductor",
            program="[ap:P22CTX]",
            seat="program:[ap:P22CTX]",
            seat_number=1,
            holds_seat=1,
            model="openai/gpt-6.1-sol",
            context_tokens=700_000,
            context_window=872_000,
            context_at=1797354000.0,
        )
        _seed_passed_seat_input(store, "ses_cond_ctx", "program:[ap:P22CTX]", key="m1:cond_ctx")

        msg_file = tmp_path / "ruling.txt"
        msg_file.write_text("Dan approves shipping Range 2A.", encoding="utf-8")
        room = Room.over(store)

        # 1. oc_steer -> stopped Claude program holder: stores waiting + prints stopped wake notice
        ap_steer = oc_steer.build_parser()
        out_s1: list[str] = []
        args_s = ap_steer.parse_args(["[ap:P22CLS]", "--rules", "--key", "r22-k1", "--file", str(msg_file)])
        assert oc_steer._run_impl(args_s, store=store, env=mgr_env, out=out_s1.append) == 0
        assert any("state=waiting" in line for line in out_s1)
        assert any("is stopped; the session wakes to take it" in line and "cc-cond-stp" in line for line in out_s1)
        row_s = room.message_by_key("steer:ses_mgr_r22:r22-k1")["data"]
        assert row_s["state"] == "waiting"

        # 1b. oc_steer -> unheld program: stores waiting + prints ⚠️ no_holder + resume required
        out_noh: list[str] = []
        args_noh = ap_steer.parse_args(["[ap:P22NOH]", "--rules", "--key", "r22-noh", "--file", str(msg_file)])
        assert oc_steer._run_impl(args_noh, store=store, env=mgr_env, out=out_noh.append) == 0
        assert any("no_holder" in line and "resume required" in line for line in out_noh)

        # 2. Keyed retry while still waiting -> same disposition, zero duplicate message
        out_s2: list[str] = []
        assert oc_steer._run_impl(args_s, store=store, env=mgr_env, out=out_s2.append) == 0
        assert any("is stopped; the session wakes to take it" in line for line in out_s2)
        assert store.read("SELECT COUNT(*) AS n FROM messages WHERE key = 'steer:ses_mgr_r22:r22-k1'")[0]["n"] == 1

        # 3. Keyed retry AFTER message passed -> zero stale waiting/stopped warning!
        with store.write("state") as tx:
            tx.execute("UPDATE messages SET state = 'passed', passed_to = 'cc-cond-stp', passed_seq = 1 WHERE id = ?", (row_s["id"],))
        out_s3: list[str] = []
        assert oc_steer._run_impl(args_s, store=store, env=mgr_env, out=out_s3.append) == 0
        assert len(out_s3) == 1
        assert "is stopped" not in out_s3[0]

        # 4. oc_steer -> open program holder past its refusal line: advisory context warning ONLY (never refuses!)
        out_ctx: list[str] = []
        args_ctx = ap_steer.parse_args(["[ap:P22CTX]", "--rules", "--key", "r22-ctx", "--file", str(msg_file)])
        assert oc_steer._run_impl(args_ctx, store=store, env=mgr_env, out=out_ctx.append) == 0
        assert room.message_by_key("steer:ses_mgr_r22:r22-ctx")["ok"] is True
        assert any("context (advisory)" in line and "80%" in line and "70%" in line for line in out_ctx)

        # 5. oc_ask -> stopped Claude program holder (commit + keyed retry + passed keyed retry)
        ap_ask = oc_ask.build_parser()
        out_a1: list[str] = []
        args_a = ap_ask.parse_args(["[ap:P22CLS]", "--no-record", "--key", "a22-k1", "--file", str(msg_file)])
        assert oc_ask.ask(args_a, store=store, env=mgr_env, out=out_a1.append) == 0
        assert any("is stopped; the session wakes to take it" in line for line in out_a1)
        out_a2: list[str] = []
        assert oc_ask.ask(args_a, store=store, env=mgr_env, out=out_a2.append) == 0
        assert any("is stopped; the session wakes to take it" in line for line in out_a2)
        row_a = room.message_by_key("ask:ses_mgr_r22:a22-k1")["data"]
        with store.write("state") as tx:
            tx.execute("UPDATE messages SET state = 'passed', passed_to = 'cc-cond-stp', passed_seq = 2 WHERE id = ?", (row_a["id"],))
        out_a3: list[str] = []
        assert oc_ask.ask(args_a, store=store, env=mgr_env, out=out_a3.append) == 0
        assert len(out_a3) == 1 and "is stopped" not in out_a3[0]

        # 6. oc_room._mail_send -> stopped Claude program holder surfaces delivery_notice + recipient_disposition
        capsys.readouterr()
        res_send = oc_room._mail_send(
            room,
            {"to": "program:[ap:P22CLS]", "kind": "steer", "file": str(msg_file), "key": "rs-k1"},
            env=mgr_env,
        )
        assert res_send["ok"] is True
        assert res_send["data"]["state"] == "waiting"
        assert res_send["data"]["recipient_disposition"]["disposition"] == "stopped"
        assert res_send["data"]["delivery_notice"]["code"] == "stopped"
        assert "is stopped; the session wakes to take it" in capsys.readouterr().err

        # 7. oc_room._mail_answer -> ask whose sender is purged surfaces target_deleted
        with store.write("state") as tx:
            ask_del, _ = state_messages.insert_message(
                tx, key="ask-from-deleted", kind="ask", sender="ses_asker_del", to="role:primary", body="Q?", delivery="steer"
            )
        capsys.readouterr()
        res_ans = oc_room._mail_answer(room, {"target": f"M-{ask_del['id']}", "file": str(msg_file)}, env=mgr_env)
        assert res_ans["ok"] is True
        assert res_ans["data"]["recipient_disposition"]["disposition"] == "target_deleted"
        assert res_ans["data"]["delivery_notice"]["code"] == "target_deleted"
        assert "target_deleted" in capsys.readouterr().err
    finally:
        store.close()


# ------------------------------------------------------------------ R2.3


def test_engage_closed_opencode_conductor_is_not_live_and_opens_resume(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """R2.3: oc_engage uses Room.recipient_disposition(delivery='steer') + oc_claude.evaluate_context_guard;
    closed OpenCode Conductor with live shows='idle' is NOT live and opens resume;
    open busy Neon Conductor stays mid-turn/live with next-pause ask note & eb3bf2071 templates."""
    boot_id = _setup_fake_proc(tmp_path, monkeypatch, alive_pids=((7701, 8801),))
    monkeypatch.setattr("engine.room._read_opencode_active", lambda: set())
    monkeypatch.setattr("oc_client.oc_recent_messages", lambda _sid, *, n=20, type=None: [])
    monkeypatch.setattr("oc_client.oc_models", lambda: [])
    store = _open_store(tmp_path, "r23.sqlite3")
    try:
        # Stopped OpenCode Conductor whose live display shows 'idle' -> NOT live, shows stopped (wakes on mail)
        _seed_program(store, "[ap:P23CLS]", lifecycle="open", title="Stopped OpenCode Prog")
        _seed_session(
            store,
            "ses_p23_stopped",
            engine="opencode",
            role="conductor",
            program="[ap:P23CLS]",
            seat="program:[ap:P23CLS]",
            seat_number=10,
            holds_seat=1,
            model="openai/gpt-6.1-sol",
            live_state="stopped",
        )
        _seed_passed_seat_input(store, "ses_p23_stopped", "program:[ap:P23CLS]", key="m1:p23stp")

        # Purged OpenCode Conductor -> deleted, NOT live, opens resume
        _seed_program(store, "[ap:P23DEL]", lifecycle="open", title="Deleted OpenCode Prog")
        _seed_session(
            store,
            "ses_p23_del",
            engine="opencode",
            role="conductor",
            program="[ap:P23DEL]",
            seat="program:[ap:P23DEL]",
            seat_number=11,
            holds_seat=1,
            model="openai/gpt-6.1-sol",
            live_state="stopped",
        )
        _seed_purged(store, "ses_p23_del", engine="opencode")

        # Open busy Neon Conductor (passed unreplied prompt) + open worker past the Neon strong-landing line
        _seed_program(store, "[ap:P23NEO]", lifecycle="open", title="Busy Neon Prog")
        _seed_session(
            store,
            "agy-p23-cond",
            engine="antigravity",
            role="conductor",
            program="[ap:P23NEO]",
            seat="program:[ap:P23NEO]",
            seat_number=3,
            holds_seat=1,
            pid=7701,
            pid_start=8801,
            boot_id=boot_id,
            model="antigravity/gemini-4-neon",
            context_tokens=100_000,
            context_window=1_048_576,
        )
        _seed_passed_seat_input(store, "agy-p23-cond", "program:[ap:P23NEO]", key="m1:p23neo", replied_at=None)
        # Worker at 480_000 / 1_048_576: under old _room_context (45% < 95%) it looked roomy,
        # under oc_claude.evaluate_context_guard + context_profiles.json (effective window 500,000 -> 96% >= 95% strong-landing line)
        # it is past its strong-landing line, but refuse is null so it warns only and stays askable.
        _seed_session(
            store,
            "agy-p23-worker",
            engine="antigravity",
            role="worker",
            program="[ap:P23NEO]",
            socket="[ap:WK2301]",
            pid=7701,
            pid_start=8801,
            boot_id=boot_id,
            model="antigravity/gemini-4-neon",
            context_tokens=480_000,
            context_window=1_048_576,
        )

        room = Room.over(store)

        # Case 1a: Stopped OpenCode Conductor -> status='stopped (wakes on mail)', live=False, tell/offer closed, resume OPEN
        look_cls = oc_engage.read_program(room, "[ap:P23CLS]")
        assert look_cls["error"] is None
        assert look_cls["recipient_disposition"]["disposition"] == "deliverable"
        card_cls = oc_engage.build_card(look_cls)
        assert card_cls["conductor"]["status"] == "stopped (wakes on mail)"
        assert card_cls["conductor"]["live"] is False
        moves_cls = {m["move"]: m for m in card_cls["moves"]}
        assert moves_cls["tell"]["open"] is False
        assert moves_cls["offer"]["open"] is False
        assert moves_cls["resume"]["open"] is True
        assert "--variant ‹level›" in moves_cls["resume"]["command"]
        assert moves_cls["follow-up"]["open"] is True
        assert "launch" in moves_cls["follow-up"]["command"]

        # Case 1b: Purged Conductor -> disposition='target_deleted', status='deleted', live=False, resume OPEN
        look_del = oc_engage.read_program(room, "[ap:P23DEL]")
        assert look_del["error"] is None
        assert look_del["recipient_disposition"]["disposition"] == "target_deleted"
        card_del = oc_engage.build_card(look_del)
        assert card_del["conductor"]["status"] == "deleted"
        assert card_del["conductor"]["live"] is False
        moves_del = {m["move"]: m for m in card_del["moves"]}
        assert moves_del["tell"]["open"] is False
        assert moves_del["resume"]["open"] is True

        # Case 2: Open busy Neon Conductor -> deliverable, status='mid-turn', live=True, next-pause note intact;
        # Neon worker at 96% of the 500,000 supported window warns at its strong-landing line only:
        # null refuse keeps past False, states advice rather than a refusal, and leaves the worker askable.
        look_neo = oc_engage.read_program(room, "[ap:P23NEO]")
        assert look_neo["recipient_disposition"]["disposition"] == "deliverable"
        card_neo = oc_engage.build_card(look_neo)
        assert card_neo["conductor"]["status"] == "mid-turn"
        assert card_neo["conductor"]["live"] is True
        moves_neo = {m["move"]: m for m in card_neo["moves"]}
        assert moves_neo["ask"]["open"] is True
        assert "next native pause" in moves_neo["ask"]["note"]
        assert len(card_neo["workers"]) == 1
        neon_worker = card_neo["workers"][0]
        assert neon_worker["session"] == "agy-p23-worker"
        assert neon_worker["room"]["state"] == "warn"
        assert neon_worker["room"]["past"] is False
        assert neon_worker["room"]["refusal_line"] is None
        assert "96% of its window" in neon_worker["room"]["text"]
        assert "at its strong-landing line" in neon_worker["room"]["text"]
        assert "advice, not a refusal" in neon_worker["room"]["text"]
        assert "land-by" not in neon_worker["room"]["text"]
        assert "past its refusal" not in neon_worker["room"]["text"]
        assert neon_worker["askable"] is True

        # Numeric-refuse rows keep past=True and cite their refusal line in the view text.
        refused_view = oc_engage._guard_context_view(
            {
                "engine": "claude",
                "model": "claude-opus-5-5",
                "role": "worker",
                "context_tokens": 660_000,
                "context_window": 1_000_000,
                "context_at": 1797354000.0,
                "context_target": None,
            }
        )
        assert refused_view["state"] == "refuse"
        assert refused_view["past"] is True
        assert refused_view["refusal_line"] == 0.65
        assert refused_view["text"] == "66% of its window, past its refusal line 65%"
        assert "land-by" not in refused_view["text"]

        # Negative postcondition: _room_context deleted from oc_engage
        assert not hasattr(oc_engage, "_room_context")
    finally:
        store.close()


# ------------------------------------------------------------------ R2.5


def test_carry_preservation_waiting_ruling_and_uncovered_passed_mail_across_resume(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """R2.5: Waiting ruling stays waiting across holder close & delivers after successor M1;
    uncovered passed seat mail carries as carry:<id>; covered mail does NOT carry."""
    boot_id = _setup_fake_proc(tmp_path, monkeypatch)
    witness = {"pid": 7701, "pid_start": 8801, "boot_id": boot_id}
    no_halt = tmp_path / "no-halt.lock"
    store = _open_store(tmp_path, "r25.sqlite3")
    try:
        mgr_env = _seed_session(
            store, "ses_mgr_r25", engine="opencode", role="manager", seat="role:primary", seat_number=511, holds_seat=1
        )
        _seed_program(store, "[ap:P25CAR]", lifecycle="open")
        _seed_session(
            store,
            "ses_cond_001",
            engine="opencode",
            role="conductor",
            program="[ap:P25CAR]",
            seat="program:[ap:P25CAR]",
            seat_number=1,
            holds_seat=1,
            covered_seq=2,
            live_state="stopped",
        )
        with store.write("state") as tx:
            # 1. Covered passed steer (passed_seq=2 <= covered_seq=2) -> MUST NOT carry
            m_cov, _ = state_messages.insert_message(
                tx, key="cov-1", kind="steer", sender="ses_mgr_r25", to="program:[ap:P25CAR]", body="Already covered", delivery="steer"
            )
            tx.execute(
                "UPDATE messages SET state='passed', passed_to='ses_cond_001', passed_seq=2, passed_at=1010.0 WHERE id=?",
                (m_cov["id"],),
            )
            # 2. Uncovered passed steer (passed_seq=3 > covered_seq=2) -> MUST carry!
            m_uncov, _ = state_messages.insert_message(
                tx, key="uncov-1", kind="steer", sender="ses_mgr_r25", to="program:[ap:P25CAR]", body="Uncovered steer", delivery="steer"
            )
            tx.execute(
                "UPDATE messages SET state='passed', passed_to='ses_cond_001', passed_seq=3, passed_at=1020.0 WHERE id=?",
                (m_uncov["id"],),
            )
            # 3. Waiting ruling sent to closed holder -> stays waiting, delivers directly (NO duplicate carry)
            m_wait, _ = state_messages.insert_message(
                tx, key="wait-ruling-1", kind="steer", sender="ses_mgr_r25", to="program:[ap:P25CAR]", body="Dan's waiting ruling", delivery="steer"
            )

        # Seat successor Conductor -002 via real sessions.seat
        from engine import state as state_pkg

        _seed_session(store, "ses_cond_002", engine="opencode", role="conductor", program="[ap:P25CAR]")
        with store.write(state_pkg.seat_write_modules()) as tx:
            seat_res = state_sessions.seat(
                tx,
                session="ses_cond_002",
                seat="program:[ap:P25CAR]",
                expect_holder="ses_cond_001",
                first_input={"key": "m1:cond_002", "body": "M1 successor", "kind": "steer", "sender": "ses_mgr_r25", "delivery": "steer"},
                caller="ses_mgr_r25",
                env=mgr_env,
                now=1100.0,
            )
        room = Room.over(store)
        m1_id = int(room.message_by_key("m1:cond_002")["data"]["id"])
        # Verify carry created ONLY for m_uncov, NOT for m_cov or m_wait
        carry_uncov = room.message_by_key(f"carry:{m_uncov['id']}")
        assert carry_uncov["ok"] is True
        assert carry_uncov["data"]["kind"] == "carry"
        assert "Carried: first handed to" in carry_uncov["data"]["body"]
        assert room.message_by_key(f"carry:{m_cov['id']}")["code"] == "not_found"
        assert room.message_by_key(f"carry:{m_wait['id']}")["code"] == "not_found"

        # Before M1 passes, first_input_gate blocks m_wait
        with store.read_snapshot() as snap:
            rtx = snap
            from engine.room import _SnapshotTx

            ok_before, reason_before, *_ = worker.check_claim_predicates(
                _SnapshotTx(rtx),
                room.message(m_wait["id"])["data"],
                now=1110.0,
            )
            assert ok_before is False and reason_before == "first_input_gate"

        # Pass M1 first, then m_wait, then carry_uncov via real worker.pass_one
        delivered: list[tuple[str, str]] = []

        def fake_oc_prompt(sid: str, text: str, *, delivery: str, id: str) -> tuple[int, dict[str, Any]]:
            delivered.append((sid, text))
            return 200, {"ok": True}

        r_m1 = worker.pass_one(
            store, m1_id, clock=lambda: 1111.0, halt_lock_path=no_halt,
            capture_self_witness=lambda _: dict(witness), opencode_prompt=fake_oc_prompt
        )
        assert r_m1["outcome"] == "passed"
        r_wait = worker.pass_one(
            store, m_wait["id"], clock=lambda: 1112.0, halt_lock_path=no_halt,
            capture_self_witness=lambda _: dict(witness), opencode_prompt=fake_oc_prompt
        )
        assert r_wait["outcome"] == "passed"
        r_car = worker.pass_one(
            store, carry_uncov["data"]["id"], clock=lambda: 1113.0, halt_lock_path=no_halt,
            capture_self_witness=lambda _: dict(witness), opencode_prompt=fake_oc_prompt
        )
        assert r_car["outcome"] == "passed"

        assert [sid for sid, _ in delivered] == ["ses_cond_002", "ses_cond_002", "ses_cond_002"]
        assert "M1 successor" in delivered[0][1]
        assert "Dan's waiting ruling" in delivered[1][1]
        assert "Uncovered steer" in delivered[2][1]
    finally:
        store.close()


# ------------------------------------------------------------------ R2.6


def test_neon_midturn_steer_explicit_queue_uncertainty_holds_and_g7_preserved(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """R2.6: Preserves 38d5b2e59 Neon mid-turn steer + FIFO queue-bypass, explicit queue
    turn-boundary wording, truthful uncertainty/passing wording on BOTH steer & queue
    (NEVER 'not delivered mid-turn' or 'turn boundary'), and direct-session G7 refusal."""
    boot_id = _setup_fake_proc(tmp_path, monkeypatch, alive_pids=((7701, 8801),))
    witness = {"pid": 7701, "pid_start": 8801, "boot_id": boot_id}
    no_halt = tmp_path / "no-halt.lock"
    store = _open_store(tmp_path, "r26.sqlite3")
    try:
        caller_env = _seed_session(store, "ses_caller_r26", engine="opencode", role="conductor", socket="[ap:R26CL]")
        # Busy Neon (passed, replied_at IS NULL)
        _seed_session(
            store,
            "agy-r26-busy",
            engine="antigravity",
            role="worker",
            pid=7701,
            pid_start=8801,
            boot_id=boot_id,
            model="antigravity/gemini-4-neon",
            context_tokens=50_000,
            context_window=1_048_576,
        )
        # Uncertain Neon (state='not known')
        _seed_session(
            store,
            "agy-r26-nk",
            engine="antigravity",
            role="worker",
            pid=7701,
            pid_start=8801,
            boot_id=boot_id,
            model="antigravity/gemini-4-neon",
            context_tokens=50_000,
            context_window=1_048_576,
        )
        # Passing Neon (state='passing')
        _seed_session(
            store,
            "agy-r26-pass",
            engine="antigravity",
            role="worker",
            pid=7701,
            pid_start=8801,
            boot_id=boot_id,
            model="antigravity/gemini-4-neon",
            context_tokens=50_000,
            context_window=1_048_576,
        )
        # Direct G7 full session (past its refusal line)
        _seed_session(
            store,
            "cc-r26-g7full",
            engine="claude",
            role="worker",
            pid=7701,
            pid_start=8801,
            boot_id=boot_id,
            model="claude-opus-5-5",
            context_tokens=660_000,
            context_window=1_000_000,
            context_at=1797354000.0,
        )

        with store.write("state") as tx:
            m_b, _ = state_messages.insert_message(
                tx, key="r26-bp", kind="steer", sender="ses_caller_r26", to="agy-r26-busy", body="busy", delivery="steer"
            )
            tx.execute(
                "UPDATE messages SET state='passed', passed_to='agy-r26-busy', generation=1, passed_seq=1, replied_at=NULL WHERE id=?",
                (m_b["id"],),
            )
            m_nk, _ = state_messages.insert_message(
                tx, key="r26-nk", kind="steer", sender="ses_caller_r26", to="agy-r26-nk", body="nk", delivery="steer"
            )
            tx.execute(
                "UPDATE messages SET state='not known', passed_to='agy-r26-nk', generation=1, marked_at=1010.0 WHERE id=?",
                (m_nk["id"],),
            )
            m_ps, _ = state_messages.insert_message(
                tx, key="r26-ps", kind="steer", sender="ses_caller_r26", to="agy-r26-pass", body="ps", delivery="steer"
            )
            tx.execute(
                "UPDATE messages SET state='passing', passed_to='agy-r26-pass', generation=1, marked_at=1010.0 WHERE id=?",
                (m_ps["id"],),
            )
            ask_busy, _ = state_messages.insert_message(
                tx, key="r26-ask-b", kind="ask", sender="agy-r26-busy", to="ses_caller_r26", body="Q busy", delivery="steer"
            )
            ask_nk, _ = state_messages.insert_message(
                tx, key="r26-ask-nk", kind="ask", sender="agy-r26-nk", to="ses_caller_r26", body="Q nk", delivery="steer"
            )

        txt_file = tmp_path / "m.txt"
        txt_file.write_text("Next pause check.", encoding="utf-8")
        room = Room.over(store)

        # 1. Busy Neon: explicit --queue queued FIRST, then ordinary steer -> steer bypasses queue via pass_one!
        out_q: list[str] = []
        assert oc_steer._run_impl(
            oc_steer.build_parser().parse_args(["--sid", "agy-r26-busy", "--writes", "--queue", "--key", "q1", "--file", str(txt_file)]),
            store=store,
            env=caller_env,
            out=out_q.append,
        ) == 0
        assert len(out_q) == 2
        assert "neon_prompt_open" in out_q[1] and "queued for the next turn boundary" in out_q[1] and "not delivered mid-turn" in out_q[1]
        m_q = room.message_by_key("steer:ses_caller_r26:q1")["data"]

        out_s: list[str] = []
        assert oc_steer._run_impl(
            oc_steer.build_parser().parse_args(["--sid", "agy-r26-busy", "--writes", "--key", "s1", "--file", str(txt_file)]),
            store=store,
            env=caller_env,
            out=out_s.append,
        ) == 0
        assert len(out_s) == 1 and "delivery=steer" in out_s[0]
        m_s = room.message_by_key("steer:ses_caller_r26:s1")["data"]

        # Verify pass_one holds m_q (neon_prompt_open) while admitting & passing later m_s (FIFO queue-bypass)!
        sent_payloads: list[dict[str, Any]] = []
        r_hold = worker.pass_one(
            store,
            m_q["id"],
            clock=lambda: 1100.0,
            halt_lock_path=no_halt,
            capture_self_witness=lambda _: dict(witness),
            read_proc=lambda *_: "alive",
            host_send=lambda _e, p: (sent_payloads.append(p) or {"status": "written"}),
        )
        assert r_hold["claimed"] is False and r_hold["reason"] == "neon_prompt_open"

        r_pass = worker.pass_one(
            store,
            m_s["id"],
            clock=lambda: 1101.0,
            halt_lock_path=no_halt,
            capture_self_witness=lambda _: dict(witness),
            read_proc=lambda *_: "alive",
            host_send=lambda _e, p: (sent_payloads.append(p) or {"status": "written"}),
        )
        assert r_pass["outcome"] == "passed"
        assert len(sent_payloads) == 1 and sent_payloads[0]["message_id"] == m_s["id"]

        # oc_ask default steer vs explicit --queue on busy Neon
        out_ask_s: list[str] = []
        assert oc_ask.ask(
            oc_ask.build_parser().parse_args(["agy-r26-busy", "--no-record", "--key", "as1", "--file", str(txt_file)]),
            store=store,
            env=caller_env,
            out=out_ask_s.append,
        ) == 0
        assert len(out_ask_s) == 1
        out_ask_q: list[str] = []
        assert oc_ask.ask(
            oc_ask.build_parser().parse_args(["agy-r26-busy", "--queue", "--no-record", "--key", "aq1", "--file", str(txt_file)]),
            store=store,
            env=caller_env,
            out=out_ask_q.append,
        ) == 0
        assert len(out_ask_q) == 2 and "queued for the next turn boundary" in out_ask_q[1]

        # oc_room._mail_answer (steer) & _mail_send (steer vs queue) on busy Neon
        capsys.readouterr()
        ans_b = oc_room._mail_answer(room, {"target": f"M-{ask_busy['id']}", "file": str(txt_file)}, env=caller_env)
        assert "delivery_notice" not in ans_b["data"] and capsys.readouterr().err == ""
        snd_s = oc_room._mail_send(
            room, {"to": "agy-r26-busy", "kind": "steer", "delivery": "steer", "file": str(txt_file), "key": "rs-b-s"}, env=caller_env
        )
        assert "delivery_notice" not in snd_s["data"] and capsys.readouterr().err == ""
        snd_q = oc_room._mail_send(
            room, {"to": "agy-r26-busy", "kind": "steer", "delivery": "queue", "file": str(txt_file), "key": "rs-b-q"}, env=caller_env
        )
        assert snd_q["data"]["delivery_notice"]["code"] == "neon_prompt_open"
        assert "not delivered mid-turn" in capsys.readouterr().err

        # 2. Uncertain Neon (state='not known'): holds BOTH steer & queue; NEVER says 'not delivered mid-turn' or 'turn boundary'!
        for flag, key in (([], "nk-s"), (["--queue"], "nk-q")):
            out_nk: list[str] = []
            assert oc_steer._run_impl(
                oc_steer.build_parser().parse_args(["--sid", "agy-r26-nk", "--writes", *flag, "--key", key, "--file", str(txt_file)]),
                store=store,
                env=caller_env,
                out=out_nk.append,
            ) == 0
            assert len(out_nk) == 2
            assert "neon_prompt_open" in out_nk[1]
            assert "oc.sh room mail resolve" in out_nk[1]
            assert "not delivered mid-turn" not in out_nk[1]
            assert "turn boundary" not in out_nk[1]
            m_item = room.message_by_key(f"steer:ses_caller_r26:{key}")["data"]
            r_nk_hold = worker.pass_one(
                store, m_item["id"], clock=lambda: 1102.0, halt_lock_path=no_halt,
                capture_self_witness=lambda _: dict(witness), read_proc=lambda *_: "alive"
            )
            assert r_nk_hold["claimed"] is False and r_nk_hold["reason"] == "neon_prompt_open"

        # _mail_answer to uncertain Neon (delivery='steer') ALSO emits truthful uncertainty note!
        capsys.readouterr()
        ans_nk = oc_room._mail_answer(room, {"target": f"M-{ask_nk['id']}", "file": str(txt_file)}, env=caller_env)
        assert ans_nk["data"]["delivery_notice"]["code"] == "neon_prompt_open"
        assert ans_nk["data"]["delivery_notice"]["blocking_state"] == "not known"
        err_nk = capsys.readouterr().err
        assert "oc.sh room mail resolve" in err_nk and "not delivered mid-turn" not in err_nk

        # 3. Passing Neon (state='passing'): holds BOTH steer & queue with truthful in-flight wording!
        for flag, key in (([], "ps-s"), (["--queue"], "ps-q")):
            out_ps: list[str] = []
            assert oc_steer._run_impl(
                oc_steer.build_parser().parse_args(["--sid", "agy-r26-pass", "--writes", *flag, "--key", key, "--file", str(txt_file)]),
                store=store,
                env=caller_env,
                out=out_ps.append,
            ) == 0
            assert len(out_ps) == 2
            assert "neon_prompt_open" in out_ps[1]
            assert "currently passing" in out_ps[1]
            assert "not delivered mid-turn" not in out_ps[1]
            assert "turn boundary" not in out_ps[1]
            m_item = room.message_by_key(f"steer:ses_caller_r26:{key}")["data"]
            r_ps_hold = worker.pass_one(
                store, m_item["id"], clock=lambda: 1103.0, halt_lock_path=no_halt,
                capture_self_witness=lambda _: dict(witness), read_proc=lambda *_: "alive"
            )
            assert r_ps_hold["claimed"] is False and r_ps_hold["reason"] == "session_has_passing"

        # 4. Direct-session G7 context_past_land_by refusal preserved, citing its refusal line!
        err_g7: list[str] = []
        rc_g7 = oc_steer._run_impl(
            oc_steer.build_parser().parse_args(["--sid", "cc-r26-g7full", "--writes", "--file", str(txt_file)]),
            store=store,
            env=caller_env,
            err_out=err_g7.append,
        )
        assert rc_g7 == oc_steer.EXIT_ATTENTION
        assert any("context_past_land_by" in line for line in err_g7)
        g7_text = "\n".join(err_g7)
        assert "past its refusal line (65%)" in g7_text
        assert "land-by" not in g7_text
    finally:
        store.close()


# ------------------------------------------------------------------ R2.7


def test_room_ask_obligation_and_disposition_with_published_steer_and_queue_asks(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """R2.7: Room.ask_obligation echoes root['delivery'] verbatim, evaluates sender_disposition
    with delivery='steer', and leaves F6 X14 5-min scheduled wake untouched."""
    boot_id = _setup_fake_proc(tmp_path, monkeypatch, alive_pids=((7701, 8801),))
    store = _open_store(tmp_path, "r27.sqlite3")
    try:
        busy_env = _seed_session(
            store, "agy-r27-busy", engine="antigravity", pid=7701, pid_start=8801, boot_id=boot_id
        )
        nk_env = _seed_session(
            store, "agy-r27-nk", engine="antigravity", pid=7701, pid_start=8801, boot_id=boot_id
        )
        closed_env = _seed_session(
            store, "ses_r27_cls", engine="opencode"
        )
        stopped_cc_env = _seed_session(
            store, "cc-r27-stp", engine="claude", pid=7701, pid_start=8801, boot_id=boot_id
        )
        with store.write("state") as tx:
            m1, _ = state_messages.insert_message(
                tx, key="r27-b-p", kind="steer", sender="engine", to="agy-r27-busy", body="busy", delivery="steer"
            )
            tx.execute(
                "UPDATE messages SET state='passed', passed_to='agy-r27-busy', generation=1, passed_seq=1, replied_at=NULL WHERE id=?",
                (m1["id"],),
            )
            m2, _ = state_messages.insert_message(
                tx, key="r27-nk-p", kind="steer", sender="engine", to="agy-r27-nk", body="nk", delivery="steer"
            )
            tx.execute(
                "UPDATE messages SET state='not known', passed_to='agy-r27-nk', generation=1, marked_at=1010.0 WHERE id=?",
                (m2["id"],),
            )

        mail = Mail(store)
        ask_steer, _ = mail.send(kind="ask", body="Steer ask", key="r27:s", to="role:inbox", env=busy_env)
        ask_queue, _ = mail.send(
            kind="ask", body="Queue ask", key="r27:q", to="role:desk", delivery="queue", env=nk_env
        )
        ask_cls, _ = mail.send(kind="ask", body="Deleted asker", key="r27:c", to="role:inbox", env=closed_env)
        ask_stp, _ = mail.send(kind="ask", body="Stopped asker", key="r27:stp", to="role:inbox", env=stopped_cc_env)
        _seed_purged(store, "ses_r27_cls", engine="opencode")
        with store.write("state") as tx:
            tx.execute("UPDATE sessions SET live_state = 'stopped', stop_act_generation = 1 WHERE id = 'cc-r27-stp'")

        # F6 X14 5-min wake untouched on role:inbox and role:desk!
        assert ask_steer["delivery"] == "steer" and ask_steer["wake"].startswith("at:")
        assert ask_queue["delivery"] == "queue" and ask_queue["wake"].startswith("at:")

        room = Room.over(store)
        ob_s = room.ask_obligation(ask_steer["id"])["data"]
        assert ob_s["delivery"] == "steer"
        assert ob_s["sender_disposition"] == "deliverable"  # delivery='steer' on busy-passed Neon!

        ob_q = room.ask_obligation(ask_queue["id"])["data"]
        assert ob_q["delivery"] == "queue"
        assert ob_q["sender_disposition"] == "neon_prompt_open"  # not known holds steer too!

        ob_c = room.ask_obligation(ask_cls["id"])["data"]
        assert ob_c["sender_disposition"] == "target_deleted"

        ob_stp = room.ask_obligation(ask_stp["id"])["data"]
        assert ob_stp["sender_disposition"] == "stopped"
    finally:
        store.close()


# ------------------------------------------------------------------ R2.8


def test_room_ask_obligation_all_seven_priorities_b2_precedence_and_cli(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """R2.8: Exercises ALL 7 Room.ask_obligation priorities, exact B2 precedence
    (recorded_sender_closed beats answer_returned while preserving returned evidence),
    wiped/overruled reversion, oc.sh room mail obligation, asks --unanswered,
    non-session ask sender honest absence, and zero replied_at conflation."""
    _setup_fake_proc(tmp_path, monkeypatch)
    store = _open_store(tmp_path, "r28.sqlite3")
    try:
        asker_open_env = _seed_session(store, "ses_asker_open", engine="opencode")
        asker_closed_env = _seed_session(store, "ses_asker_closed", engine="opencode")
        target_env = _seed_session(
            store, "ses_target_r28", engine="opencode", covered_seq=10, seat="role:desk", seat_number=1, holds_seat=1
        )
        mail = Mail(store)

        # (P1) ask_returned
        a_p1, _ = mail.send(kind="ask", body="P1", key="p1", to="ses_target_r28", env=asker_open_env)
        with store.write("state") as tx:
            tx.execute("UPDATE messages SET state='returned', returned_why='dropped' WHERE id=?", (a_p1["id"],))

        # (P2) answered_passed (with replied_at IS NULL on ask AND supersedes revision!)
        a_p2, _ = mail.send(kind="ask", body="P2", key="p2", to="ses_target_r28", env=asker_open_env)
        ans_p2_v1, _ = mail.send(kind="answer", reply_to=a_p2["id"], body="v1", env=target_env)
        ans_p2_v2, _ = mail.send(
            kind="steer", body="v2 revised", key=f"answer:{a_p2['id']}:rev2", to="ses_asker_open",
            supersedes=ans_p2_v1["id"], env=target_env
        )
        with store.write("state") as tx:
            tx.execute(
                "UPDATE messages SET state='passed', passed_to='ses_asker_open', passed_seq=1 WHERE id=?",
                (ans_p2_v2["id"],),
            )

        # (P3) answered_waiting
        a_p3, _ = mail.send(kind="ask", body="P3", key="p3", to="ses_target_r28", env=asker_open_env)
        ans_p3, _ = mail.send(kind="answer", reply_to=a_p3["id"], body="waiting ans", env=target_env)

        # (P4) answer_not_known
        a_p4, _ = mail.send(kind="ask", body="P4", key="p4", to="ses_target_r28", env=asker_open_env)
        ans_p4, _ = mail.send(kind="answer", reply_to=a_p4["id"], body="nk ans", env=target_env)
        with store.write("state") as tx:
            tx.execute("UPDATE messages SET state='not known' WHERE id=?", (ans_p4["id"],))

        # (P5a) recorded_sender_deleted (no answer row, seeded recorded ruling)
        a_p5a, _ = mail.send(kind="ask", body="P5a", key="p5a", to="ses_target_r28", env=asker_closed_env)
        _seed_recorded_ruling(store, run_id="DK-R28-1", ruling_id="DR-20261218-901", root_message_id=a_p5a["id"])

        # (P5b) Tower B2 combined: returned answer + seeded recorded ruling -> recorded_sender_deleted wins!
        a_p5b, _ = mail.send(kind="ask", body="P5b", key="p5b", to="ses_target_r28", env=asker_closed_env)
        ans_p5b, _ = mail.send(kind="answer", reply_to=a_p5b["id"], body="bounced", env=target_env)
        with store.write("state") as tx:
            tx.execute("UPDATE messages SET state='returned', returned_why='session_deleted' WHERE id=?", (ans_p5b["id"],))
        _seed_recorded_ruling(store, run_id="DK-R28-2", ruling_id="DR-20261218-902", root_message_id=a_p5b["id"])

        # (P6) answer_returned (returned answer, NO qualifying recorded ruling)
        a_p6, _ = mail.send(kind="ask", body="P6", key="p6", to="ses_target_r28", env=asker_closed_env)
        ans_p6, _ = mail.send(kind="answer", reply_to=a_p6["id"], body="bounced unruled", env=target_env)
        with store.write("state") as tx:
            tx.execute("UPDATE messages SET state='returned', returned_why='session_deleted' WHERE id=?", (ans_p6["id"],))

        # (P7a) unanswered waiting ask
        a_p7a, _ = mail.send(kind="ask", body="P7a waiting", key="p7a", to="ses_target_r28", env=asker_open_env)

        # (P7b) unanswered passed + covered ask (M-14081 shape: covered=True, replied_at=1050.0 still unanswered!)
        a_p7b, _ = mail.send(kind="ask", body="P7b covered", key="p7b", to="ses_target_r28", env=asker_open_env)
        _seed_purged(store, "ses_asker_closed", engine="opencode")
        with store.write("state") as tx:
            tx.execute(
                "UPDATE messages SET state='passed', passed_to='ses_target_r28', passed_seq=5, passed_at=1040.0, replied_at=1050.0 WHERE id=?",
                (a_p7b["id"],),
            )
            tx.execute("UPDATE sessions SET live_state = 'stopped' WHERE id = 'ses_asker_closed'")
            # Non-session sender ask (job:oc-tripwire) -> honest sender_disposition=None
            a_job, _ = state_messages.insert_message(
                tx, key="job-ask", kind="ask", sender="job:oc-tripwire", to="role:primary", body="Tripwire?", delivery="steer"
            )

        room = Room.over(store)

        # Verify all 7 priorities
        assert room.ask_obligation(a_p1["id"])["data"]["obligation_state"] == "ask_returned"

        ob2 = room.ask_obligation(a_p2["id"])["data"]
        assert ob2["obligation_state"] == "answered_passed"
        assert ob2["answer_id"] == ans_p2_v2["id"]
        assert room.active_answer_for(a_p2["id"])["data"]["id"] == ans_p2_v2["id"]

        ob3 = room.ask_obligation(a_p3["id"])["data"]
        assert ob3["obligation_state"] == "answered_waiting"
        assert ob3["answer_id"] == ans_p3["id"]

        ob4 = room.ask_obligation(a_p4["id"])["data"]
        assert ob4["obligation_state"] == "answer_not_known"
        assert ob4["answer_id"] == ans_p4["id"]

        ob5a = room.ask_obligation(a_p5a["id"])["data"]
        assert ob5a["obligation_state"] == "recorded_sender_deleted"
        assert ob5a["answer_id"] is None
        assert ob5a["recorded_ruling_id"] == "DR-20261218-901"

        ob5b = room.ask_obligation(a_p5b["id"])["data"]
        assert ob5b["obligation_state"] == "recorded_sender_deleted"
        assert ob5b["answer_id"] == ans_p5b["id"]
        assert ob5b["answer_state"] == "returned"
        assert ob5b["answer_returned_why"] == "session_deleted"
        assert ob5b["recorded_ruling_id"] == "DR-20261218-902"

        ob6 = room.ask_obligation(a_p6["id"])["data"]
        assert ob6["obligation_state"] == "answer_returned"
        assert ob6["answer_id"] == ans_p6["id"]
        assert ob6["answer_returned_why"] == "session_deleted"
        assert ob6["recorded_ruling_id"] is None
        assert room.active_answer_for(a_p6["id"])["code"] == "not_found"

        ob7a = room.ask_obligation(a_p7a["id"])["data"]
        assert ob7a["obligation_state"] == "unanswered"
        assert ob7a["covered"] is False

        ob7b = room.ask_obligation(a_p7b["id"])["data"]
        assert ob7b["obligation_state"] == "unanswered"
        assert ob7b["mail_state"]["state"] == "passed"
        assert ob7b["covered"] is True  # covered != answered, and replied_at != answered!

        ob_job = room.ask_obligation(a_job["id"])["data"]
        assert ob_job["sender_disposition"] is None
        assert ob_job["obligation_state"] == "unanswered"

        # Non-ask returns invalid_argument; missing returns not_found
        assert room.ask_obligation(ans_p2_v1["id"])["code"] == "invalid_argument"
        assert room.ask_obligation(999999)["code"] == "not_found"

        # CLI: oc.sh room mail obligation M-<n>
        ap_room = oc_room.parser()
        res_ob_cli = oc_room.dispatch(room, ap_room.parse_args(["mail", "obligation", f"M-{a_p5b['id']}"]))
        assert res_ob_cli["ok"] is True
        txt_ob = oc_room.present(res_ob_cli, "mail")
        assert "recorded_sender_deleted" in txt_ob
        assert "DR-20261218-902" in txt_ob
        assert f"M-{ans_p5b['id']} (returned (session_deleted))" in txt_ob

        # CLI: oc.sh room mail asks --unanswered --to ses_target_r28
        # MUST return strictly P6, P7a, P7b (excluding P1, P2, P3, P4, P5a, P5b!)
        res_unans = oc_room.dispatch(
            room, ap_room.parse_args(["mail", "asks", "--unanswered", "--to", "ses_target_r28"])
        )
        assert res_unans["ok"] is True
        got_ids = [item["id"] for item in res_unans["items"]]
        assert got_ids == [a_p6["id"], a_p7a["id"], a_p7b["id"]]

        # CLI: oc.sh room mail asks --unanswered --from ses_asker_closed -> returns strictly P6 (excludes P5a & P5b!)
        res_unans_from = oc_room.dispatch(
            room, ap_room.parse_args(["mail", "asks", "--unanswered", "--from", "ses_asker_closed"])
        )
        assert res_unans_from["ok"] is True
        assert [item["id"] for item in res_unans_from["items"]] == [a_p6["id"]]

        # Reversion: when DR-20261218-902 is overruled/wiped, a_p5b reverts to answer_returned & enters asks --unanswered!
        for bad_state in ("wiped", "overruled"):
            with store.write("desk") as tx:
                tx.execute("UPDATE desk_rulings SET state = ? WHERE ruling_id = 'DR-20261218-902'", (bad_state,))
            ob5b_rev = room.ask_obligation(a_p5b["id"])["data"]
            assert ob5b_rev["obligation_state"] == "answer_returned"
            assert ob5b_rev["recorded_ruling_id"] is None
            res_unans_rev = oc_room.dispatch(
                room, ap_room.parse_args(["mail", "asks", "--unanswered", "--to", "ses_target_r28"])
            )
            assert [item["id"] for item in res_unans_rev["items"]] == [a_p5b["id"], a_p6["id"], a_p7a["id"], a_p7b["id"]]
    finally:
        store.close()


# ------------------------------------------------------------------ R2.9


def test_compose_delivered_text_and_format_mail_row_expose_stored_reply_to(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """R2.9: compose_delivered_text (and end-to-end pass_one) appends stored reply_to on
    kind='answer' and carries of kind='answer', leaves non-answers/null reply_to untouched,
    and oc_room._format_mail_row displays stored reply_to cleanly."""
    boot_id = _setup_fake_proc(tmp_path, monkeypatch)
    witness = {"pid": 7701, "pid_start": 8801, "boot_id": boot_id}
    no_halt = tmp_path / "no-halt.lock"
    # (a) Direct kind='answer' with reply_to=16296 + Markdown heading & Desk stamp
    ans_row = {
        "id": 16354,
        "kind": "answer",
        "reply_to": 16296,
        "body": "# Ruling\n\n[desk:DR-20261218-124] Approved.",
    }
    txt_a = worker.compose_delivered_text(ans_row, ans_row)
    assert txt_a.startswith("[M-16354]\n\n# Ruling\n\n[desk:DR-20261218-124] Approved.\n")
    assert txt_a.endswith("Answer to ask M-16296 (kind=answer · reply_to=M-16296)")

    # (b) Carried answer (row['kind']=='carry', row['reply_to'] is None, root['kind']=='answer', root['reply_to']==16296)
    carry_row = {
        "id": 16400,
        "kind": "carry",
        "reply_to": None,
        "carry_of": 16354,
        "body": "Carried: first handed to ses_old\n\n[desk:DR-20261218-124] Approved.",
    }
    txt_b = worker.compose_delivered_text(carry_row, ans_row)
    assert txt_b.startswith("[M-16400]\n\nCarried: first handed to ses_old")
    assert txt_b.endswith("Answer to ask M-16296 (kind=answer · reply_to=M-16296)")

    # (c) Synthetic kind='answer' with reply_to=None -> zero fabricated correlation line
    ans_none = {"id": 16401, "kind": "answer", "reply_to": None, "body": "Orphan answer"}
    assert worker.compose_delivered_text(ans_none, ans_none) == "[M-16401]\n\nOrphan answer"

    # (d) Ordinary steer, notice, and CQ-2 revision (kind='steer' with reply_to=root_id) -> NO kind=answer stamp!
    cq2_row = {"id": 16402, "kind": "steer", "reply_to": 16296, "body": "Revised steer"}
    assert worker.compose_delivered_text(cq2_row, cq2_row) == "[M-16402]\n\nRevised steer"
    notice_row = {"id": 16403, "kind": "notice", "reply_to": None, "body": "FYI"}
    assert worker.compose_delivered_text(notice_row, notice_row) == "[M-16403]\n\nFYI"

    # (e) End-to-end pass_one delivers correlation line to OpenCode AND leaves replied_at NULL!
    store = _open_store(tmp_path, "r29.sqlite3")
    try:
        asker_env = _seed_session(store, "ses_r29_asker", engine="opencode")
        ans_env = _seed_session(store, "ses_r29_target", engine="opencode")
        mail = Mail(store)
        ask_m, _ = mail.send(kind="ask", body="Question?", key="r29-q", to="ses_r29_target", env=asker_env)
        ans_m, _ = mail.send(kind="answer", reply_to=ask_m["id"], body="Direct answer.", env=ans_env)

        captured: list[str] = []
        r_p = worker.pass_one(
            store,
            ans_m["id"],
            clock=lambda: 1200.0,
            halt_lock_path=no_halt,
            capture_self_witness=lambda _: dict(witness),
            opencode_prompt=lambda _sid, text, **_kw: (captured.append(text) or (200, {"ok": True})),
        )
        assert r_p["outcome"] == "passed"
        assert len(captured) == 1
        assert f"Answer to ask M-{ask_m['id']} (kind=answer · reply_to=M-{ask_m['id']})" in captured[0]

        room = Room.over(store)
        passed_ans = room.message(ans_m["id"])["data"]
        assert passed_ans["replied_at"] is None

        # _format_mail_row & present: displays ' · reply_to M-<id>' ONLY when reply_to is non-null
        row_with = oc_room._format_mail_row(passed_ans)
        assert row_with == (
            f"M-{ans_m['id']} · answer · passed · reply_to M-{ask_m['id']}"
            f" · to ses_r29_asker · from ses_r29_target"
        )
        row_without = oc_room._format_mail_row(ask_m)
        assert "reply_to" not in row_without
        assert row_without == f"M-{ask_m['id']} · ask · waiting · to ses_r29_target · from ses_r29_asker"

        # CQ-2 steer with reply_to also displays stored reply_to in _format_mail_row
        assert " · reply_to M-16296 · " in oc_room._format_mail_row(
            {"id": 16402, "kind": "steer", "state": "waiting", "reply_to": 16296, "to": "ses_a", "sender": "ses_b"}
        )

        # Negative postconditions: deleted duplicate helpers absent
        assert not hasattr(oc_steer, "_neon_delivery_visibility_note")
        assert not hasattr(oc_room, "_answer_delivery_visibility")
        assert not hasattr(oc_ask, "_active_answer")
        assert not hasattr(oc_engage, "_room_context")
    finally:
        store.close()


def test_recipient_disposition_turn_gated_advisories_for_opencode_and_unified_neon_live_and_snapshot(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """[ap:3DT500] rev 2:
    - OpenCode turn=='running' and turn=='not known' suppress last_turn_failed advisory; turn=='idle' preserves it.
    - Neon recipient_disposition uses the ONE Room._neon_turn rule on BOTH live=True and live=False:
      prompt open -> []; alive uncertain -> []; no prompt open -> ['last_turn_failed'];
      stopped/gone without open passed -> ['last_turn_failed']; stopped/gone with open passed -> []."""
    boot_id = _setup_fake_proc(tmp_path, monkeypatch, alive_pids=((7701, 8801),))
    store = _open_store(tmp_path, "3dt500_disp.sqlite3")
    try:
        # OpenCode session with older failed idle.
        _seed_session(store, "ses_oc_disp", engine="opencode", role="worker")
        monkeypatch.setattr("oc_client.oc_session", lambda sid: {"id": sid, "location": {"directory": "/native/loc"}})
        monkeypatch.setattr(
            "oc_client.oc_models",
            lambda *, directory: [{"providerID": "xai", "id": "grok-4.7", "limit": {"context": 500_000}}],
        )
        idle_calls: list[str] = []

        def fake_recent(sid: str, *, n: int = 20, type: str | None = None):  # noqa: A002
            if type == "idle":
                idle_calls.append(sid)
                return [
                    {
                        "id": "msg_idle_old_fail",
                        "type": "idle",
                        "time": {"created": 1_797_900_000_000},
                        "outcome": "failed",
                        "error": {"type": "provider.timeout", "message": "old timeout", "status": 504},
                    }
                ]
            return [
                {
                    "id": "msg_asst_1",
                    "type": "assistant",
                    "time": {"created": 1_797_904_499_000, "completed": 1_797_904_500_000},
                    "finish": "stop",
                    "model": {"providerID": "xai", "id": "grok-4.7"},
                    "tokens": {"input": 100, "output": 20, "reasoning": 0, "cache": {"read": 1000, "write": 0}},
                }
            ]

        monkeypatch.setattr("oc_client.oc_recent_messages", fake_recent)

        # Neon sessions:
        # 1. Alive + prior reply_error + newer passed unreplied prompt (turn == 'prompt open') -> advisories == []
        _seed_session(store, "agy-open-after-err", engine="antigravity", pid=7701, pid_start=8801, boot_id=boot_id)
        # 2. Alive + prior reply_error + uncertain state='not known' (turn == 'not known') -> advisories == []
        _seed_session(store, "agy-unc-after-err", engine="antigravity", pid=7701, pid_start=8801, boot_id=boot_id)
        # 3. Alive + prior reply_error + no open prompt (turn == 'no prompt open') -> advisories == ['last_turn_failed']
        _seed_session(store, "agy-idle-err", engine="antigravity", pid=7701, pid_start=8801, boot_id=boot_id)
        # 4. Stopped/gone + prior reply_error + no open passed prompt -> advisories == ['last_turn_failed']
        _seed_session(
            store,
            "agy-gone-err",
            engine="antigravity",
            pid=99998,
            pid_start=1111,
            boot_id=boot_id,
            live_state="stopped",
        )
        # 5. Stopped/gone + prior reply_error + open passed prompt -> advisories == []
        _seed_session(
            store,
            "agy-gone-open-after-err",
            engine="antigravity",
            pid=99997,
            pid_start=1111,
            boot_id=boot_id,
            live_state="stopped",
        )

        with store.write("state") as tx:
            for sid in (
                "agy-open-after-err",
                "agy-unc-after-err",
                "agy-idle-err",
                "agy-gone-err",
                "agy-gone-open-after-err",
            ):
                m_err, _ = state_messages.insert_message(
                    tx, key=f"err-{sid}", kind="steer", sender="ses_oc_disp", to=sid, body="fail", delivery="steer"
                )
                tx.execute(
                    "UPDATE messages SET state = 'passed', passed_to = ?, generation = 1, passed_seq = 1, "
                    "replied_at = 1000.0, reply_error = 'boom timeout' WHERE id = ?",
                    (sid, m_err["id"]),
                )
            for sid in ("agy-open-after-err", "agy-gone-open-after-err"):
                m_open, _ = state_messages.insert_message(
                    tx, key=f"open-{sid}", kind="steer", sender="ses_oc_disp", to=sid, body="next", delivery="steer"
                )
                tx.execute(
                    "UPDATE messages SET state = 'passed', passed_to = ?, generation = 1, passed_seq = 2, "
                    "replied_at = NULL WHERE id = ?",
                    (sid, m_open["id"]),
                )
            m_unc, _ = state_messages.insert_message(
                tx, key="unc-after-err", kind="steer", sender="ses_oc_disp", to="agy-unc-after-err", body="u", delivery="steer"
            )
            tx.execute(
                "UPDATE messages SET state = 'not known', passed_to = 'agy-unc-after-err', generation = 1, "
                "marked_at = 1010.0 WHERE id = ?",
                (m_unc["id"],),
            )

        room = Room.over(store)

        # OpenCode running -> no advisory, no type='idle' call, holder_state.last_turn_outcome is None and idle_since is None.
        monkeypatch.setattr("engine.room._read_opencode_active", lambda: {"ses_oc_disp"})
        idle_calls.clear()
        d_oc_run = room.recipient_disposition("ses_oc_disp", live=True)["data"]
        assert d_oc_run["advisories"] == []
        assert d_oc_run["holder_state"]["last_turn_outcome"] is None
        assert d_oc_run["holder_state"]["idle_since"] is None
        assert idle_calls == []

        # OpenCode not known -> no advisory, no type='idle' call, holder_state.last_turn_outcome is not_known.
        monkeypatch.setattr("engine.room._read_opencode_active", lambda: None)
        idle_calls.clear()
        d_oc_nk = room.recipient_disposition("ses_oc_disp", live=True)["data"]
        assert d_oc_nk["advisories"] == []
        assert d_oc_nk["holder_state"]["last_turn_outcome"]["state"] == "not_known"
        assert d_oc_nk["holder_state"]["idle_since"] is None
        assert idle_calls == []

        # OpenCode idle -> preserves last_turn_failed advisory.
        monkeypatch.setattr("engine.room._read_opencode_active", lambda: set())
        idle_calls.clear()
        d_oc_idle = room.recipient_disposition("ses_oc_disp", live=True)["data"]
        assert d_oc_idle["advisories"] == ["last_turn_failed"]
        assert d_oc_idle["holder_state"]["last_turn_outcome"]["outcome"] == "failed"
        assert idle_calls == ["ses_oc_disp"]

        # Neon unified projection across BOTH live=True and live=False!
        for live_flag in (True, False):
            assert room.recipient_disposition("agy-open-after-err", live=live_flag)["data"]["advisories"] == [], f"live={live_flag}"
            assert room.recipient_disposition("agy-unc-after-err", live=live_flag)["data"]["advisories"] == [], f"live={live_flag}"
            assert room.recipient_disposition("agy-idle-err", live=live_flag)["data"]["advisories"] == ["last_turn_failed"], f"live={live_flag}"
            assert room.recipient_disposition("agy-gone-err", live=live_flag)["data"]["advisories"] == ["last_turn_failed"], f"live={live_flag}"
            assert room.recipient_disposition("agy-gone-open-after-err", live=live_flag)["data"]["advisories"] == [], f"live={live_flag}"
    finally:
        store.close()
