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


def test_mail_answer_preserves_receipts_and_reports_a_stopped_asker_wake(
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
                    binding_sha256, holds_seat, covered_seq, close_on_done, live_state, started_at
                ) VALUES (
                    'agy_asker_closed', 'antigravity', '[ap:RMVIS1]', 'worker', 'program',
                    1, 7781, 8891, ?, ?, 0, 0, 1, 'stopped', 100.0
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

        with store.write("state") as tx:
            tx.execute(
                "UPDATE sessions SET live_state = 'running', last_activity_at = 100 WHERE live_state IS NULL"
            )
        appended_records: list[str] = []

        def fake_append(record_ap: str, msg: dict[str, Any], body: str, *, wf_factory=None) -> dict[str, Any]:
            appended_records.append(record_ap)
            return {"record": record_ap, "appended": True}

        monkeypatch.setattr(oc_room, "_append_answer_display", fake_append)
        room = Room.over(store)
        caller_env = {"OPENCODE_SESSION_ID": "ses_cond"}

        # An answer steers the open native prompt and retains its correlated record.
        ans1 = oc_room._mail_answer(
            room, {"target": f"M-{ask_open['id']}", "file": str(ans_file)}, env=caller_env
        )
        assert ans1["ok"] is True
        assert ans1["data"]["kind"] == "answer"
        assert ans1["data"]["to"] == "agy_asker_open"
        assert ans1["data"]["created"] is True
        assert ans1["data"]["display"] == {"record": "[ap:REC001]", "appended": True}
        assert appended_records == ["[ap:REC001]"]
        assert "delivery_notice" not in ans1["data"]
        err1 = capsys.readouterr().err
        assert err1 == ""
        # Primary text presentation preserved
        presented = oc_room.present(ans1, "answer")
        assert f"M-{ans1['data']['id']}" in presented and "answer" in presented

        # A stopped asker receives a stored answer that wakes it.
        ans2 = oc_room._mail_answer(
            room, {"target": f"M-{ask_closed['id']}", "file": str(ans_file)}, env=caller_env
        )
        assert ans2["ok"] is True
        assert ans2["data"]["delivery_notice"]["code"] == "stopped"
        err2 = capsys.readouterr().err
        assert "stopped" in err2
        assert "wakes" in err2

        # 3. Idle Neon asker: zero warning, no delivery_notice key added!
        ans3 = oc_room._mail_answer(
            room, {"target": f"M-{ask_idle['id']}", "file": str(ans_file)}, env=caller_env
        )
        assert ans3["ok"] is True
        assert "delivery_notice" not in ans3["data"]
        assert capsys.readouterr().err == ""
    finally:
        store.close()


def test_room_purge_pk_reader_distinguishes_states_not_found_and_unknown_coverage(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """P3 acceptance test (§5.5 / Tower F1): read-only `oc.sh room purge <target> [--json]` delegates
    directly to Room.purge(target), distinguishing present states, not_found (exit 4), unknown_coverage
    (exit 5, including @_query reader-floor StaleBuildError), startup stale_build (exit 75), missing store
    (exit 4), invalid_argument (exit 2), and read-only non-mutation."""
    import json
    import sqlite3
    from engine.purge import schema as purge_schema
    from engine.store import StaleBuildError

    db = tmp_path / "room_purge.sqlite3"
    store = Store.open(db, create=True)
    state_schema.ensure(store)
    purge_schema.ensure(store)
    purged_id = "agy-11111111-2222-4333-8444-555555555555"
    pending_id = "agy-22222222-2222-4333-8444-555555555555"
    restored_id = "cc-33333333-2222-4333-8444-555555555555"
    try:
        with store.write("purge") as tx:
            tx.execute(
                "INSERT INTO purges (target, engine, engine_session_id, state, plan_count, "
                "members_json, started_at, started_by, ended_at, why) "
                "VALUES (?, 'antigravity', 'native-1111', 'purged', 1, '[]', "
                "'2026-12-18T12:00:00Z', 'ses_op', '2026-12-18T12:01:00Z', 'carried_boot:b1->b2')",
                (purged_id,),
            )
            tx.execute(
                "INSERT INTO purges (target, engine, engine_session_id, state, plan_count) "
                "VALUES (?, 'antigravity', 'native-2222', 'pending', 0)",
                (pending_id,),
            )
            tx.execute(
                "INSERT INTO purges (target, engine, engine_session_id, state, plan_count, "
                "restored_at, restored_by) "
                "VALUES (?, 'claude', 'native-3333', 'restored', 1, '2026-12-18T13:00:00Z', 'ses_op')",
                (restored_id,),
            )
        rows_before = store.read("SELECT target, state, ended_at, why FROM purges ORDER BY target")
    finally:
        store.close()

    # 1. Present 'purged' row: JSON returns exit 0 + all 16 Room._project_purge fields; text mode concise.
    rc_purged = oc_room.main(["purge", purged_id, "--json", "--db", str(db)])
    out_purged = json.loads(capsys.readouterr().out)
    assert rc_purged == 0
    assert out_purged["ok"] is True
    data = out_purged["data"]
    expected_keys = {
        "target", "engine", "engine_session_id", "state", "plan_count", "planned_at",
        "plan_notice_key", "archive_path", "archive_sha256", "members_json",
        "started_at", "started_by", "ended_at", "why", "restored_at", "restored_by",
    }
    assert expected_keys.issubset(data.keys())
    assert data["target"] == purged_id
    assert data["engine"] == "antigravity"
    assert data["state"] == "purged"
    assert data["ended_at"] == "2026-12-18T12:01:00Z"
    assert data["why"] == "carried_boot:b1->b2"

    rc_text = oc_room.main(["purge", purged_id, "--db", str(db)])
    out_text = capsys.readouterr().out.strip()
    assert rc_text == 0
    assert f"purge:{purged_id}" in out_text
    assert "antigravity" in out_text and "purged" in out_text
    assert "ended 2026-12-18T12:01:00Z" in out_text
    assert "why carried_boot:b1->b2" in out_text
    assert "as of " in out_text

    # 2. Present 'pending' and 'restored' rows return exit 0 with exact states.
    for tgt, expected_state in ((pending_id, "pending"), (restored_id, "restored")):
        rc_state = oc_room.main(["purge", tgt, "--json", "--db", str(db)])
        ans_state = json.loads(capsys.readouterr().out)
        assert rc_state == 0
        assert ans_state["ok"] is True
        assert ans_state["data"]["state"] == expected_state

    # 3. Missing target returns exit 4 with not_found (never completion).
    rc_miss = oc_room.main(["purge", "agy-00000000-0000-4000-8000-000000000000", "--json", "--db", str(db)])
    ans_miss = json.loads(capsys.readouterr().out)
    assert rc_miss == 4
    assert ans_miss["ok"] is False
    assert ans_miss["error"]["code"] == "not_found"

    # 4. DB without purges table returns exit 5 with unknown_coverage.
    db_no_purges = tmp_path / "room_no_purges.sqlite3"
    s_np = Store.open(db_no_purges, create=True)
    try:
        state_schema.ensure(s_np)
    finally:
        s_np.close()
    rc_np = oc_room.main(["purge", purged_id, "--json", "--db", str(db_no_purges)])
    ans_np = json.loads(capsys.readouterr().out)
    assert rc_np == 5
    assert ans_np["ok"] is False
    assert ans_np["error"]["code"] == "unknown_coverage"

    # 5. Reader-floor failure inside @_query returns unknown_coverage (exit 5); startup StaleBuildError returns exit 75.
    db_stale = tmp_path / "room_stale_floor.sqlite3"
    s_st = Store.open(db_stale, create=True)
    try:
        state_schema.ensure(s_st)
        purge_schema.ensure(s_st)
    finally:
        s_st.close()
    raw_con = sqlite3.connect(str(db_stale))
    try:
        raw_con.execute("UPDATE engine_schema SET min_reader_version = 999 WHERE name = 'state'")
        raw_con.commit()
    finally:
        raw_con.close()
    rc_floor = oc_room.main(["purge", purged_id, "--json", "--db", str(db_stale)])
    ans_floor = json.loads(capsys.readouterr().out)
    assert rc_floor == 5
    assert ans_floor["ok"] is False
    assert ans_floor["error"]["code"] == "unknown_coverage"

    def _raise_stale(*args, **kwargs):
        raise StaleBuildError("state", 999, 10, floor_kind="reader")

    monkeypatch.setattr(oc_room.Room, "open", staticmethod(_raise_stale))
    rc_stale = oc_room.main(["purge", purged_id, "--json", "--db", str(db)])
    ans_stale = json.loads(capsys.readouterr().out)
    assert rc_stale == 75
    assert ans_stale["ok"] is False
    assert ans_stale["error"]["code"] == "stale_build"
    monkeypatch.undo()

    # 6. Missing store file fails closed as non-success (Store.reader raises StoreError without .code ->
    #    oc_room.main maps to unknown_coverage exit 5 while retaining store_missing detail; typed store_missing/
    #    store_maintenance codes map to exit 4 in exit_code; neither is ever completion).
    rc_missing_db = oc_room.main(["purge", purged_id, "--json", "--db", str(tmp_path / "missing.sqlite3")])
    ans_missing_db = json.loads(capsys.readouterr().out)
    assert rc_missing_db == 5
    assert ans_missing_db["ok"] is False
    assert ans_missing_db["error"]["code"] == "unknown_coverage"
    assert "store_missing:" in ans_missing_db["error"]["message"]
    assert oc_room.exit_code({"ok": False, "error": {"code": "store_missing", "message": "missing"}}, "purge") == 4
    assert oc_room.exit_code({"ok": False, "error": {"code": "store_maintenance", "message": "locked"}}, "purge") == 4

    # 7. --fresh and blank target return exit 2 with invalid_argument.
    rc_fresh = oc_room.main(["purge", purged_id, "--fresh", "--json", "--db", str(db)])
    ans_fresh = json.loads(capsys.readouterr().out)
    assert rc_fresh == 2
    assert ans_fresh["ok"] is False
    assert ans_fresh["error"]["code"] == "invalid_argument"

    rc_blank = oc_room.main(["purge", "   ", "--json", "--db", str(db)])
    ans_blank = json.loads(capsys.readouterr().out)
    assert rc_blank == 2
    assert ans_blank["ok"] is False
    assert ans_blank["error"]["code"] == "invalid_argument"

    # 8. Strict read-only admission: _command_verb is False and zero rows were modified.
    parsed = oc_room.parser().parse_args(["purge", purged_id])
    assert oc_room._command_verb(parsed) is False
    check_store = Store.reader(db)
    try:
        rows_after = check_store.read("SELECT target, state, ended_at, why FROM purges ORDER BY target")
    finally:
        check_store.close()
    assert rows_after == rows_before


def test_room_session_resolves_unique_prefix_and_preserves_ambiguous_or_not_found(tmp_path: Path, capsys):
    import json
    from engine.purge.schema import ensure as ensure_purge
    from engine.state.schema import ensure as ensure_state

    db = tmp_path / "prefix_session.sqlite3"
    store = Store.open(db, create=True)
    try:
        ensure_state(store)
        ensure_purge(store)
        with store.write("state") as tx:
            tx.execute(
                "INSERT INTO sessions(id, engine, role, program_kind, holds_seat, covered_seq, close_on_done, started_at, live_state, last_activity_at) "
                "VALUES ('cc-aabbccdd-1111-4111-8111-111111111111', 'claude', 'worker', 'freestanding', 0, 0, 1, 100.0, 'running', 100.0), "
                "('cc-deadbeef-1111-4111-8111-111111111111', 'claude', 'worker', 'freestanding', 0, 0, 1, 101.0, 'running', 101.0), "
                "('cc-deadbeef-2222-4222-8222-222222222222', 'claude', 'worker', 'freestanding', 0, 0, 1, 102.0, 'running', 102.0)"
            )
    finally:
        store.close()

    # Unique prefix resolves to the full session view.
    rc = oc_room.main(["session", "cc-aabbccdd", "--index-only", "--json", "--db", str(db)])
    ans = json.loads(capsys.readouterr().out)
    assert rc == 0 and ans["ok"] is True
    assert ans["data"]["id"] == "cc-aabbccdd-1111-4111-8111-111111111111"

    # Ambiguous prefix returns ambiguous_prefix.
    rc_amb = oc_room.main(["session", "cc-deadbeef", "--index-only", "--json", "--db", str(db)])
    ans_amb = json.loads(capsys.readouterr().out)
    assert rc_amb != 0 and ans_amb["ok"] is False
    assert ans_amb["error"]["code"] == "ambiguous_prefix"

    # Unknown prefix returns not_found.
    rc_miss = oc_room.main(["session", "cc-00000000", "--index-only", "--json", "--db", str(db)])
    ans_miss = json.loads(capsys.readouterr().out)
    assert rc_miss != 0 and ans_miss["ok"] is False
    assert ans_miss["error"]["code"] == "not_found"
