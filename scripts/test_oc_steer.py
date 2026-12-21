"""Focused CLI visibility tests for oc_steer._run_impl (neon_prompt_open and already-closed target warnings)."""
from __future__ import annotations

import hashlib
import os
from pathlib import Path
import sys
from typing import Any

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))

import oc_steer  # noqa: E402
from engine import identity  # noqa: E402
from engine.state import messages as state_messages, process as state_process, schema as state_schema  # noqa: E402
from engine.store import Store  # noqa: E402


def _setup_fake_proc(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *, pid: int = 7771, pid_start: int = 8881) -> str:
    boot_id = "boot-steer-vis-1"
    fake_proc = tmp_path / "proc"
    fake_proc.mkdir(exist_ok=True)
    fake_boot = tmp_path / "boot_id"
    fake_boot.write_text(boot_id + "\n", encoding="utf-8")
    pdir = fake_proc / str(pid)
    pdir.mkdir(exist_ok=True)
    stat_line = f"{pid} (agy) S " + "0 " * 18 + f"{pid_start}\n"
    (pdir / "stat").write_text(stat_line, encoding="utf-8")
    monkeypatch.setattr(state_process, "PROC", fake_proc)
    monkeypatch.setattr(state_process, "BOOT_ID_PATH", fake_boot)
    return boot_id


def _seed_store(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[Store, dict[str, str]]:
    boot_id = _setup_fake_proc(tmp_path, monkeypatch)

    store = Store.open(tmp_path / "steer_vis.sqlite3", create=True)
    state_schema.ensure(store)
    from engine.operations import schema as ops_schema
    from engine.purge import schema as purge_schema
    from engine.supervision import schema as sup_schema
    ops_schema.ensure(store)
    purge_schema.ensure(store)
    sup_schema.ensure(store)

    with store.write("state") as tx:
        tx.execute(
            "INSERT INTO programs(id, kind, title, started_at, started_by, excluded_families, lifecycle) "
            "VALUES ('[ap:STVIS1]', 'quick', 'Steer Vis', 100.0, 'ses_cond', '[]', 'open')"
        )
        tx.execute(
            "INSERT INTO sessions(id, engine, role, program_kind, holds_seat, covered_seq, close_on_done, started_at) "
            "VALUES ('ses_cond', 'opencode', 'conductor', 'freestanding', 0, 0, 0, 100.0)"
        )
        # 1. Open Neon direct worker with close_on_done=1 and an OPEN prompt (passed, replied_at IS NULL)
        tx.execute(
            """INSERT INTO sessions(
                id, engine, program, role, program_kind, model, requested_model, generation, pid, pid_start, boot_id,
                binding_sha256, holds_seat, covered_seq, context_tokens, context_window, close_on_done, started_at
            ) VALUES (
                'agy_open_prompt', 'antigravity', '[ap:STVIS1]', 'worker', 'program',
                'antigravity/gemini-4-neon', 'antigravity/gemini-4-neon',
                1, 7771, 8881, ?, ?, 0, 0, 50000, 1048576, 1, 100.0
            )""",
            (boot_id, hashlib.sha256(b"tok-open").hexdigest()),
        )
        m_open, _ = state_messages.insert_message(
            tx, key="open-p1", kind="steer", sender="ses_cond", to="agy_open_prompt", body="prompt 1", delivery="steer"
        )
        tx.execute(
            "UPDATE messages SET state = 'passed', passed_to = 'agy_open_prompt', generation = 1, passed_seq = 1, replied_at = NULL WHERE id = ?",
            (m_open["id"],),
        )

        # 2. Seated Neon Conductor holding program:[ap:STVIS1] with an OPEN prompt
        tx.execute(
            """INSERT INTO sessions(
                id, engine, program, role, program_kind, model, requested_model, generation, pid, pid_start, boot_id,
                binding_sha256, seat, seat_number, holds_seat, covered_seq, context_tokens, context_window, close_on_done, started_at
            ) VALUES (
                'agy_seat_holder', 'antigravity', '[ap:STVIS1]', 'conductor', 'program',
                'antigravity/gemini-4-neon', 'antigravity/gemini-4-neon',
                1, 7771, 8881, ?, ?, 'program:[ap:STVIS1]', 1, 1, 0, 50000, 1048576, 0, 100.0
            )""",
            (boot_id, hashlib.sha256(b"tok-seat").hexdigest()),
        )
        m_seat_p, _ = state_messages.insert_message(
            tx, key="seat-p1", kind="steer", sender="ses_cond", to="agy_seat_holder", body="seat p1", delivery="steer"
        )
        tx.execute(
            "UPDATE messages SET state = 'passed', passed_to = 'agy_seat_holder', generation = 1, passed_seq = 1, replied_at = NULL WHERE id = ?",
            (m_seat_p["id"],),
        )
        tx.execute(
            "UPDATE sessions SET seat_input = ? WHERE id = 'agy_seat_holder'",
            (m_seat_p["id"],),
        )

        # 3. Idle Neon worker (replied_at IS NOT NULL -> 'no prompt open')
        tx.execute(
            """INSERT INTO sessions(
                id, engine, program, role, program_kind, model, requested_model, generation, pid, pid_start, boot_id,
                binding_sha256, holds_seat, covered_seq, context_tokens, context_window, close_on_done, started_at
            ) VALUES (
                'agy_idle', 'antigravity', '[ap:STVIS1]', 'worker', 'program',
                'antigravity/gemini-4-neon', 'antigravity/gemini-4-neon',
                1, 7771, 8881, ?, ?, 0, 0, 50000, 1048576, 1, 100.0
            )""",
            (boot_id, hashlib.sha256(b"tok-idle").hexdigest()),
        )
        m_idle, _ = state_messages.insert_message(
            tx, key="idle-p1", kind="steer", sender="ses_cond", to="agy_idle", body="idle p1", delivery="steer"
        )
        tx.execute(
            "UPDATE messages SET state = 'passed', passed_to = 'agy_idle', generation = 1, passed_seq = 1, replied_at = 110.0 WHERE id = ?",
            (m_idle["id"],),
        )

        # 4. Already-closed direct Neon worker
        tx.execute(
            """INSERT INTO sessions(
                id, engine, program, role, program_kind, model, requested_model, generation, pid, pid_start, boot_id,
                binding_sha256, holds_seat, covered_seq, context_tokens, context_window, close_on_done, live_state, started_at
            ) VALUES (
                'agy_already_closed', 'antigravity', '[ap:STVIS1]', 'worker', 'program',
                'antigravity/gemini-4-neon', 'antigravity/gemini-4-neon',
                1, 7771, 8881, ?, ?, 0, 0, 50000, 1048576, 1, 'stopped', 100.0
            )""",
            (boot_id, hashlib.sha256(b"tok-closed").hexdigest()),
        )
        tx.execute(
            "UPDATE sessions SET live_state = 'running', last_activity_at = 100 WHERE live_state IS NULL"
        )
    return store, {"OPENCODE_SESSION_ID": "ses_cond"}


def test_steer_reports_queue_holds_and_stopped_targets_without_a_closed_refusal(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """CLI visibility: oc_steer reports neon_prompt_open on direct/seat targets and keyed retries, warns on already-closed direct targets, and never refuses close_on_done=1."""
    store, caller_env = _seed_store(tmp_path, monkeypatch)
    steer_file = tmp_path / "steer.txt"
    steer_file.write_text("Please pause before editing.", encoding="utf-8")

    try:
        ap = oc_steer.build_parser()

        # An explicitly queued message reports its recorded hold without refusing close_on_done.
        out1: list[str] = []
        err1: list[str] = []
        args1 = ap.parse_args(["--sid", "agy_open_prompt", "--writes", "--queue", "--key", "k-open-1", "--file", str(steer_file)])
        rc1 = oc_steer._run_impl(args1, store=store, env=caller_env, out=out1.append, err_out=err1.append)
        assert rc1 == 0
        assert err1 == []
        assert len(out1) == 2
        assert out1[0].startswith("M-") and "to=agy_open_prompt" in out1[0] and "state=waiting" in out1[0]
        assert "neon_prompt_open" in out1[1]
        assert "waiting_mail_pending" in out1[1]
        assert "turn boundary" in out1[1]

        # 2. Keyed retry hit on the same open-prompt Neon message STILL reports receipt + neon_prompt_open!
        out2: list[str] = []
        err2: list[str] = []
        rc2 = oc_steer._run_impl(args1, store=store, env=caller_env, out=out2.append, err_out=err2.append)
        assert rc2 == 0
        assert err2 == []
        assert len(out2) == 2
        assert out2[0] == out1[0]
        assert "neon_prompt_open" in out2[1]

        # 3. Seat target program:[ap:STVIS1] whose current holder is Neon with prompt open -> reports neon_prompt_open naming holder!
        out3: list[str] = []
        args3 = ap.parse_args(["[ap:STVIS1]", "--writes", "--queue", "--file", str(steer_file)])
        rc3 = oc_steer._run_impl(args3, store=store, env=caller_env, out=out3.append)
        assert rc3 == 0
        assert len(out3) == 2
        assert "to=program:[ap:STVIS1]" in out3[0]
        assert "neon_prompt_open" in out3[1]
        assert "agy_seat_holder" in out3[1]

        # 4. Idle Neon worker (no prompt open) -> ordinary single-line receipt, ZERO neon_prompt_open warning!
        out4: list[str] = []
        args4 = ap.parse_args(["--sid", "agy_idle", "--writes", "--file", str(steer_file)])
        rc4 = oc_steer._run_impl(args4, store=store, env=caller_env, out=out4.append)
        assert rc4 == 0
        assert len(out4) == 1
        assert "to=agy_idle" in out4[0]

        # A stopped direct target stores the input and reports its ordinary wake.
        out5: list[str] = []
        args5 = ap.parse_args(["--sid", "agy_already_closed", "--writes", "--file", str(steer_file)])
        rc5 = oc_steer._run_impl(args5, store=store, env=caller_env, out=out5.append)
        assert rc5 == 0
        assert len(out5) == 2
        assert "to=agy_already_closed" in out5[0]
        assert "stopped" in out5[1]
        assert "wakes" in out5[1]

        # Default steers and asks must not claim a native turn-boundary hold.
        for kind in ("--writes", "--asks"):
            ordinary: list[str] = []
            args = ap.parse_args(["--sid", "agy_open_prompt", kind, "--file", str(steer_file)])
            assert oc_steer._run_impl(args, store=store, env=caller_env, out=ordinary.append) == 0
            assert len(ordinary) == 1 and "delivery=steer" in ordinary[0]
    finally:
        store.close()
