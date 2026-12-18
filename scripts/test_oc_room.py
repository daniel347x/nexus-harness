"""Focused CLI visibility tests for oc_room._mail_answer (neon_prompt_open and already-closed target warnings)."""
from __future__ import annotations

import hashlib
from pathlib import Path
import sys
from typing import Any

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))

import oc_room  # noqa: E402
from engine import identity  # noqa: E402
from engine.room import Room  # noqa: E402
from engine.state import messages as state_messages, process as state_process, schema as state_schema  # noqa: E402
from engine.store import Store  # noqa: E402


def _setup_fake_proc(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *, pid: int = 7781, pid_start: int = 8891) -> str:
    boot_id = "boot-room-ans-1"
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


def test_mail_answer_reports_neon_prompt_open_and_closed_warning_preserving_receipt_and_display(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """CLI visibility: oc_room._mail_answer distinguishes queued Neon boundary delivery and closed target without changing admission, record display, or JSON contract."""
    boot_id = _setup_fake_proc(tmp_path, monkeypatch)

    store = Store.open(tmp_path / "room_ans.sqlite3", create=True)
    state_schema.ensure(store)
    from engine.desk import schema as desk_schema
    from engine.operations import schema as ops_schema
    from engine.purge import schema as purge_schema
    from engine.supervision import schema as sup_schema
    desk_schema.ensure(store)
    ops_schema.ensure(store)
    purge_schema.ensure(store)
    sup_schema.ensure(store)

    ans_file = tmp_path / "ans.txt"
    ans_file.write_text("Approved; proceed with R3.", encoding="utf-8")

    try:
        with store.write("state") as tx:
            tx.execute(
                "INSERT INTO programs(id, kind, title, started_at, started_by, excluded_families, lifecycle) "
                "VALUES ('[ap:RMVIS1]', 'quick', 'Room Vis', 100.0, 'ses_cond', '[]', 'open')"
            )
            tx.execute(
                "INSERT INTO sessions(id, engine, role, program_kind, holds_seat, covered_seq, close_on_done, started_at) "
                "VALUES ('ses_cond', 'opencode', 'conductor', 'freestanding', 0, 0, 0, 100.0)"
            )
            # 1. Neon asker with close_on_done=1 and OPEN prompt
            tx.execute(
                """INSERT INTO sessions(
                    id, engine, program, role, program_kind, generation, pid, pid_start, boot_id,
                    binding_sha256, holds_seat, covered_seq, close_on_done, started_at
                ) VALUES (
                    'agy_asker_open', 'antigravity', '[ap:RMVIS1]', 'worker', 'program',
                    1, 7781, 8891, ?, ?, 0, 0, 1, 100.0
                )""",
                (boot_id, hashlib.sha256(b"tok-a1").hexdigest()),
            )
            m_p1, _ = state_messages.insert_message(
                tx, key="rm-p1", kind="steer", sender="ses_cond", to="agy_asker_open", body="task", delivery="steer"
            )
            tx.execute(
                "UPDATE messages SET state = 'passed', passed_to = 'agy_asker_open', generation = 1, passed_seq = 1, replied_at = NULL WHERE id = ?",
                (m_p1["id"],),
            )
            ask_open, _ = state_messages.insert_message(
                tx, key="rm-ask-open", kind="ask", sender="agy_asker_open", to="ses_cond", body="May I?", record="[ap:REC001]", delivery="queue"
            )

            # 2. Already-closed Neon asker
            tx.execute(
                """INSERT INTO sessions(
                    id, engine, program, role, program_kind, generation, pid, pid_start, boot_id,
                    binding_sha256, holds_seat, covered_seq, close_on_done, close_requested_at, started_at
                ) VALUES (
                    'agy_asker_closed', 'antigravity', '[ap:RMVIS1]', 'worker', 'program',
                    1, 7781, 8891, ?, ?, 0, 0, 1, 120.0, 100.0
                )""",
                (boot_id, hashlib.sha256(b"tok-a2").hexdigest()),
            )
            ask_closed, _ = state_messages.insert_message(
                tx, key="rm-ask-closed", kind="ask", sender="agy_asker_closed", to="ses_cond", body="Too late?", delivery="queue"
            )

            # 3. Idle Neon asker (no prompt open)
            tx.execute(
                """INSERT INTO sessions(
                    id, engine, program, role, program_kind, generation, pid, pid_start, boot_id,
                    binding_sha256, holds_seat, covered_seq, close_on_done, started_at
                ) VALUES (
                    'agy_asker_idle', 'antigravity', '[ap:RMVIS1]', 'worker', 'program',
                    1, 7781, 8891, ?, ?, 0, 0, 1, 100.0
                )""",
                (boot_id, hashlib.sha256(b"tok-a3").hexdigest()),
            )
            m_idle, _ = state_messages.insert_message(
                tx, key="rm-p-idle", kind="steer", sender="ses_cond", to="agy_asker_idle", body="done", delivery="steer"
            )
            tx.execute(
                "UPDATE messages SET state = 'passed', passed_to = 'agy_asker_idle', generation = 1, passed_seq = 1, replied_at = 110.0 WHERE id = ?",
                (m_idle["id"],),
            )
            ask_idle, _ = state_messages.insert_message(
                tx, key="rm-ask-idle", kind="ask", sender="agy_asker_idle", to="ses_cond", body="Idle?", delivery="queue"
            )

        appended_records: list[str] = []

        def fake_append(record_ap: str, msg: dict[str, Any], body: str, *, wf_factory=None) -> dict[str, Any]:
            appended_records.append(record_ap)
            return {"record": record_ap, "appended": True}

        monkeypatch.setattr(oc_room, "_append_answer_display", fake_append)
        room = Room.over(store)
        caller_env = {"OPENCODE_SESSION_ID": "ses_cond"}

        # 1. Open-prompt Neon asker: commits answer, appends display record, emits neon_prompt_open warning!
        ans1 = oc_room._mail_answer(
            room, {"target": f"M-{ask_open['id']}", "file": str(ans_file)}, env=caller_env
        )
        assert ans1["ok"] is True
        assert ans1["data"]["kind"] == "answer"
        assert ans1["data"]["to"] == "agy_asker_open"
        assert ans1["data"]["created"] is True
        assert ans1["data"]["display"] == {"record": "[ap:REC001]", "appended": True}
        assert appended_records == ["[ap:REC001]"]
        assert ans1["data"]["delivery_notice"]["code"] == "neon_prompt_open"
        assert "waiting_mail_pending" in ans1["data"]["delivery_notice"]["message"]
        err1 = capsys.readouterr().err
        assert "neon_prompt_open" in err1
        assert "turn boundary" in err1
        # Primary text presentation preserved
        presented = oc_room.present(ans1, "answer")
        assert f"M-{ans1['data']['id']}" in presented and "answer" in presented

        # 2. Already-closed direct target: commits answer + emits honest closed warning!
        ans2 = oc_room._mail_answer(
            room, {"target": f"M-{ask_closed['id']}", "file": str(ans_file)}, env=caller_env
        )
        assert ans2["ok"] is True
        assert ans2["data"]["delivery_notice"]["code"] == "target_closed"
        err2 = capsys.readouterr().err
        assert "target_closed" in err2
        assert "session_closed" in err2

        # 3. Idle Neon asker: zero warning, no delivery_notice key added!
        ans3 = oc_room._mail_answer(
            room, {"target": f"M-{ask_idle['id']}", "file": str(ans_file)}, env=caller_env
        )
        assert ans3["ok"] is True
        assert "delivery_notice" not in ans3["data"]
        assert capsys.readouterr().err == ""
    finally:
        store.close()
