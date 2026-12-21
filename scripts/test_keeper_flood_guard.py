"""Targeted production-seam proofs for Keeper flood guard ([ap:0PMKJE] rev 2, Dan M-30413).

Covers:
- Proof 1: Level 1 per-recipient pile-up hold (immediate 5 s detection on future-wake F6 asks,
  zero evaluate_wake in reconcile, idempotence, O(1) delivery_hold claim refusal, recovery_work
  suppression, Neon stop guard exclude_flood_held, empty-pile durable hold + Room.recipient_disposition /
  format_delivery_disposition visibility, bulk drop via _mark_waiting_dropped with no --release flag,
  explicit release, legitimate burst --deliver-waiting --through release, healthy swarm 15-ring mirror
  check, ManagerAway composition, reserved key forgery refusal).
- Proof 2: Level 2 many-recipients global stop (0 Level 1 notices, 0 program-blocked notices,
  1 urgent emergency:engine:flood-stop:<E> notice bypassing ManagerAway + global stop + FIFO,
  direct & carried dan_app and primary seat_input end-to-end delivery under global stop,
  exhaustive waiting_exempt_rows vs is_flood_exempt parity, recovery_work & oc_session_recover
  suppression, staggered escalation, bulk global drop & release).
- Schema v3, absent-table unknown_coverage, un-hinted EXPLAIN QUERY PLAN SEARCH verification,
  fail-closed reconcile error handling, and oc_engage.conductor_card flood-held stopped text fix.
"""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import sqlite3
import tomllib
from typing import Any

import pytest

from engine import identity
from engine.msg.away import ManagerAway
from engine.msg.store import Mail, _ReadOnlyTxView
from engine.msg.worker import (
    check_claim_predicates,
    format_delivery_disposition,
    pass_one,
)
from engine.operations.schema import OPERATIONS_SCHEMA, ensure as operations_ensure
from engine.room import Room
from engine.state import CoreExtensions, StateRefused, cutover
from engine.state import messages as state_messages
from engine.state import process as state_process
from engine.state import schema as state_schema
from engine.state import sessions as state_sessions
from engine.store import SCHEMA_CODE_VERSIONS, Store
import oc_engage
import oc_room
import oc_session_recover

_WITNESS = {"pid": 4242, "pid_start": 99001, "boot_id": "boot-flood-1"}
_REAL_ALIVE_WITNESS = state_process.capture_witness(os.getpid()) or dict(_WITNESS)
_CATALOG: dict[str, Any] = {
    "models": {
        "anthropic/claude-opus-5-5": {"family": "anthropic", "provider": "anthropic"},
        "openai/gpt-6-sol": {"family": "openai", "provider": "openai"},
        "google/gemini-4-neon": {"family": "google", "provider": "google"},
    },
    "ladders": {},
}


def _open_full_store(path: Path) -> Store:
    store = Store.open(path, create=True)
    for _name, ensure_fn in cutover.KEPT_SCHEMA_ENSURERS:
        ensure_fn(store)
    return store


def _empty_exts() -> CoreExtensions:
    return CoreExtensions(hooks={}, store_modules={}, contexts={}, pieces=())


def _alive_proc(*_args: Any, **_kwargs: Any) -> str:
    return "alive"


def _seed_program(tx: Any, prog_id: str, *, lifecycle: str = "open") -> None:
    tx.execute(
        """INSERT INTO programs (
            id, kind, title, started_at, started_by, excluded_families, lifecycle
        ) VALUES (?, 'full', 'Test Program', 1000.0, 'cc-primary', '[]', ?)""",
        (prog_id, lifecycle),
    )


def _seed_session(
    tx: Any,
    sid: str,
    *,
    engine: str = "claude",
    role: str = "worker",
    program: str | None = None,
    seat: str | None = None,
    seat_number: int | None = None,
    holds_seat: int = 0,
    seat_input: int | None = None,
    live_state: str = "running",
    stop_act_generation: int | None = None,
    binding: str | None = None,
    generation: int | None = 1,
) -> None:
    model = (
        "anthropic/claude-opus-5-5"
        if engine == "claude"
        else ("google/gemini-4-neon" if engine == "antigravity" else "openai/gpt-6-sol")
    )
    pid = _REAL_ALIVE_WITNESS["pid"] if engine != "opencode" else None
    pid_start = _REAL_ALIVE_WITNESS["pid_start"] if engine != "opencode" else None
    boot_id = _REAL_ALIVE_WITNESS["boot_id"] if engine != "opencode" else None
    if engine == "opencode":
        generation = None
    b_sha = hashlib.sha256(binding.encode("utf-8")).hexdigest() if binding else None
    if holds_seat == 1 and seat_input is None and seat is not None:
        seat_input = int(
            tx.execute(
                """INSERT INTO messages (
                    key, kind, sender, "to", body, wake, delivery, created_at,
                    state, passed_to, generation, claims, passed_at, passed_seq
                ) VALUES (?, 'steer', 'engine', ?, 'seat init', 'now', 'steer', 900.0,
                          'passed', ?, ?, 1, 901.0, 1)""",
                (f"seed-seat-input:{sid}", seat, sid, generation),
            ).lastrowid
        )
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
            ?, ?, NULL, NULL,
            ?, ?, ?, ?, ?, NULL, NULL,
            ?, ?, ?, ?,
            0, NULL, NULL,
            NULL, NULL, NULL,
            1000.0, NULL, ?, ?,
            NULL, ?, NULL, NULL, NULL,
            NULL, 0, NULL, '[]', NULL
        )""",
        (
            sid,
            engine,
            program,
            role,
            model,
            model,
            generation,
            pid,
            pid_start,
            boot_id,
            b_sha,
            seat,
            seat_number,
            holds_seat,
            seat_input,
            live_state,
            stop_act_generation,
            "program" if program else None,
        ),
    )


def _insert_waiting(
    tx: Any,
    *,
    key: str,
    to: str,
    sender: str = "job:oc-lifecycle",
    kind: str = "ask",
    body: str = "body",
    wake: str = "now",
    delivery: str = "steer",
    created_at: float = 1500.0,
    author_kind: str | None = None,
    door: str | None = None,
    carry_of: int | None = None,
) -> int:
    cur = tx.execute(
        """INSERT INTO messages (
            key, kind, sender, "to", body, wake, delivery, created_at, state, claims,
            author_kind, door, carry_of
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'waiting', 0, ?, ?, ?)""",
        (key, kind, sender, to, body, wake, delivery, created_at, author_kind, door, carry_of),
    )
    return int(cur.lastrowid)


def _primary_env(sid: str = "cc-primary", binding: str = "bind-primary-1", generation: int = 1) -> dict[str, str]:
    return {
        "CC_CONTEXT_EXECUTION_ID": sid,
        "CC_CONTEXT_GENERATION": str(generation),
        "CC_CONTEXT_BINDING": binding,
    }


def _neon_env(sid: str, binding: str, generation: int = 1) -> dict[str, str]:
    return {
        "AGY_CONTEXT_EXECUTION_ID": sid,
        "AGY_CONTEXT_GENERATION": str(generation),
        "AGY_CONTEXT_BINDING": binding,
    }


def _deliver_pass_one(store: Store, mid: int, *, now: float, halt_lock: Path) -> dict[str, Any]:
    delivered: list[dict[str, Any]] = []

    def _fake_host_send(engine: str, payload: dict[str, Any]) -> dict[str, Any]:
        delivered.append({"engine": engine, **payload})
        return {"status": "written"}

    res = pass_one(
        store,
        mid,
        halt_lock_path=halt_lock,
        host_send=_fake_host_send,
        read_proc=_alive_proc,
        capture_self_witness=lambda _pid: dict(_WITNESS),
        exts=_empty_exts(),
        catalog=_CATALOG,
        clock=lambda: now,
    )
    res["delivered"] = delivered
    return res


def test_proof1_level1_per_recipient_hold_immediate_detection_drop_empty_pile_and_burst_release(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Proof 1: Level 1 per-recipient pile-up hold, durable empty-pile visibility, drop & release."""
    db_path = tmp_path / "engine.sqlite3"
    halt_lock = tmp_path / "no-halt.lock"
    store = _open_full_store(db_path)
    try:
        with store.write("state") as tx:
            _seed_program(tx, "[ap:P1SWM1]")
            _seed_session(
                tx,
                "cc-primary",
                role="manager",
                seat="role:primary",
                seat_number=1,
                holds_seat=1,
                binding="bind-primary-1",
            )
            _seed_session(
                tx,
                "cc-desk",
                role="desk",
                seat="role:desk",
                seat_number=1,
                holds_seat=1,
                binding="bind-desk-1",
            )
            _seed_session(tx, "ses-healthy", role="worker", binding="bind-healthy-1")
            _seed_session(tx, "ses-sender", role="worker", binding="bind-sender-1")
            _seed_session(
                tx,
                "cc-stopped-victim",
                role="worker",
                live_state="stopped",
                stop_act_generation=1,
            )
            _seed_session(
                tx,
                "agy-flood-worker",
                engine="antigravity",
                role="worker",
                binding="bind-neon-1",
            )
            _seed_session(
                tx,
                "cc-prog-cond",
                role="conductor",
                program="[ap:P1SWM1]",
                seat="program:[ap:P1SWM1]",
                seat_number=1,
                holds_seat=1,
            )

            # 50 F6-scheduled asks with FUTURE wake (at:3000 at now=2000) to role:desk
            for i in range(50):
                _insert_waiting(
                    tx,
                    key=f"storm-desk:{i}",
                    to="role:desk",
                    sender="job:oc-lifecycle",
                    kind="ask",
                    wake="at:3000",
                    created_at=1900.0 + i,
                )
            # 1 legitimate due ask from ses-sender to role:desk
            legit_id = _insert_waiting(
                tx,
                key="legit-desk:1",
                to="role:desk",
                sender="ses-sender",
                kind="ask",
                wake="now",
                created_at=1960.0,
            )
            # 1 due steer to unrelated ses-healthy
            healthy_id = _insert_waiting(
                tx,
                key="healthy:1",
                to="ses-healthy",
                sender="ses-sender",
                kind="steer",
                wake="now",
                created_at=1961.0,
            )

        # Immediate detection (Finding 3): first Mail.step(now=2000) latches role:desk BEFORE at:3000 is due,
        # picks ses-healthy + the ONE flood-hold:role:desk:1 notice to role:primary, and picks 0 for role:desk.
        launched_cmds: list[list[str]] = []
        mail = Mail(store, clock=lambda: 2000.0)
        step1 = mail.step(
            now=2000.0,
            halt_lock_path=halt_lock,
            launch_unit=lambda cmd: (launched_cmds.append(cmd), type("R", (), {"returncode": 0, "stderr": "", "stdout": ""})())[1],
            read_proc=_alive_proc,
            exts=_empty_exts(),
            catalog=_CATALOG,
        )
        assert step1["errors"] == []
        picked_ids = {p["id"] for p in step1["picked"]}
        picked_tos = {p["to"] for p in step1["picked"]}
        assert "role:desk" not in picked_tos, "7aa379de2 delivers to flooded role:desk before flood guard"
        assert healthy_id in picked_ids

        from engine.msg.flood import FloodGuard

        # Verify flood_holds row latched with episode=1, trigger_count=51 (50 future + 1 legit).
        hrow = store.read("SELECT * FROM flood_holds WHERE target = 'role:desk'")[0]
        assert hrow["state"] == "held"
        assert hrow["episode"] == 1
        assert hrow["trigger_count"] == 51
        assert hrow["notice_message_id"] is not None
        assert int(hrow["notice_message_id"]) in picked_ids

        # Verify notice to role:primary names role:desk, count 51, job:oc-lifecycle, drop & release commands.
        notice_row = store.read("SELECT * FROM messages WHERE id = ?", (hrow["notice_message_id"],))[0]
        assert notice_row["key"] == "flood-hold:role:desk:1"
        assert notice_row["to"] == "role:primary"
        assert notice_row["sender"] == "engine"
        assert "role:desk" in notice_row["body"]
        assert "51" in notice_row["body"]
        assert "job:oc-lifecycle" in notice_row["body"]
        assert "oc.sh room flood drop role:desk" in notice_row["body"]
        assert "oc.sh room flood release role:desk" in notice_row["body"]

        # Verify FloodGuard.reconcile never calls evaluate_wake (Finding 3).
        orig_eval_wake = state_messages.evaluate_wake

        def _forbid_eval_wake(*_a: Any, **_k: Any) -> Any:
            raise AssertionError("FloodGuard.reconcile must never call evaluate_wake")

        monkeypatch.setattr(state_messages, "evaluate_wake", _forbid_eval_wake)
        try:
            rec_check = FloodGuard.reconcile(store, now=2001.0)
        finally:
            monkeypatch.setattr(state_messages, "evaluate_wake", orig_eval_wake)
        assert rec_check["global_held"] is False
        assert "role:desk" in rec_check["held_targets"]

        # Idempotence: second Mail.step + 10 more asks -> 0 duplicate notices, 0 picks for role:desk.
        with store.write("state") as tx:
            for i in range(50, 60):
                _insert_waiting(
                    tx,
                    key=f"storm-desk:{i}",
                    to="role:desk",
                    sender="job:oc-lifecycle",
                    kind="ask",
                    wake="at:3000",
                    created_at=2001.0 + i,
                )
        step2 = mail.step(
            now=2005.0,
            halt_lock_path=halt_lock,
            launch_unit=lambda cmd: type("R", (), {"returncode": 0, "stderr": "", "stdout": ""})(),
            read_proc=_alive_proc,
            exts=_empty_exts(),
            catalog=_CATALOG,
        )
        assert step2["errors"] == []
        assert "role:desk" not in {p["to"] for p in step2["picked"]}
        flood_notices = store.read("SELECT * FROM messages WHERE key GLOB 'flood-hold:role:desk:*'")
        assert len(flood_notices) == 1

        # Claim seam (Finding 1): direct pass_one on held role:desk ask returns not_admitted flood_recipient_held.
        p1 = _deliver_pass_one(store, legit_id, now=2006.0, halt_lock=halt_lock)
        assert p1["claimed"] is False
        assert p1["outcome"] == "not_admitted"
        assert p1["reason"] == "flood_recipient_held"

        # Recovery seam: 50 waiting rows on stopped cc-stopped-victim -> latched -> recovery_work returns none.
        with store.write("state") as tx:
            for i in range(50):
                _insert_waiting(
                    tx,
                    key=f"storm-stop:{i}",
                    to="cc-stopped-victim",
                    sender="job:oc-lifecycle",
                    kind="steer",
                    wake="now",
                    created_at=2010.0 + i,
                )
        mail.step(
            now=2015.0,
            halt_lock_path=halt_lock,
            launch_unit=lambda cmd: type("R", (), {"returncode": 0, "stderr": "", "stdout": ""})(),
            read_proc=_alive_proc,
            exts=_empty_exts(),
            catalog=_CATALOG,
        )
        with store.read_snapshot() as snap:
            rw = state_sessions.recovery_work(_ReadOnlyTxView(snap), "cc-stopped-victim", now=2016.0)
        assert rw == {"status": "none", "message_id": None}

        # Neon turn-boundary stop guard passes exclude_flood_held=True so a flood-held Neon worker closes cleanly.
        with store.write("state") as tx:
            neon_m1 = tx.execute(
                """INSERT INTO messages (
                    key, kind, sender, "to", body, wake, delivery, created_at,
                    state, passed_to, generation, claims, passed_at, passed_seq
                ) VALUES ('neon-m1', 'steer', 'cc-primary', 'agy-flood-worker', 'work', 'now', 'steer',
                          1800.0, 'passed', 'agy-flood-worker', 1, 1, 1801.0, 1)"""
            ).lastrowid
            for i in range(50):
                _insert_waiting(
                    tx,
                    key=f"storm-neon:{i}",
                    to="agy-flood-worker",
                    sender="job:oc-lifecycle",
                    kind="steer",
                    wake="now",
                    created_at=2020.0 + i,
                )
        mail.step(
            now=2025.0,
            halt_lock_path=halt_lock,
            launch_unit=lambda cmd: type("R", (), {"returncode": 0, "stderr": "", "stdout": ""})(),
            read_proc=_alive_proc,
            exts=_empty_exts(),
            catalog=_CATALOG,
        )
        stop_res = state_sessions.stop(
            store,
            caller="agy-flood-worker",
            covers=int(neon_m1),
            kind="done",
            close=True,
            env=_neon_env("agy-flood-worker", "bind-neon-1"),
            now=2026.0,
        )
        assert stop_res["changed"] is True

        # Empty-pile durable hold & ordinary-read visibility (Finding 2 + Note 3).
        with pytest.raises(StateRefused) as exc_pile:
            FloodGuard.release(store, target="role:desk", env=_primary_env(), now=2030.0)
        assert exc_pile.value.code == "pile_still_waiting"

        # Verify --release is NOT accepted on oc.sh room flood drop (Note 3).
        rc_bad_flag = oc_room.main(
            ["flood", "drop", "role:desk", "--release", "--db", str(db_path)],
            env=_primary_env(),
        )
        capsys.readouterr()
        assert rc_bad_flag == 2

        # Bulk drop junk via oc_room CLI -> 60 dropped, 1 legit remaining, hold stays held.
        rc_drop = oc_room.main(
            [
                "flood",
                "drop",
                "role:desk",
                "--sender",
                "job:oc-lifecycle",
                "--json",
                "--db",
                str(db_path),
            ],
            env=_primary_env(),
        )
        drop_out = json.loads(capsys.readouterr().out)
        assert rc_drop == 0
        assert drop_out["ok"] is True
        assert drop_out["data"]["dropped_count"] == 60
        assert drop_out["data"]["hold_state"] == "held"
        assert drop_out["data"]["episode"] == 1
        assert drop_out["data"]["remaining_waiting"] == 1
        assert drop_out["data"]["release_command"] == "oc.sh room flood release role:desk"

        # Confirm legit ask still waiting and all 60 junk asks are returned/dropped.
        assert store.read("SELECT state FROM messages WHERE id = ?", (legit_id,))[0]["state"] == "waiting"
        dropped_rows = store.read(
            'SELECT COUNT(*) AS c FROM messages WHERE "to" = \'role:desk\' '
            "AND state = 'returned' AND returned_why = 'dropped'"
        )[0]["c"]
        assert dropped_rows == 60

        # Withdraw the remaining 1 legit ask -> remaining_waiting == 0, hold stays DURABLE.
        rc_wd = oc_room.main(["withdraw", f"M-{legit_id}", "--json", "--db", str(db_path)], env=_primary_env())
        capsys.readouterr()
        assert rc_wd == 0
        assert store.read("SELECT state FROM flood_holds WHERE target = 'role:desk'")[0]["state"] == "held"

        # Room.recipient_disposition surfaces active empty-pile hold loudly.
        room = Room.over(store)
        disp_ans = room.recipient_disposition("role:desk", live=False)
        assert disp_ans["ok"] is True
        disp = disp_ans["data"]
        assert disp["disposition"] == "flood_held"
        assert disp["deliverable_now"] is False
        assert disp["action_needed"] == "release_flood_hold"
        assert disp["flood_hold"]["episode"] == 1
        assert disp["flood_hold"]["remaining_waiting"] == 0
        vis = format_delivery_disposition(disp)
        assert vis is not None
        assert "⚠️ flood_held" in vis["message"]
        assert "episode 1" in vis["message"]
        assert "0 waiting" in vis["message"]
        assert "oc.sh room flood release role:desk" in vis["message"]

        # Stopped flood-held recipient preserves blocking_state='stopped' and never says "wakes to take it".
        disp_stop = room.recipient_disposition("cc-stopped-victim", live=False)["data"]
        assert disp_stop["disposition"] == "flood_held"
        assert disp_stop["blocking_state"] == "stopped"
        assert disp_stop["deliverable_now"] is False
        vis_stop = format_delivery_disposition(disp_stop)
        assert vis_stop is not None
        assert "wakes to take it" not in vis_stop["message"]

        # Newly inserted steer to role:desk stays held with 0 duplicate notices until release.
        with store.write("state") as tx:
            after_empty_id = _insert_waiting(
                tx,
                key="after-empty:1",
                to="role:desk",
                sender="ses-sender",
                kind="steer",
                wake="now",
                created_at=2035.0,
            )
        step_empty = mail.step(
            now=2036.0,
            halt_lock_path=halt_lock,
            launch_unit=lambda cmd: type("R", (), {"returncode": 0, "stderr": "", "stdout": ""})(),
            read_proc=_alive_proc,
            exts=_empty_exts(),
            catalog=_CATALOG,
        )
        assert after_empty_id not in {p["id"] for p in step_empty["picked"]}
        assert len(store.read("SELECT * FROM messages WHERE key GLOB 'flood-hold:role:desk:*'")) == 1

        # Explicit release clears hold via CLI -> Room.recipient_disposition returns deliverable -> next Mail.step picks steer.
        rc_st = oc_room.main(["flood", "status", "--json", "--db", str(db_path)], env=_primary_env())
        st_out = json.loads(capsys.readouterr().out)
        assert rc_st == 0 and st_out["ok"] is True
        assert any(r["target"] == "role:desk" and r["remaining_waiting"] == 1 for r in st_out["data"]["held_recipients"])

        rc_rel = oc_room.main(["flood", "release", "role:desk", "--json", "--db", str(db_path)], env=_primary_env())
        rel_out = json.loads(capsys.readouterr().out)
        assert rc_rel == 0 and rel_out["ok"] is True
        rel = rel_out["data"]
        assert rel["state"] == "clear"
        assert rel["episode"] == 1
        disp_after = room.recipient_disposition("role:desk", live=False)["data"]
        assert disp_after["disposition"] == "deliverable"
        assert disp_after["flood_hold"] is None
        step_after = mail.step(
            now=2041.0,
            halt_lock_path=halt_lock,
            launch_unit=lambda cmd: type("R", (), {"returncode": 0, "stderr": "", "stdout": ""})(),
            read_proc=_alive_proc,
            exts=_empty_exts(),
            catalog=_CATALOG,
        )
        assert after_empty_id in {p["id"] for p in step_after["picked"]}

        # Legitimate burst release: 55 rows M-a..M-b trip Episode 2; release --deliver-waiting --through M-b
        # lets M-a drain cleanly, and 50 new rows > M-b immediately trip Episode 3.
        with store.write("state") as tx:
            tx.execute("UPDATE messages SET state = 'passed' WHERE id = ?", (after_empty_id,))
            burst_ids = [
                _insert_waiting(
                    tx,
                    key=f"burst2:{i}",
                    to="role:desk",
                    sender="ses-sender",
                    kind="steer",
                    wake="now",
                    created_at=2050.0 + i,
                )
                for i in range(55)
            ]
        m_a, m_b = burst_ids[0], burst_ids[-1]
        mail.step(
            now=2060.0,
            halt_lock_path=halt_lock,
            launch_unit=lambda cmd: type("R", (), {"returncode": 0, "stderr": "", "stdout": ""})(),
            read_proc=_alive_proc,
            exts=_empty_exts(),
            catalog=_CATALOG,
        )
        ep2 = store.read("SELECT * FROM flood_holds WHERE target = 'role:desk'")[0]
        assert ep2["state"] == "held" and ep2["episode"] == 2
        assert store.read("SELECT 1 FROM messages WHERE key = 'flood-hold:role:desk:2'")

        rel2 = FloodGuard.release(
            store,
            target="role:desk",
            deliver_waiting=True,
            through=m_b,
            env=_primary_env(),
            now=2065.0,
        )
        assert rel2["state"] == "clear"
        assert rel2["released_through"] == m_b

        step_drain = mail.step(
            now=2066.0,
            halt_lock_path=halt_lock,
            launch_unit=lambda cmd: type("R", (), {"returncode": 0, "stderr": "", "stdout": ""})(),
            read_proc=_alive_proc,
            exts=_empty_exts(),
            catalog=_CATALOG,
        )
        assert m_a in {p["id"] for p in step_drain["picked"]}
        assert store.read("SELECT state FROM flood_holds WHERE target = 'role:desk'")[0]["state"] == "clear"

        with store.write("state") as tx:
            for i in range(50):
                _insert_waiting(
                    tx,
                    key=f"burst3:{i}",
                    to="role:desk",
                    sender="ses-sender",
                    kind="steer",
                    wake="now",
                    created_at=2070.0 + i,
                )
        mail.step(
            now=2075.0,
            halt_lock_path=halt_lock,
            launch_unit=lambda cmd: type("R", (), {"returncode": 0, "stderr": "", "stdout": ""})(),
            read_proc=_alive_proc,
            exts=_empty_exts(),
            catalog=_CATALOG,
        )
        ep3 = store.read("SELECT * FROM flood_holds WHERE target = 'role:desk'")[0]
        assert ep3["state"] == "held" and ep3["episode"] == 3
        assert store.read("SELECT 1 FROM messages WHERE key = 'flood-hold:role:desk:3'")

        # Healthy swarm mirror check (C19): 15 future at:9999 / covered: rings on program:[ap:P1SWM1] + 1 due steer.
        with store.write("state") as tx:
            for i in range(15):
                _insert_waiting(
                    tx,
                    key=f"swarm-ring:{i}",
                    to="program:[ap:P1SWM1]",
                    sender="ses-sender",
                    kind="ring",
                    wake="at:9999" if i % 2 == 0 else f"covered:{healthy_id}",
                    created_at=2080.0 + i,
                )
            prog_steer = _insert_waiting(
                tx,
                key="swarm-steer:1",
                to="program:[ap:P1SWM1]",
                sender="ses-sender",
                kind="steer",
                wake="now",
                created_at=2096.0,
            )
        step_swarm = mail.step(
            now=2097.0,
            halt_lock_path=halt_lock,
            launch_unit=lambda cmd: type("R", (), {"returncode": 0, "stderr": "", "stdout": ""})(),
            read_proc=_alive_proc,
            exts=_empty_exts(),
            catalog=_CATALOG,
        )
        assert prog_steer in {p["id"] for p in step_swarm["picked"]}
        assert store.read("SELECT * FROM flood_holds WHERE target = 'program:[ap:P1SWM1]'") == []

        # ManagerAway composition: 60 ordinary waiting rows on role:primary while holding -> NO Level 1 trip;
        # 50 emergency: rows to role:primary while holding -> DOES trip Level 1!
        ManagerAway(store, clock=lambda: 2100.0).set_hold(
            "00000000-0000-0000-0000-000000000002",
            env=_primary_env(),
        )
        with store.write("state") as tx:
            for i in range(60):
                _insert_waiting(
                    tx,
                    key=f"away-ord:{i}",
                    to="role:primary",
                    sender="ses-sender",
                    kind="notice",
                    wake="now",
                    created_at=2101.0 + i,
                )
        rec_away = FloodGuard.reconcile(store, now=2110.0)
        assert "role:primary" not in rec_away["held_targets"]

        with store.write("state") as tx:
            for i in range(50):
                _insert_waiting(
                    tx,
                    key=f"emergency:ses-sender:spam:{i}",
                    to="role:primary",
                    sender="ses-sender",
                    kind="notice",
                    wake="now",
                    created_at=2111.0 + i,
                )
        rec_emg = FloodGuard.reconcile(store, now=2120.0)
        assert "role:primary" in rec_emg["held_targets"]

        # Reserved key forgery refusal: external Mail.send attempting flood-hold:* or emergency:engine:flood-stop:*.
        for bad_key in ("flood-hold:x:1", "emergency:engine:flood-stop:1"):
            with pytest.raises(StateRefused) as exc_forged:
                Mail(store, clock=lambda: 2130.0).send(
                    kind="notice",
                    body="forged",
                    key=bad_key,
                    to="role:primary",
                    delivery="steer",
                    env=_primary_env("ses-sender", "bind-sender-1"),
                )
            assert exc_forged.value.code == "reserved_key_family"
    finally:
        store.close()


def test_proof2_level2_global_stop_exemptions_carried_dan_app_seat_input_and_release(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Proof 2: Level 2 global stop, bypasses (urgent notice, direct/carried dan_app, primary seat_input),
    recovery suppression, staggered escalation, bulk global drop & release."""
    db_path = tmp_path / "engine.sqlite3"
    halt_lock = tmp_path / "no-halt.lock"
    store = _open_full_store(db_path)
    try:
        with store.write("state") as tx:
            _seed_program(tx, "[ap:P2UNH1]", lifecycle="open")
            _seed_session(
                tx,
                "cc-primary",
                role="manager",
                seat="role:primary",
                seat_number=1,
                holds_seat=1,
                binding="bind-primary-1",
            )
            _seed_session(tx, "cc-desk", role="desk", seat="role:desk", seat_number=1, holds_seat=1)
            _seed_session(tx, "ses-v1", role="worker")
            _seed_session(tx, "cc-v2", role="worker", live_state="stopped", stop_act_generation=1)
            _seed_session(tx, "cc-v3", role="worker", live_state="stopped", stop_act_generation=1)
            _seed_session(tx, "ses-innocent", role="worker")
            _seed_session(tx, "ses-bad", role="worker")

        # Put ManagerAway into mode='holding' before the global storm.
        ManagerAway(store, clock=lambda: 3000.0).set_hold(
            "00000000-0000-0000-0000-000000000001",
            env=_primary_env(),
        )

        with store.write("state") as tx:
            # 5 distinct recipients each with 50 waiting rows (including unheld open program:[ap:P2UNH1])
            for target in ("role:desk", "program:[ap:P2UNH1]", "ses-v1", "cc-v2", "cc-v3"):
                for i in range(50):
                    _insert_waiting(
                        tx,
                        key=f"gstorm:{target}:{i}",
                        to=target,
                        sender="ses-bad",
                        kind="ask",
                        wake="now",
                        created_at=3001.0 + i,
                    )
            innocent_id = _insert_waiting(
                tx,
                key="innocent:1",
                to="ses-innocent",
                sender="cc-primary",
                kind="steer",
                wake="now",
                created_at=3060.0,
            )

        mail = Mail(store, clock=lambda: 3100.0)
        step1 = mail.step(
            now=3100.0,
            halt_lock_path=halt_lock,
            launch_unit=lambda cmd: type("R", (), {"returncode": 0, "stderr": "", "stdout": ""})(),
            read_proc=_alive_proc,
            exts=_empty_exts(),
            catalog=_CATALOG,
        )
        assert step1["errors"] == []

        # Latched global:* with episode=1, trigger_count=5; EXACTLY ONE emergency:engine:flood-stop:1;
        # ZERO flood-hold:* notices; ZERO program-blocked:* notices; picked ONLY the stop notice.
        stop_notices = store.read("SELECT * FROM messages WHERE key = 'emergency:engine:flood-stop:1'")
        assert len(stop_notices) == 1, "7aa379de2 emits zero emergency:engine:flood-stop:1 notice"
        stop_notice = stop_notices[0]
        stop_notice_id = int(stop_notice["id"])
        assert [p["id"] for p in step1["picked"]] == [stop_notice_id]
        assert store.read("SELECT * FROM messages WHERE key GLOB 'flood-hold:*'") == []
        assert store.read("SELECT * FROM messages WHERE key GLOB 'program-blocked:*'") == []

        g_row = store.read("SELECT * FROM flood_holds WHERE target = 'global:*'")[0]
        assert g_row["state"] == "held"
        assert g_row["episode"] == 1
        assert g_row["trigger_count"] == 5
        assert int(g_row["notice_message_id"]) == stop_notice_id
        assert stop_notice["to"] == "role:primary"
        assert stop_notice["sender"] == "engine"
        assert "oc.sh room flood release --global" in stop_notice["body"]

        # Global-stop disposition visibility on innocent recipient (Finding 2).
        room = Room.over(store)
        disp_inn = room.recipient_disposition("ses-innocent", live=False)["data"]
        assert disp_inn["disposition"] == "flood_global_stop"
        assert disp_inn["deliverable_now"] is False
        assert disp_inn["action_needed"] == "release_flood_hold"
        assert disp_inn["flood_hold"]["scope"] == "global"
        vis_inn = format_delivery_disposition(disp_inn)
        assert vis_inn is not None
        assert "⚠️ flood_global_stop" in vis_inn["message"]
        assert "oc.sh room flood release --global" in vis_inn["message"]

        # Put 50 held rows on role:primary BEFORE testing bypass FIFO delivery!
        with store.write("state") as tx:
            for i in range(50):
                _insert_waiting(
                    tx,
                    key=f"pri-held:{i}",
                    to="role:primary",
                    sender="ses-bad",
                    kind="steer",
                    wake="now",
                    created_at=3101.0 + i,
                )

        # Urgent notice bypasses ManagerAway + flood_global_stop + FIFO behind 50 held rows on role:primary!
        p_stop = _deliver_pass_one(store, stop_notice_id, now=3110.0, halt_lock=halt_lock)
        assert p_stop["outcome"] == "passed"

        # Dan's direct emergency dan_app reply bypasses BOTH ManagerAway (holding) AND flood_global_stop AND FIFO.
        with store.write("state") as tx:
            dan_emg_id = _insert_waiting(
                tx,
                key="emergency:app:oc-manager-app:dan-1",
                to="role:primary",
                sender="app:oc-manager-app",
                kind="steer",
                body="drop it",
                wake="now",
                created_at=3115.0,
                author_kind="dan_app",
                door="paired:desk-1",
            )
        step_dan_emg = mail.step(
            now=3116.0,
            halt_lock_path=halt_lock,
            launch_unit=lambda cmd: type("R", (), {"returncode": 0, "stderr": "", "stdout": ""})(),
            read_proc=_alive_proc,
            exts=_empty_exts(),
            catalog=_CATALOG,
        )
        assert [p["id"] for p in step_dan_emg["picked"]] == [dan_emg_id]
        p_dan_emg = _deliver_pass_one(store, dan_emg_id, now=3117.0, halt_lock=halt_lock)
        assert p_dan_emg["outcome"] == "passed"

        # End ManagerAway holding so non-emergency dan_app (direct & carried) bypasses flood_global_stop + FIFO.
        ManagerAway(store, clock=lambda: 3120.0).begin_catch_up(
            "00000000-0000-0000-0000-000000000001",
            env=_primary_env(),
        )
        # Complete catch-up mode cleanly if any rows entered catching_up: insert away control not_holding.
        with store.write("state") as tx:
            cur_away = ManagerAway.current(tx)
            if cur_away is not None and cur_away["mode"] != "not_holding":
                ManagerAway._control(
                    tx, cur_away, None, "not_holding", None, "cc-primary", 3121.0,
                )

        # Direct non-emergency dan_app message to role:primary delivers under global stop behind 50 held rows.
        with store.write("state") as tx:
            dan_direct_id = _insert_waiting(
                tx,
                key="app:send:dan-direct-1",
                to="role:primary",
                sender="app:oc-manager-app",
                kind="steer",
                body="direct dan",
                wake="now",
                created_at=3125.0,
                author_kind="dan_app",
                door="paired:desk-1",
            )
        step_dan_dir = mail.step(
            now=3126.0,
            halt_lock_path=halt_lock,
            launch_unit=lambda cmd: type("R", (), {"returncode": 0, "stderr": "", "stdout": ""})(),
            read_proc=_alive_proc,
            exts=_empty_exts(),
            catalog=_CATALOG,
        )
        assert [p["id"] for p in step_dan_dir["picked"]] == [dan_direct_id]
        assert _deliver_pass_one(store, dan_direct_id, now=3127.0, halt_lock=halt_lock)["outcome"] == "passed"

        # Carried dan_app end-to-end delivery under global stop (Finding 6):
        # _carry_impl creates carry:<id> with author_kind IS NULL; still delivers through Mail.step + pass_one!
        with store.write("state") as tx:
            carry_res = state_messages._carry_impl(tx, dan_direct_id, now=3128.0, exts=_empty_exts())
            assert carry_res is not None
            dan_carry_row, _created = carry_res
            dan_carry_id = int(dan_carry_row["id"])
            assert dan_carry_row["author_kind"] is None
            assert dan_carry_row["carry_of"] == dan_direct_id
            assert dan_carry_row["to"] == "role:primary"
        step_dan_carry = mail.step(
            now=3129.0,
            halt_lock_path=halt_lock,
            launch_unit=lambda cmd: type("R", (), {"returncode": 0, "stderr": "", "stdout": ""})(),
            read_proc=_alive_proc,
            exts=_empty_exts(),
            catalog=_CATALOG,
        )
        assert [p["id"] for p in step_dan_carry["picked"]] == [dan_carry_id]
        assert _deliver_pass_one(store, dan_carry_id, now=3130.0, halt_lock=halt_lock)["outcome"] == "passed"

        # Primary seat_input end-to-end delivery under global stop (Finding 6):
        # New role:primary holder with seat_input = M-init (> 50 held rows) delivers via Mail.step + pass_one!
        with store.write("state") as tx:
            tx.execute("UPDATE sessions SET holds_seat = 0 WHERE id = 'cc-primary'")
            init_id = _insert_waiting(
                tx,
                key="primary-seat-init:2",
                to="role:primary",
                sender="engine",
                kind="steer",
                body="welcome primary 2",
                wake="now",
                created_at=3135.0,
            )
            _seed_session(
                tx,
                "cc-primary-2",
                role="manager",
                seat="role:primary",
                seat_number=2,
                holds_seat=1,
                seat_input=init_id,
                binding="bind-primary-2",
            )
        step_init = mail.step(
            now=3136.0,
            halt_lock_path=halt_lock,
            launch_unit=lambda cmd: type("R", (), {"returncode": 0, "stderr": "", "stdout": ""})(),
            read_proc=_alive_proc,
            exts=_empty_exts(),
            catalog=_CATALOG,
        )
        assert [p["id"] for p in step_init["picked"]] == [init_id]
        assert _deliver_pass_one(store, init_id, now=3137.0, halt_lock=halt_lock)["outcome"] == "passed"

        # Recovery seam: recovery_work returns status='none' for both flooded stopped sessions cc-v2 & cc-v3,
        # and oc_session_recover.run_once wakes zero flooded stopped sessions.
        with store.read_snapshot() as snap:
            view = _ReadOnlyTxView(snap)
            assert state_sessions.recovery_work(view, "cc-v2", now=3140.0) == {"status": "none", "message_id": None}
            assert state_sessions.recovery_work(view, "cc-v3", now=3140.0) == {"status": "none", "message_id": None}

        class _NoResumeClient:
            def request(self, *_a: Any, **_k: Any) -> Any:
                raise AssertionError("oc_session_recover must not wake flooded stopped sessions")

        rec_rc, rec_res = oc_session_recover.run_once(store=store, client=_NoResumeClient())
        assert rec_rc == 0
        assert not any(r.get("session") in ("cc-v2", "cc-v3") for r in rec_res)

        # Bulk global drop & release (preserving innocent steer and all exempt rows).
        max_id = int(store.read("SELECT MAX(id) AS m FROM messages")[0]["m"])
        pri2_env = _primary_env("cc-primary-2", "bind-primary-2")

        # Verify --global without --through is refused!
        rc_no_through = oc_room.main(["flood", "drop", "--global", "--json", "--db", str(db_path)], env=pri2_env)
        capsys.readouterr()
        assert rc_no_through == 2

        rc_gdrop = oc_room.main(
            [
                "flood",
                "drop",
                "--global",
                "--through",
                f"M-{max_id}",
                "--sender",
                "ses-bad",
                "--json",
                "--db",
                str(db_path),
            ],
            env=pri2_env,
        )
        gdrop_out = json.loads(capsys.readouterr().out)
        assert rc_gdrop == 0
        assert gdrop_out["data"]["dropped_count"] == 300  # 5*50 + 50 on role:primary
        assert gdrop_out["data"]["hold_state"] == "held"
        assert gdrop_out["data"]["episode"] == 1
        assert gdrop_out["data"]["release_command"] == "oc.sh room flood release --global"
        # ses-innocent's 1 steer is preserved!
        assert store.read("SELECT state FROM messages WHERE id = ?", (innocent_id,))[0]["state"] == "waiting"

        # Release global:* -> next Mail.step picks ses-innocent's 1 steer!
        from engine.msg.flood import FloodGuard

        grel = FloodGuard.release(store, target="global:*", env=pri2_env, now=3150.0)
        assert grel["state"] == "clear"
        step_after = mail.step(
            now=3151.0,
            halt_lock_path=halt_lock,
            launch_unit=lambda cmd: type("R", (), {"returncode": 0, "stderr": "", "stdout": ""})(),
            read_proc=_alive_proc,
            exts=_empty_exts(),
            catalog=_CATALOG,
        )
        assert innocent_id in {p["id"] for p in step_after["picked"]}

        # Staggered escalation: 4 recipients flood 1-by-1 (at most 4 Level 1 notices); 5th trips global:*.
        stagger_targets = ("ses-v1", "cc-v2", "cc-v3", "role:desk", "program:[ap:P2UNH1]")
        for idx, tgt in enumerate(stagger_targets[:4]):
            with store.write("state") as tx:
                for i in range(50):
                    _insert_waiting(
                        tx,
                        key=f"stag:{idx}:{i}",
                        to=tgt,
                        sender="ses-bad",
                        kind="ask",
                        wake="now",
                        created_at=3200.0 + idx * 100 + i,
                    )
            mail.step(
                now=3260.0 + idx * 100,
                halt_lock_path=halt_lock,
                launch_unit=lambda cmd: type("R", (), {"returncode": 0, "stderr": "", "stdout": ""})(),
                read_proc=_alive_proc,
                exts=_empty_exts(),
                catalog=_CATALOG,
            )
            assert store.read("SELECT state FROM flood_holds WHERE target = 'global:*'")[0]["state"] == "clear"
        l1_notices = store.read("SELECT id FROM messages WHERE key GLOB 'flood-hold:*' AND state = 'waiting'")
        assert len(l1_notices) <= 4

        # 5th recipient trips global:* (Episode 2) and holds the existing Level 1 notices too!
        with store.write("state") as tx:
            for i in range(50):
                _insert_waiting(
                    tx,
                    key=f"stag:4:{i}",
                    to=stagger_targets[4],
                    sender="ses-bad",
                    kind="ask",
                    wake="now",
                    created_at=3700.0 + i,
                )
        step_esc = mail.step(
            now=3760.0,
            halt_lock_path=halt_lock,
            launch_unit=lambda cmd: type("R", (), {"returncode": 0, "stderr": "", "stdout": ""})(),
            read_proc=_alive_proc,
            exts=_empty_exts(),
            catalog=_CATALOG,
        )
        g_row2 = store.read("SELECT * FROM flood_holds WHERE target = 'global:*'")[0]
        assert g_row2["state"] == "held" and g_row2["episode"] == 2
        assert [p["id"] for p in step_esc["picked"]] == [int(g_row2["notice_message_id"])]
        # Verify global release leaves still-flooded per-recipient hold held while clearing drained ones!
        with store.write("state") as tx:
            for tgt in stagger_targets[:4]:
                state_messages.withdraw_waiting_bulk(tx, target=tgt, env=pri2_env)
        grel2 = FloodGuard.release(store, target="global:*", env=pri2_env, now=3770.0)
        assert grel2["state"] == "clear"
        assert set(grel2["cleared_recipients"]) == set(stagger_targets[:4])
        assert grel2["still_held_recipients"] == []
    finally:
        store.close()


def test_proof2_exhaustive_waiting_exempt_rows_parity(tmp_path: Path) -> None:
    """Exhaustive parity proof: FloodGuard.waiting_exempt_rows == filter(is_flood_exempt) across EVERY class."""
    from engine.msg.flood import FloodGuard

    store = _open_full_store(tmp_path / "parity.sqlite3")
    try:
        with store.write("state") as tx:
            _seed_session(tx, "cc-pri", role="manager", seat="role:primary", seat_number=1, holds_seat=1)
            _seed_session(tx, "cc-dsk", role="desk", seat="role:desk", seat_number=1, holds_seat=1)
            _seed_session(tx, "ses-other", role="worker")

            # Primary seat_input & non-primary held seat_input
            pri_si = _insert_waiting(tx, key="si:pri", to="role:primary", sender="engine", kind="steer")
            dsk_si = _insert_waiting(tx, key="si:dsk", to="role:desk", sender="engine", kind="steer")
            tx.execute("UPDATE sessions SET seat_input = ? WHERE id = 'cc-pri'", (pri_si,))
            tx.execute("UPDATE sessions SET seat_input = ? WHERE id = 'cc-dsk'", (dsk_si,))

            # Direct & carried emergency:engine:flood-stop:*
            fs_root = _insert_waiting(
                tx, key="emergency:engine:flood-stop:1", to="role:primary", sender="engine", kind="notice",
            )
            _insert_waiting(
                tx, key=f"carry:{fs_root}", to="role:primary", sender="engine", kind="carry", carry_of=fs_root,
            )

            # Direct & carried flood-hold:*
            fh_root = _insert_waiting(
                tx, key="flood-hold:role:desk:1", to="role:primary", sender="engine", kind="notice",
            )
            _insert_waiting(
                tx, key=f"carry:{fh_root}", to="role:primary", sender="engine", kind="carry", carry_of=fh_root,
            )

            # Direct & carried catch-up:*
            cu_root = _insert_waiting(
                tx, key="catch-up:00000000-0000-0000-0000-000000000099", to="role:primary", sender="engine", kind="notice",
            )
            _insert_waiting(
                tx, key=f"carry:{cu_root}", to="role:primary", sender="engine", kind="carry", carry_of=cu_root,
            )

            # Direct dan_app to role:primary & carried dan_app (author_kind NULL) to role:primary
            dan_root = _insert_waiting(
                tx,
                key="app:dan:1",
                to="role:primary",
                sender="app:oc-manager-app",
                kind="steer",
                author_kind="dan_app",
                door="paired:d1",
            )
            _insert_waiting(
                tx,
                key=f"carry:{dan_root}",
                to="role:primary",
                sender="app:oc-manager-app",
                kind="carry",
                author_kind=None,
                carry_of=dan_root,
            )
            # Direct dan_app to primary holder concrete session id
            _insert_waiting(
                tx,
                key="app:dan:direct-holder",
                to="cc-pri",
                sender="app:oc-manager-app",
                kind="steer",
                author_kind="dan_app",
                door="paired:d1",
            )
            # Direct dan_app to NON-primary recipient (NOT flood-exempt!)
            _insert_waiting(
                tx,
                key="app:dan:other",
                to="ses-other",
                sender="app:oc-manager-app",
                kind="steer",
                author_kind="dan_app",
                door="paired:d1",
            )

            # Third-party emergency:* to role:primary (NOT exempt!)
            _insert_waiting(
                tx, key="emergency:ses-other:alert", to="role:primary", sender="ses-other", kind="notice",
            )
            # Ordinary steer/ask/ring to primary and non-primary
            _insert_waiting(tx, key="ord:pri:steer", to="role:primary", sender="ses-other", kind="steer")
            _insert_waiting(tx, key="ord:pri:ask", to="role:primary", sender="ses-other", kind="ask")
            _insert_waiting(tx, key="ord:dsk:ring", to="role:desk", sender="ses-other", kind="ring")
            _insert_waiting(tx, key="ord:oth:steer", to="ses-other", sender="ses-other", kind="steer")

            # kind='away' rows (including dan_app-authored away control — NEVER exempt deliverable!)
            _insert_waiting(
                tx,
                key="away:1",
                to="role:primary",
                sender="app:oc-manager-app",
                kind="away",
                body='{"mode":"holding"}',
                author_kind="dan_app",
                door="paired:d1",
            )
            _insert_waiting(
                tx,
                key="away-batch:00000000-0000-0000-0000-000000000099",
                to="role:primary",
                sender="cc-pri",
                kind="away",
                body='{"members":[]}',
            )

        with store.read_snapshot() as snap:
            view = _ReadOnlyTxView(snap)
            all_waiting = [dict(r) for r in snap.read("SELECT * FROM messages WHERE state = 'waiting' ORDER BY id ASC")]
            max_mid = max(int(r["id"]) for r in all_waiting)
            mid_mid = all_waiting[len(all_waiting) // 2]["id"]

            for global_only in (True, False):
                for to_filter in (None, "role:primary", "cc-pri", "role:desk", "ses-other"):
                    for before_id in (None, mid_mid, max_mid + 1):
                        expected = [
                            int(r["id"])
                            for r in all_waiting
                            if (to_filter is None or r["to"] == to_filter)
                            and (before_id is None or int(r["id"]) < before_id)
                            and FloodGuard.is_flood_exempt(view, r, global_only=global_only)
                        ]
                        got = [
                            int(r["id"])
                            for r in FloodGuard.waiting_exempt_rows(
                                view,
                                to=to_filter,
                                before_id=before_id,
                                global_only=global_only,
                            )
                        ]
                        assert got == expected, (
                            f"parity mismatch for global_only={global_only}, to={to_filter}, "
                            f"before_id={before_id}: got={got}, expected={expected}"
                        )
    finally:
        store.close()


def test_proof2_schema_v3_unknown_coverage_eqp_and_fail_closed_reconcile(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Schema v3 (11 tables, 3 indexes, floors 1/1, 60 TOML fields), unknown_coverage, EQP SEARCH, fail-closed."""
    assert len(OPERATIONS_SCHEMA) == 3
    assert SCHEMA_CODE_VERSIONS["operations"] == (3, "kept")

    raw = tomllib.loads(identity.DEFAULT_OWNERSHIP_CONFIG.read_text(encoding="utf-8"))
    ops_fields = [r for r in raw["fields"] if r["block"].startswith("engine.operations.")]
    assert len(ops_fields) == 60

    # Absent flood_holds table returns unknown_coverage on Room.flood_status and Room.recipient_disposition.
    from engine.purge import schema as purge_schema

    bare = Store.memory()
    try:
        state_schema.ensure(bare)
        purge_schema.ensure(bare)
        with bare.write("state") as tx:
            _seed_session(tx, "ses-bare", role="worker")
        broom = Room.over(bare)
        ans_fs = broom.flood_status()
        assert ans_fs["ok"] is False and ans_fs["code"] == "unknown_coverage"
        ans_rd = broom.recipient_disposition("ses-bare", live=False)
        assert ans_rd["ok"] is False and ans_rd["code"] == "unknown_coverage"
    finally:
        bare.close()

    # Full v3 store: check floors (3, 1, 1), index, and EXPLAIN QUERY PLAN (SEARCH, zero SCAN, zero TEMP B-TREE).
    store = _open_full_store(tmp_path / "eqp.sqlite3")
    try:
        row = store.read(
            "SELECT version, min_writer_version, min_reader_version FROM engine_schema WHERE name = 'operations'"
        )[0]
        assert (int(row["version"]), int(row["min_writer_version"]), int(row["min_reader_version"])) == (3, 1, 1)
        idx_names = {
            r["name"]
            for r in store.read("SELECT name FROM sqlite_schema WHERE type = 'index' AND tbl_name = 'flood_holds'")
        }
        assert "idx_flood_holds_state_target" in idx_names

        with store.write("state") as tx:
            _seed_session(tx, "cc-pri", role="manager", seat="role:primary", seat_number=1, holds_seat=1)
            mid = _insert_waiting(tx, key="flood-hold:role:desk:1", to="role:primary", sender="engine", kind="notice")
        with store.write("operations") as tx:
            tx.execute(
                "INSERT INTO flood_holds VALUES ('role:desk', 'held', 1, 100.0, 50, ?, 0, NULL, NULL)",
                (mid,),
            )

        from engine.msg.flood import FloodGuard

        room = Room.over(store)
        traced: list[str] = []
        store.db.set_trace_callback(traced.append)
        try:
            assert room.flood_status()["ok"] is True
            assert room.recipient_disposition("role:desk", live=False)["ok"] is True
            with store.read_snapshot() as snap:
                view = _ReadOnlyTxView(snap)
                m = dict(snap.read("SELECT * FROM messages WHERE id = ?", (mid,))[0])
                assert FloodGuard.delivery_hold(view, m) == "none"
                assert FloodGuard.active_hold_summary(view, "role:desk") is not None
                FloodGuard.waiting_exempt_rows(view, global_only=False)
            FloodGuard.reconcile(store, now=200.0)
        finally:
            store.db.set_trace_callback(None)

        fh_selects = [
            s for s in traced
            if s.lstrip().upper().startswith("SELECT")
            and "flood_holds" in s
            and "engine_schema" not in s
            and "sqlite_schema" not in s
        ]
        assert fh_selects
        for sql in fh_selects:
            unhinted = sql.replace(" INDEXED BY idx_flood_holds_state_target", "")
            plans = [r[3] for r in store.read("EXPLAIN QUERY PLAN " + unhinted)]
            assert plans
            for plan in plans:
                assert "SCAN " not in plan, f"SCAN on flood_holds: {unhinted} -> {plans}"
                assert "TEMP B-TREE" not in plan, f"TEMP B-TREE on flood_holds: {unhinted} -> {plans}"
                assert "SEARCH " in plan, f"expected SEARCH on flood_holds: {unhinted} -> {plans}"

        # Verify waiting_exempt_rows uses B-tree index SEARCH on messages (zero table SCAN).
        exempt_traced: list[str] = []
        store.db.set_trace_callback(exempt_traced.append)
        try:
            with store.read_snapshot() as snap:
                view = _ReadOnlyTxView(snap)
                FloodGuard.waiting_exempt_rows(view, global_only=False)
                FloodGuard.waiting_exempt_rows(view, global_only=True)
        finally:
            store.db.set_trace_callback(None)
        msg_selects = [
            s for s in exempt_traced
            if s.lstrip().upper().startswith("SELECT")
            and "FROM messages" in s
        ]
        assert msg_selects
        for sql in msg_selects:
            plans = [r[3] for r in store.read("EXPLAIN QUERY PLAN " + sql)]
            for plan in plans:
                assert "SCAN " not in plan, f"SCAN in waiting_exempt_rows: {sql} -> {plans}"
                assert "SEARCH " in plan, f"expected SEARCH in waiting_exempt_rows: {sql} -> {plans}"

        # Fail-closed reconcile error handling in Mail.step.
        with store.write("state") as tx:
            _seed_session(tx, "ses-ok", role="worker")
            _insert_waiting(tx, key="fail-closed:1", to="ses-ok", sender="cc-pri", kind="steer")

        def _boom(*_a: Any, **_k: Any) -> Any:
            raise RuntimeError("simulated flood guard failure")

        monkeypatch.setattr(FloodGuard, "reconcile", staticmethod(_boom))
        res = Mail(store, clock=lambda: 300.0).step(
            now=300.0,
            halt_lock_path=tmp_path / "no-halt.lock",
            launch_unit=lambda cmd: type("R", (), {"returncode": 0, "stderr": "", "stdout": ""})(),
            read_proc=_alive_proc,
            exts=_empty_exts(),
            catalog=_CATALOG,
        )
        assert res["errors"], "reconcile failure must surface in errors"
        assert res["picked"] == [], "reconcile failure must fail closed picking 0 rows"
    finally:
        store.close()


def test_conductor_card_flood_held_stopped_text_fix() -> None:
    """Tower build note: oc_engage.conductor_card never says 'stopped (wakes on mail)' when flood-held."""
    for disp_code, expected_substr in (
        ("flood_held", "flood-held"),
        ("flood_global_stop", "global flood stop"),
    ):
        look = {
            "program": {"lead": "cc-cond-1"},
            "seat": {"holder": "cc-cond-1", "status": "held", "engine": "claude", "seat_number": 3},
            "recipient_disposition": {
                "disposition": disp_code,
                "blocking_state": "stopped",
                "deliverable_now": False,
                "action_needed": "release_flood_hold",
                "holder": "cc-cond-1",
                "holder_state": {
                    "id": "cc-cond-1",
                    "engine": "claude",
                    "live_state": "stopped",
                    "shows": "stopped",
                    "seat_number": 3,
                    "model": "anthropic/claude-opus-5-5",
                },
            },
        }
        card = oc_engage.conductor_card(look)
        assert card["live"] is False
        assert "wakes on mail" not in card["status"]
        assert "wakes on mail" not in card["why"]
        assert expected_substr in card["status"]
        assert card["disposition"] == disp_code
