"""Targeted tests for Unit 4 checkpoint 4d: `scripts/oc_ring.py` (U4-P5 / I-10 / F5 checkin).

Covers all 6 locked contract test IDs (`11-s11-BVE3OL.md:172`) plus CLI/API validation,
I-3 caller attestation (zero raw-sender bypass), key parity with `oc_seat.py`,
`argv[0] == 'checkin'` dispatch for C1's `oc.sh checkin` alias, and fail-closed
`check_in_unconfigured`. Uses private `tmp_path` stores only (zero fake `sys.modules`).
"""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
from typing import Any

import pytest

import oc_ring
from engine.msg.store import Mail
from engine.msg.worker import pass_one
from engine.operations import schema as operations_schema
from engine.purge import schema as purge_schema
from engine.room import Room
from engine.state import StateRefused, park_write_modules
from engine.state import messages as state_messages
from engine.state import programs as state_programs
from engine.state import schema as state_schema
from engine.state import sessions as state_sessions
from engine.store import Store
from engine.supervision import Deadlines
from engine.supervision import schema as supervision_schema

_WITNESS = {"pid": 4242, "pid_start": 99001, "boot_id": "boot-ring-test-1"}


def _env_oc(sid: str) -> dict[str, str]:
    return {"OPENCODE_SESSION_ID": sid}


def _env_claude(sid: str, *, generation: int = 1, binding: str = "bind-secret") -> dict[str, str]:
    return {
        "CC_CONTEXT_EXECUTION_ID": sid,
        "CC_CONTEXT_GENERATION": str(generation),
        "CC_CONTEXT_BINDING": binding,
    }


def _open_store(tmp_path: Path) -> Store:
    store = Store.open(tmp_path / "ring.sqlite3", create=True)
    state_schema.ensure(store)
    purge_schema.ensure(store)
    supervision_schema.ensure(store)
    operations_schema.ensure(store)
    return store


def _seed_program(store: Store, prog_id: str, *, started_by: str = "ses_primary") -> None:
    with store.write("state") as tx:
        state_programs.birth(
            tx,
            id=prog_id,
            kind="full",
            title=f"Program {prog_id}",
            started_by=started_by,
            excluded_families=[],
            env=_env_oc(started_by),
            now=1000.0,
        )


def _seed_session(
    store: Store,
    sid: str,
    *,
    engine: str = "opencode",
    role: str = "worker",
    program: str | None = None,
    seat: str | None = None,
    seat_number: int | None = None,
    holds_seat: int = 0,
    seat_input: int | None = None,
    generation: int | None = 1,
    pid: int | None = 5001,
    pid_start: int | None = 7001,
    boot_id: str | None = "boot-ring-test-1",
    binding: str | None = "bind-secret",
    live_state: str = "running",
    stop_act_generation: int | None = None,
    started_at: float = 1000.0,
) -> None:
    if engine == "opencode":
        generation = None
        pid = None
        pid_start = None
        boot_id = None
        binding_sha = None
        model = None
        requested_model = None
    else:
        binding_sha = hashlib.sha256(binding.encode("utf-8")).hexdigest() if binding else None
        model = "anthropic/claude-opus-5-5" if engine == "claude" else "google/gemini-4-neon"
        requested_model = model
    with store.write("state") as tx:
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
                ?, NULL, ?, ?,
                NULL, ?, NULL, NULL, NULL,
                NULL, 0, NULL, '[]', NULL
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
                started_at,
                live_state,  # Lifecycle §2.2: no retired close field in the fixture.
                stop_act_generation,
                "program" if program is not None else "freestanding",
            ),
        )


def _insert_message(
    store: Store,
    *,
    key: str,
    kind: str = "steer",
    sender: str,
    to: str,
    body: str = "work item",
    wake: str = "now",
    state: str = "waiting",
    passed_to: str | None = None,
    passed_seq: int | None = None,
    returned_why: str | None = None,
    created_at: float = 1100.0,
) -> int:
    with store.write("state") as tx:
        cur = tx.execute(
            """INSERT INTO messages (
                key, kind, sender, "to", body, record, reply_to, supersedes, carry_of,
                wake, delivery, created_at, state,
                passed_to, native_id, generation, claim_pid, claim_start, claim_boot,
                claims, rang_on, marked_at, passed_at, passed_seq,
                replied_at, reply_error, refused_at, refused_why, returned_why, body_dropped_at
            ) VALUES (
                ?, ?, ?, ?, ?, NULL, NULL, NULL, NULL,
                ?, 'steer', ?, ?,
                ?, NULL, NULL, NULL, NULL, NULL,
                0, NULL, NULL, ?, ?,
                NULL, NULL, NULL, NULL, ?, NULL
            )""",
            (
                key,
                kind,
                sender,
                to,
                body,
                wake,
                created_at,
                state,
                passed_to,
                created_at if state == "passed" else None,
                passed_seq,
                returned_why,
            ),
        )
        return int(cur.lastrowid)


def test_ring_on_session_input(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    store = _open_store(tmp_path)
    try:
        _seed_session(store, "ses_primary", role="manager", seat="role:primary", seat_number=1, holds_seat=1)
        _seed_program(store, "[ap:PROG01]")
        _seed_session(
            store,
            "ses_cond",
            role="conductor",
            program="[ap:PROG01]",
            seat="program:[ap:PROG01]",
            seat_number=1,
            holds_seat=1,
        )
        _seed_session(store, "ses_lone", role="worker", program="[ap:PROG01]", holds_seat=0)
        _seed_session(store, "ses_target", role="worker", program="[ap:PROG01]", holds_seat=0)

        m_row, created = Mail(store).send(
            kind="steer",
            delivery="steer",
            key="work:m1",
            to="ses_target",
            wake="now",
            body="do task",
            env=_env_oc("ses_cond"),
            now=1200.0,
        )
        assert created is True
        mid = int(m_row["id"])

        note_file = tmp_path / "ring-note.txt"
        note_file.write_text("wake conductor when worker finishes\n", encoding="utf-8")

        # Seated caller -> ring addressed to caller's held seat with oc_seat.py key parity `ring:<waiter>:<mid>`.
        rc = oc_ring.main(
            ["--on", f"M-{mid}", "--note-file", str(note_file), "--json"],
            store=store,
            env=_env_oc("ses_cond"),
            now=1205.0,
        )
        assert rc == 0
        out1 = json.loads(capsys.readouterr().out)
        assert out1["created"] is True
        assert out1["to"] == "program:[ap:PROG01]"
        assert out1["waiter"] == "program:[ap:PROG01]"
        assert out1["wake"] == f"covered:{mid}"
        assert out1["key"] == f"ring:program:[ap:PROG01]:{mid}"
        assert out1["target_message_id"] == mid

        stored = Room.over(store).message(out1["id"])["data"]
        assert stored["kind"] == "ring"
        assert stored["delivery"] == "steer"
        assert stored["body"] == "wake conductor when worker finishes"
        assert stored["sender"] == "ses_cond"

        # Repeat call with same default key deduplicates idempotently (created=False).
        repeat = oc_ring.ring_on(store, mid, env=_env_oc("ses_cond"), now=1206.0)
        assert repeat["created"] is False
        assert repeat["id"] == out1["id"]

        # Unseated caller -> ring addressed to caller's session id.
        lone_res = oc_ring.ring_on(store, f"M-{mid}", env=_env_oc("ses_lone"), now=1207.0)
        assert lone_res["created"] is True
        assert lone_res["to"] == "ses_lone"
        assert lone_res["waiter"] == "ses_lone"
        assert lone_res["key"] == f"ring:ses_lone:{mid}"
        assert lone_res["wake"] == f"covered:{mid}"
    finally:
        store.close()


def test_ring_refuses_seat_addressed_input(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    store = _open_store(tmp_path)
    try:
        _seed_session(store, "ses_primary", role="manager", seat="role:primary", seat_number=1, holds_seat=1)
        _seed_program(store, "[ap:PROG01]")
        _seed_session(store, "ses_caller", role="worker")

        inbox_m, _ = Mail(store).send(
            kind="steer",
            delivery="steer",
            key="to-inbox-1",
            to="role:inbox",
            body="routine inbox item",
            env=_env_oc("ses_caller"),
            now=1200.0,
        )
        prog_m, _ = Mail(store).send(
            kind="steer",
            delivery="steer",
            key="to-prog-1",
            to="program:[ap:PROG01]",
            body="program steer",
            env=_env_oc("ses_caller"),
            now=1201.0,
        )

        with store.read_snapshot() as snap:
            before_rings = snap.read("SELECT COUNT(*) AS c FROM messages WHERE kind = 'ring'")[0]["c"]

        rc_inbox = oc_ring.main(["--on", f"M-{inbox_m['id']}"], store=store, env=_env_oc("ses_caller"), now=1210.0)
        assert rc_inbox == oc_ring.EXIT_ATTENTION
        assert "seat_addressed_target" in capsys.readouterr().err

        rc_prog = oc_ring.main(["--on", f"M-{prog_m['id']}"], store=store, env=_env_oc("ses_caller"), now=1211.0)
        assert rc_prog == oc_ring.EXIT_ATTENTION
        assert "seat_addressed_target" in capsys.readouterr().err

        with store.read_snapshot() as snap:
            after_rings = snap.read("SELECT COUNT(*) AS c FROM messages WHERE kind = 'ring'")[0]["c"]
        assert after_rings == before_rings
    finally:
        store.close()


def test_timer_at(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    store = _open_store(tmp_path)
    try:
        _seed_session(store, "ses_alloc", role="standing", seat="role:allocator", seat_number=1, holds_seat=1)
        now_ts = 1797354000.0  # 2026-12-15T17:00:00Z

        # 1. Relative +50m
        rc_rel = oc_ring.main(["--at", "+50m", "--json"], store=store, env=_env_oc("ses_alloc"), now=now_ts)
        assert rc_rel == 0
        rel_out = json.loads(capsys.readouterr().out)
        assert rel_out["to"] == "role:allocator"
        assert rel_out["due_at"] == now_ts + 3000.0
        assert rel_out["wake"] == "at:2026-12-15T17:50:00Z"
        assert rel_out["key"] == "timer:role:allocator:2026-12-15T17:50:00Z"
        assert state_messages._parse_wake_at(rel_out["wake"][3:]) == rel_out["due_at"]

        # 2. ISO-8601 Z (and offset-aware)
        iso_res = oc_ring.ring_at(store, "2026-12-15T18:00:00Z", env=_env_oc("ses_alloc"), now=now_ts)
        assert iso_res["wake"] == "at:2026-12-15T18:00:00Z"
        assert iso_res["key"] == "timer:role:allocator:2026-12-15T18:00:00Z"
        assert state_messages._parse_wake_at(iso_res["wake"][3:]) == 1797357600.0

        # Offset-aware equivalent deduplicates onto the exact same canonical UTC key.
        iso_off = oc_ring.ring_at(store, "2026-12-15T13:00:00-05:00", env=_env_oc("ses_alloc"), now=now_ts)
        assert iso_off["created"] is False
        assert iso_off["id"] == iso_res["id"]

        # 3. Epoch seconds (sub-second preserved cleanly via _parse_wake_at)
        ep_res = oc_ring.ring_at(store, "1797360000.5", env=_env_oc("ses_alloc"), now=now_ts)
        assert ep_res["due_at"] == 1797360000.5
        assert state_messages._parse_wake_at(ep_res["wake"][3:]) == 1797360000.5

        # 4. Malformed --at values refuse loudly
        for bad in ("", "50m", "+0m", "-5m", "+m", "+5x", "tomorrow", "2026-12-15", "0", "-100"):
            with pytest.raises(StateRefused) as bad_exc:
                oc_ring.parse_ring_time(bad, now=now_ts)
            assert bad_exc.value.code == "invalid_argument"
            rc_bad = oc_ring.main([f"--at={bad}"], store=store, env=_env_oc("ses_alloc"), now=now_ts)
            assert rc_bad in (oc_ring.EXIT_CLI_REFUSED, oc_ring.EXIT_ATTENTION)
            assert "REFUSED:" in capsys.readouterr().err
    finally:
        store.close()


def test_ring_passes_on_cover_gone_close_returned(tmp_path: Path) -> None:
    store = _open_store(tmp_path)
    try:
        _seed_session(store, "ses_waiter", engine="opencode", role="worker")
        _seed_session(store, "ses_cov", engine="opencode", role="worker")
        _seed_session(
            store,
            "cc_gone",
            engine="claude",
            role="worker",
            pid=9101,
            pid_start=11111,
            boot_id="boot-ring-test-1",
        )
        _seed_session(store, "ses_cls", engine="opencode", role="worker")
        _seed_session(store, "ses_ret", engine="opencode", role="worker")

        # Seed the 4 target session-addressed messages.
        m_cov = _insert_message(
            store,
            key="tgt:cov",
            sender="ses_waiter",
            to="ses_cov",
            state="passed",
            passed_to="ses_cov",
            passed_seq=1,
        )
        m_gone = _insert_message(
            store,
            key="tgt:gone",
            sender="ses_waiter",
            to="cc_gone",
            state="passed",
            passed_to="cc_gone",
            passed_seq=1,
        )
        m_cls = _insert_message(
            store,
            key="tgt:cls",
            sender="ses_waiter",
            to="ses_cls",
            state="passed",
            passed_to="ses_cls",
            passed_seq=1,
        )
        m_ret = _insert_message(
            store,
            key="tgt:ret",
            sender="ses_waiter",
            to="ses_ret",
            state="returned",
            returned_why="session_closed",
        )

        # Arm all 4 rings through oc_ring.ring_on.
        r_cov = oc_ring.ring_on(store, m_cov, env=_env_oc("ses_waiter"), now=1500.0)
        r_gone = oc_ring.ring_on(store, m_gone, env=_env_oc("ses_waiter"), now=1501.0)
        r_cls = oc_ring.ring_on(store, m_cls, env=_env_oc("ses_waiter"), now=1502.0)
        r_ret = oc_ring.ring_on(store, m_ret, env=_env_oc("ses_waiter"), now=1503.0)

        # Trigger condition 1: target session covers m_cov via state_sessions.stop.
        state_sessions.stop(
            store,
            caller="ses_cov",
            covers=m_cov,
            kind="done",
            env=_env_oc("ses_cov"),
            now=1510.0,
        )
        # Lifecycle §5.3: our act stops a resumable target without satisfying its ring.
        with store.write(park_write_modules()) as tx:
            state_sessions.mark_stopped(
                tx, session="ses_cls", cause="act", by="ses_waiter",
                env=_env_oc("ses_waiter"), now=1511.0,
            )
        held = pass_one(
            store, r_cls["id"], halt_lock_path=tmp_path / "no-halt.lock",
            clock=lambda: 1512.0,
        )
        assert held["claimed"] is False and held["reason"] == "wake_not_due"
        assert Room.over(store).message(r_cls["id"])["data"]["state"] == "waiting"
        # Lifecycle §5.3: the stored purge fact, not a stop, makes the ring due.
        with store.write("purge") as tx:
            tx.execute(
                "INSERT INTO purges(target, engine, state, members_json) "
                "VALUES ('ses_cls', 'opencode', 'purged', '[]')"
            )

        delivered: list[tuple[str, str]] = []

        def fake_oc_prompt(sid: str, text: str, *, delivery: str, id: str) -> tuple[int, dict[str, Any]]:
            delivered.append((sid, text))
            return 200, {"ok": True, "id": id, "delivery": delivery}

        def fake_read_proc(pid: Any, pid_start: Any, boot_id: Any) -> str:
            return "gone" if pid == 9101 else "alive"

        boot_file = tmp_path / "boot_id"
        boot_file.write_text("boot-ring-test-1\n", encoding="utf-8")
        absent_halt = tmp_path / "no-halt.lock"

        expected = (
            (r_cov["id"], "covered:done"),
            (r_gone["id"], "gone"),
            (r_cls["id"], "deleted"),
            (r_ret["id"], "returned"),
        )
        for ring_mid, want_rang_on in expected:
            res = pass_one(
                store,
                ring_mid,
                halt_lock_path=absent_halt,
                opencode_prompt=fake_oc_prompt,
                read_proc=fake_read_proc,
                capture_self_witness=lambda _pid: _WITNESS,
                boot_id_path=boot_file,
                clock=lambda: 1600.0,
            )
            assert res["claimed"] is True, res
            assert res["outcome"] == "passed", res
            row = Room.over(store).message(ring_mid)["data"]
            assert row["state"] == "passed"
            assert row["rang_on"] == want_rang_on

        assert len(delivered) == 4
        assert "(rang_on: covered:done)" in delivered[0][1]
        assert "(rang_on: gone)" in delivered[1][1]
        assert "(process gone)" in delivered[1][1]
        assert "(rang_on: deleted)" in delivered[2][1]
        assert "(rang_on: returned)" in delivered[3][1]
    finally:
        store.close()


def test_checkin_supersedes_only_callers_own_live_deadline(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    store = _open_store(tmp_path)
    try:
        _seed_session(store, "ses_a", role="standing", seat="role:inbox", seat_number=1, holds_seat=1)
        _seed_session(store, "ses_b", role="standing", seat="role:desk", seat_number=1, holds_seat=1)

        with store.write(("state", "supervision")) as tx:
            a1 = Deadlines.issue(tx, "ses_a", 2000.0, "initial", sender="ses_a", env=_env_oc("ses_a"), now=1000.0)
            b1 = Deadlines.issue(tx, "ses_b", 2500.0, "initial", sender="ses_b", env=_env_oc("ses_b"), now=1000.0)

        rc = oc_ring.main(
            ["checkin", "--json"],
            store=store,
            env=_env_oc("ses_a"),
            now=1500.0,
        )
        assert rc == 0
        out = json.loads(capsys.readouterr().out)
        assert out["session"] == "ses_a"
        assert out["deadline_n"] == 2
        assert out["key"] == "deadline:ses_a:2"
        assert out["supersedes"] == a1["deadline_id"]
        assert out["last_checkin_at"] == 1500.0
        assert out["until"] == 1500.0 + 1800  # config/seat_roles.toml [check_in_s].standing = 1800

        room = Room.over(store)
        dl_a = room.deadline("ses_a")["data"]
        dl_b = room.deadline("ses_b")["data"]

        assert dl_a["deadline_n"] == 2
        assert dl_a["deadline_id"] == out["deadline_id"]
        assert dl_a["last_checkin_at"] == 1500.0
        assert dl_a["message"]["supersedes"] == a1["deadline_id"]

        # Session B's live deadline and last_checkin_at are untouched.
        assert dl_b["deadline_n"] == 1
        assert dl_b["deadline_id"] == b1["deadline_id"]
        assert dl_b["last_checkin_at"] is None
        assert dl_b["message"]["state"] == "waiting"
    finally:
        store.close()


def test_checkin_after_passed_deadline_writes_new_and_keeps_history(tmp_path: Path) -> None:
    store = _open_store(tmp_path)
    try:
        _seed_session(store, "ses_a", role="standing", seat="role:inbox", seat_number=1, holds_seat=1)
        with store.write(("state", "supervision")) as tx:
            a1 = Deadlines.issue(tx, "ses_a", 1200.0, "initial", sender="ses_a", env=_env_oc("ses_a"), now=1000.0)
            tx.execute(
                "UPDATE messages SET state = 'passed', passed_to = 'ses_primary', passed_at = 1205.0 WHERE id = ?",
                (a1["deadline_id"],),
            )

        res = oc_ring.checkin(store, until="+30m", env=_env_oc("ses_a"), now=1500.0)
        assert res["deadline_n"] == 2
        assert res["supersedes"] == a1["deadline_id"]
        assert res["until"] == 1500.0 + 1800.0
        assert res["last_checkin_at"] == 1500.0

        room = Room.over(store)
        old_row = room.message(a1["deadline_id"])["data"]
        new_row = room.message(res["deadline_id"])["data"]
        assert old_row["state"] == "passed"
        assert new_row["state"] == "waiting"
        assert new_row["supersedes"] == a1["deadline_id"]
        assert room.deadline("ses_a")["data"]["last_checkin_at"] == 1500.0

        # Unconfigured role in a private seat_roles.toml fails closed (zero code default).
        bad_roles = tmp_path / "seat_roles_missing_checkin.toml"
        bad_roles.write_text(
            'schema_version = 1\n'
            '[roles]\n'
            'all = ["manager", "standing"]\n'
            'launchable_by_script = []\n'
            'concurrency_capped = []\n'
            'manager_only = ["manager"]\n'
            '[fork_exclusions]\n'
            'excluded_from_cap_fork_sources = []\n'
            '[check_in_s]\n'
            'manager = 7200\n',
            encoding="utf-8",
        )
        with pytest.raises(StateRefused) as exc_info:
            oc_ring.checkin(store, env=_env_oc("ses_a"), now=1600.0, seat_roles_path=bad_roles)
        assert exc_info.value.code == "check_in_unconfigured"
    finally:
        store.close()


def test_ring_cli_validation_and_zero_raw_sender_bypass(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    store = _open_store(tmp_path)
    try:
        _seed_session(store, "ses_w", role="worker")
        _seed_session(store, "cc_c", engine="claude", role="worker", generation=1, binding="good-bind")
        m_id = _insert_message(store, key="m:1", sender="ses_w", to="ses_w")

        # Both --on and --at, or neither -> exit 2.
        assert oc_ring.main(["--on", f"M-{m_id}", "--at", "+5m"], store=store, env=_env_oc("ses_w")) == 2
        assert oc_ring.main([], store=store, env=_env_oc("ses_w")) == 2

        # Missing or empty --note-file -> exit 2.
        empty_note = tmp_path / "empty.txt"
        empty_note.write_text("   \n", encoding="utf-8")
        assert oc_ring.main(["--on", f"M-{m_id}", "--note-file", str(empty_note)], store=store, env=_env_oc("ses_w")) == 2
        assert oc_ring.main(["--on", f"M-{m_id}", "--note-file", str(tmp_path / "missing.txt")], store=store, env=_env_oc("ses_w")) == 2
        capsys.readouterr()

        # Zero raw-sender bypass: passing caller= without attesting env MUST refuse.
        with pytest.raises(StateRefused) as no_env_exc:
            oc_ring.ring_on(store, m_id, caller="ses_w", env={})
        assert no_env_exc.value.code == "no_identity"

        with pytest.raises(StateRefused) as mismatch_exc:
            oc_ring.ring_at(store, "+5m", caller="cc_c", env=_env_oc("ses_w"), now=1000.0)
        assert mismatch_exc.value.code == "identity_mismatch"

        # Claude I-3 attestation passes when generation + binding match, refuses on bad binding.
        ok = oc_ring.ring_on(store, m_id, env=_env_claude("cc_c", generation=1, binding="good-bind"), now=1200.0)
        assert ok["created"] is True
        assert ok["to"] == "cc_c"
        with pytest.raises(StateRefused) as bad_bind:
            oc_ring.ring_at(store, "+5m", env=_env_claude("cc_c", generation=1, binding="wrong-bind"), now=1200.0)
        assert bad_bind.value.code == "binding_mismatch"
    finally:
        store.close()


def test_ring_explicit_key_namespaced_by_waiter_and_refuses_envelope_mismatch(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """WO 18 / F19: --key K is namespaced by waiter and refuses key_envelope_mismatch on created=False parity drift."""
    store = _open_store(tmp_path)
    try:
        _seed_session(store, "ses_primary", role="manager", seat="role:primary", seat_number=1, holds_seat=1)
        _seed_program(store, "[ap:PRGRK1]")
        _seed_session(
            store,
            "ses_cond_k",
            role="conductor",
            program="[ap:PRGRK1]",
            seat="program:[ap:PRGRK1]",
            seat_number=1,
            holds_seat=1,
        )
        _seed_session(store, "ses_wait_a", role="worker")
        _seed_session(store, "ses_wait_b", role="worker")
        _seed_session(store, "ses_tgt_1", role="worker")
        _seed_session(store, "ses_tgt_2", role="worker")

        m1 = _insert_message(store, key="work:k1", sender="ses_wait_a", to="ses_tgt_1")
        m2 = _insert_message(store, key="work:k2", sender="ses_wait_b", to="ses_tgt_2")
        now_ts = 1797354000.0  # 2026-12-15T17:00:00Z

        # 1. Distinct waiters using the same explicit --key K do NOT collide (namespaced by waiter).
        rc_a = oc_ring.main(
            ["--on", f"M-{m1}", "--key", "shared-k", "--json"],
            store=store,
            env=_env_oc("ses_wait_a"),
            now=now_ts,
        )
        assert rc_a == 0
        out_a = json.loads(capsys.readouterr().out)
        assert out_a["created"] is True
        assert out_a["to"] == "ses_wait_a"
        assert out_a["wake"] == f"covered:{m1}"
        assert out_a["key"] == "ring:ses_wait_a:shared-k"

        rc_b = oc_ring.main(
            ["--on", f"M-{m2}", "--key", "shared-k", "--json"],
            store=store,
            env=_env_oc("ses_wait_b"),
            now=now_ts + 1.0,
        )
        assert rc_b == 0
        out_b = json.loads(capsys.readouterr().out)
        assert out_b["created"] is True
        assert out_b["id"] != out_a["id"]
        assert out_b["to"] == "ses_wait_b"
        assert out_b["wake"] == f"covered:{m2}"
        assert out_b["key"] == "ring:ses_wait_b:shared-k"

        # Seated caller namespaces by its held seat waiter.
        cond_res = oc_ring.ring_on(store, m1, key="shared-k", env=_env_oc("ses_cond_k"), now=now_ts + 2.0)
        assert cond_res["created"] is True
        assert cond_res["to"] == "program:[ap:PRGRK1]"
        assert cond_res["key"] == "ring:program:[ap:PRGRK1]:shared-k"

        # 2. Same waiter repeating identical (to, wake, delivery) with --key K deduplicates cleanly (exit 0).
        rc_a_dup = oc_ring.main(
            ["--on", f"M-{m1}", "--key", "shared-k", "--json"],
            store=store,
            env=_env_oc("ses_wait_a"),
            now=now_ts + 3.0,
        )
        assert rc_a_dup == 0
        out_a_dup = json.loads(capsys.readouterr().out)
        assert out_a_dup["created"] is False
        assert out_a_dup["id"] == out_a["id"]

        # 3. Same waiter reusing --key K for a DIFFERENT target M-2 refuses key_envelope_mismatch (exit 4).
        with pytest.raises(StateRefused) as err_on:
            oc_ring.ring_on(store, m2, key="shared-k", env=_env_oc("ses_wait_a"), now=now_ts + 4.0)
        assert err_on.value.code == "key_envelope_mismatch"

        capsys.readouterr()
        rc_mismatch_on = oc_ring.main(
            ["--on", f"M-{m2}", "--key", "shared-k"],
            store=store,
            env=_env_oc("ses_wait_a"),
            now=now_ts + 5.0,
        )
        assert rc_mismatch_on == oc_ring.EXIT_ATTENTION
        assert "key_envelope_mismatch" in capsys.readouterr().err

        # 4. Timer --at with explicit --key K: namespaced per waiter, matching retry ok, mismatched time refuses.
        t_a = oc_ring.ring_at(store, "2026-12-15T18:00:00Z", key="t-shared", env=_env_oc("ses_wait_a"), now=now_ts)
        t_b = oc_ring.ring_at(store, "2026-12-15T19:00:00Z", key="t-shared", env=_env_oc("ses_wait_b"), now=now_ts)
        assert t_a["created"] is True and t_a["key"] == "timer:ses_wait_a:t-shared"
        assert t_b["created"] is True and t_b["key"] == "timer:ses_wait_b:t-shared"
        assert t_a["id"] != t_b["id"]

        t_a_same = oc_ring.ring_at(
            store, "2026-12-15T13:00:00-05:00", key="t-shared", env=_env_oc("ses_wait_a"), now=now_ts
        )
        assert t_a_same["created"] is False
        assert t_a_same["id"] == t_a["id"]

        capsys.readouterr()
        rc_mismatch_at = oc_ring.main(
            ["--at", "2026-12-15T20:00:00Z", "--key", "t-shared"],
            store=store,
            env=_env_oc("ses_wait_a"),
            now=now_ts,
        )
        assert rc_mismatch_at == oc_ring.EXIT_ATTENTION
        assert "key_envelope_mismatch" in capsys.readouterr().err

        # 5. Pre-existing row under the namespaced key with wrong `to` or `delivery` refuses key_envelope_mismatch.
        _insert_message(
            store,
            key="ring:ses_wait_a:wrong-to",
            kind="ring",
            sender="ses_wait_b",
            to="ses_wait_b",
            wake=f"covered:{m1}",
        )
        with pytest.raises(StateRefused) as err_to:
            oc_ring.ring_on(store, m1, key="wrong-to", env=_env_oc("ses_wait_a"), now=now_ts)
        assert err_to.value.code == "key_envelope_mismatch"

        with store.write("state") as tx:
            tx.execute(
                """INSERT INTO messages (
                    key, kind, sender, "to", body, wake, delivery, created_at, state, claims
                ) VALUES ('timer:ses_wait_a:wrong-deliv', 'ring', 'ses_wait_a', 'ses_wait_a',
                          'x', 'at:2026-12-15T18:00:00Z', 'queue', 1100.0, 'waiting', 0)"""
            )
        with pytest.raises(StateRefused) as err_deliv:
            oc_ring.ring_at(
                store, "2026-12-15T18:00:00Z", key="wrong-deliv", env=_env_oc("ses_wait_a"), now=now_ts
            )
        assert err_deliv.value.code == "key_envelope_mismatch"
    finally:
        store.close()


def test_oc_sh_checkin_dispatch_no_ring_checkin_alias_and_prompt_profiles(tmp_path: Path) -> None:
    """WO-9: every agents/** check-in invocation resolves via oc.sh checkin (exit 0), oc.sh ring checkin exits 2, and prompt_composer stays clean."""
    import prompt_composer
    from test_published_source_fixture import stage_bound_worktree_view

    repo_root = Path(__file__).resolve().parent.parent
    agents_dir = repo_root / "agents"
    checkin_re = re.compile(r"oc\.sh\s+([A-Za-z0-9_.\s-]*?\bcheckin)\b")
    extracted: list[tuple[str, list[str]]] = []
    for path in sorted(agents_dir.rglob("*.md")):
        text = path.read_text(encoding="utf-8")
        for match in checkin_re.finditer(text):
            tokens = match.group(1).split()
            extracted.append((str(path.relative_to(repo_root)), tokens))

    assert len({rel for rel, _ in extracted}) == 16
    unique_invocations = sorted({tuple(tokens) for _, tokens in extracted})
    assert unique_invocations == [("checkin",)]

    bound = stage_bound_worktree_view(tmp_path / "bound", checkout=repo_root)
    oc_sh = bound / "scripts/oc.sh"
    home_dir = tmp_path / "home"
    home_dir.mkdir()
    env = {**os.environ, "HOME": str(home_dir), "OC_PY": sys.executable}

    for tokens in unique_invocations:
        proc = subprocess.run(
            ["bash", str(oc_sh), *tokens, "--help"],
            capture_output=True,
            text=True,
            env=env,
            check=False,
        )
        assert proc.returncode == 0, f"{tokens}: {proc.stderr}"
        assert "usage: oc.sh checkin" in proc.stdout

    # No second `oc.sh ring checkin` alias beside `oc.sh checkin`.
    refused = subprocess.run(
        ["bash", str(oc_sh), "ring", "checkin", "--help"],
        capture_output=True,
        text=True,
        env=env,
        check=False,
    )
    assert refused.returncode == 2
    assert "oc.sh checkin" in refused.stderr

    # `oc.sh ring --help` names only `oc.sh checkin`, never `oc.sh ring checkin`.
    ring_help = subprocess.run(
        ["bash", str(oc_sh), "ring", "--help"],
        capture_output=True,
        text=True,
        env=env,
        check=False,
    )
    assert ring_help.returncode == 0, ring_help.stderr
    normalized_ring_help = " ".join(ring_help.stdout.split())
    assert "oc.sh checkin" in normalized_ring_help
    assert "ring checkin" not in normalized_ring_help

    # Prompt composer profiles remain green.
    assert prompt_composer.check_all_profiles() == []
