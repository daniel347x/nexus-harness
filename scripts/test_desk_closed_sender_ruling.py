"""Range 4B real-owner tests: Desk closed-sender ask disposition, delivery-aware to-program
projection, and single Room.active_answer_for answer-chain ownership ([ap:TDTYRZ] rev 4 §3.7 / R4.1-R4.3).

Exercises real private Store + Desk + Room + Mail + oc_desk + oc_room + memory.desk_records owners
against isolated tmp_path databases (zero SQLite/Room/Desk doubles, zero live state I/O).
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any

import pytest
import yaml

import oc_client
import oc_desk
import oc_room
from engine import identity
from engine.desk import Desk, store as desk_store
from engine.msg.store import Mail
from engine.room import Room
from engine.state import (
    StateRefused,
    VALID_EXTENSION_INTERFACES,
    cutover,
    process as state_process,
    programs as state_programs,
)
from engine.store import Store
from memory import desk_records as records

WORKTREE_ROOT = Path(__file__).resolve().parent.parent

_CATALOG = {
    "models": {
        "anthropic/claude-opus-5-5": {"family": "claude"},
        "openai/gpt-6-sol": {"family": "openai"},
        "deepseek/deepseek-4.1": {"family": "deepseek"},
    },
    "rules": {
        "no_chinese": ["deepseek", "qwen", "glm"],
    },
}


def _env(sid: str) -> dict[str, str]:
    return {"OPENCODE_SESSION_ID": sid}


def _make_cfg(tmp_path: Path, store_path: Path) -> dict[str, Any]:
    return {
        "engine_store_path": str(store_path),
        "state_dir": str(tmp_path / "mem-state"),
        "cache_dir": str(tmp_path / "mem-cache"),
        "index_path": str(tmp_path / "mem-cache" / "index.sqlite3"),
        "nexus_data": str(tmp_path / "nexus-data"),
        "fresh_days": 30,
        "workflowy": {
            "permission_page": "[ap:9CZAZP]",
            "desk_page": "[ap:DGIFE2]",
            "working_parent": "[ap:U3KYEY]",
        },
        "desk_reports": {
            "dock": "[ap:S1GYXQ]",
            "writer": {"model": "openai/gpt-6-sol", "effort": "high", "context_target": 0.6},
            "for": ["to-dan"],
        },
        "seats": {
            "desk": {"model": "openai/gpt-6-sol", "effort": "high", "context_target": 0.6},
            "proxy": {"model": "openai/gpt-6-sol", "effort": "high", "context_target": 0.6},
        },
    }


def _setup_fake_proc(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    *,
    alive_pids: tuple[tuple[int, int], ...] = ((7701, 8801),),
    boot_id: str = "boot-r4b-1",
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


def _patch_opencode_sessions(monkeypatch: pytest.MonkeyPatch, prefix: str = "ses_r4b_run") -> dict[str, int]:
    counter = {"n": 0}

    def _fake_create(**_kw: Any) -> dict[str, str]:
        counter["n"] += 1
        return {"id": f"{prefix}_{counter['n']}"}

    monkeypatch.setattr(oc_client, "oc_create_session", _fake_create)
    monkeypatch.setattr(oc_client, "oc_put_instruction_entry", lambda *a, **kw: (204, None))
    return counter


def _open_world(tmp_path: Path) -> tuple[Store, Room, Desk, dict[str, Any]]:
    store_path = tmp_path / "engine.sqlite3"
    store = Store.open(store_path, create=True)
    exts = identity.load_extension_fillers()
    required_schemas = {"state", "desk"}
    for iface in VALID_EXTENSION_INTERFACES:
        for piece, _hook in exts.hooks_for(iface):
            required_schemas.update(exts.store_modules_for(piece, iface))
    for schema_name, ensure_fn in cutover.KEPT_SCHEMA_ENSURERS:
        if schema_name in required_schemas:
            ensure_fn(store)

    with store.write("state") as tx:
        for sid, engine, role, seat, holds, prog, close_at in (
            ("ses_primary", "opencode", "manager", "role:primary", 1, None, None),
            ("ses_inbox", "opencode", "inbox", "role:inbox", 1, None, None),
            ("ses_desk", "opencode", "desk", "role:desk", 1, None, None),
            ("ses_asker_open", "opencode", "conductor", None, 0, "[ap:PRGOPN]", None),
            ("ses_asker_closed", "opencode", "conductor", "program:[ap:PRGCLS]", 0, "[ap:PRGCLS]", 250.0),
            ("ses_prog_open", "opencode", "conductor", "program:[ap:PRGOPN]", 1, "[ap:PRGOPN]", None),
            ("ses_prog_closed", "opencode", "conductor", "program:[ap:PRGCLS]", 1, "[ap:PRGCLS]", 260.0),
        ):
            tx.execute(
                """INSERT INTO sessions
                   (id, engine, role, program, program_kind, seat, holds_seat,
                    close_on_done, covered_seq, started_at, close_requested_at, close_requested_by)
                   VALUES (?, ?, ?, ?, ?, ?, ?, 0, 0, 100.0, ?, ?)""",
                (
                    sid,
                    engine,
                    role,
                    prog,
                    "program" if prog else "freestanding",
                    seat,
                    holds,
                    close_at,
                    "ses_primary" if close_at is not None else None,
                ),
            )
        for pid, title in (
            ("[ap:PRGOPN]", "Open Deliverable Program"),
            ("[ap:PRGCLS]", "Closed Holder Program"),
            ("[ap:PRGNEO]", "Neon Holder Program"),
        ):
            state_programs.birth(
                tx,
                id=pid,
                kind="full",
                title=title,
                started_by="ses_primary",
                excluded_families=[],
                env=_env("ses_primary"),
                now=100.0,
            )
        # Mark ses_prog_open's startup seat_input passed so inspect_recipient reports deliverable.
        cur = tx.execute(
            """INSERT INTO messages (
                key, kind, sender, "to", body, wake, delivery, created_at,
                state, passed_to, native_id, generation, claims, marked_at, passed_at, passed_seq
            ) VALUES (
                'seat-m1:ses_prog_open', 'steer', 'ses_primary', 'program:[ap:PRGOPN]',
                'Startup M1', 'now', 'steer', 105.0, 'passed', 'ses_prog_open', 'nat-m1', 1, 1, 105.0, 106.0, 1
            )"""
        )
        tx.execute("UPDATE sessions SET seat_input = ? WHERE id = 'ses_prog_open'", (int(cur.lastrowid),))

    with store.write("state") as tx:
        tx.execute(
            "UPDATE sessions SET live_state=CASE WHEN close_requested_at IS NULL THEN 'running' ELSE 'stopped' END, "
            "last_activity_at=100.0, close_requested_at=NULL, close_requested_by=NULL"
        )
    with store.write("purge") as tx:
        for sid in ("ses_asker_closed", "ses_prog_closed"):
            tx.execute(
                "INSERT INTO purges(target, engine, state, plan_count, members_json) "
                "VALUES (?, 'opencode', 'purged', 0, '[]')", (sid,),
            )
    room = Room.over(store)
    desk = Desk(store, ensure_schema=False)
    desk.set_mode(
        "default",
        bar=[1, 2],
        grill_mode="auto",
        caller="ses_primary",
        env=_env("ses_primary"),
        now_ms=100_000,
    )
    cfg = _make_cfg(tmp_path, store_path)
    return store, room, desk, cfg


def _insert_passed_message(
    store: Store,
    *,
    key: str,
    kind: str,
    sender: str,
    to: str,
    passed_to: str,
    passed_seq: int,
    body: str = "Question body",
    created_at: float = 150.0,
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
                'now', 'steer', ?, 'passed',
                ?, 'nat-1', 1, NULL, NULL, NULL,
                1, NULL, ?, ?, ?,
                NULL, NULL, NULL, NULL, NULL, NULL
            )""",
            (key, kind, sender, to, body, created_at, passed_to, created_at, created_at, passed_seq),
        )
        return int(cur.lastrowid)


def _draft_payload(
    *,
    outcome: str = "decided",
    title: str = "Closed-sender ruling",
    question: str = "Should this proceed?",
    ruling: str = "Recorded without bouncing an answer.",
    program: str | None = "[ap:PRGOPN]",
    root_message_id: int | None = None,
) -> dict[str, Any]:
    doc: dict[str, Any] = {
        "item": f"M-{root_message_id}" if root_message_id is not None else "M-1",
        "outcome": outcome,
        "title": title,
        "question": question,
        "waiting": {"what": "worker decision", "critical": False},
        "gate1": {
            "hard_to_reverse": False,
            "surprising_without_context": False,
            "real_tradeoff": False,
            "why": "routine within standing rules",
        },
        "undoable": True,
        "ruling": ruling,
        "notes": [
            {
                "n": 1,
                "basis": "fact",
                "load_bearing": True,
                "q": "Was the sender checked in Room?",
                "a": "Verified via Room.session inside transaction.",
                "pointer": "room:session:ses_asker_closed",
            }
        ],
    }
    if program is not None:
        doc["program"] = program
    if root_message_id is not None:
        doc["root_message_id"] = root_message_id
    return doc


def _write_draft(tmp_path: Path, name: str, payload: dict[str, Any]) -> Path:
    path = tmp_path / name
    path.write_text(yaml.safe_dump(payload, sort_keys=False), encoding="utf-8")
    return path


def _count_rows(store: Store, table: str) -> int:
    return int(store.read(f"SELECT COUNT(*) FROM {table}")[0][0])


def _counter_value(store: Store, key: str) -> int | None:
    rows = store.read("SELECT value FROM desk_counters WHERE key = ?", (key,))
    return int(rows[0][0]) if rows else None


def _start_run(desk: Desk, run_id: str, mids: list[int], *, now: float = 300.0) -> str:
    res = desk.start_run(
        "ses_desk",
        mids,
        run_id=run_id,
        engine="opencode",
        requested_model="openai/gpt-6-sol",
        env=_env("ses_desk"),
        catalog=_CATALOG,
        now=now,
    )
    return str(res["desk_session"])


# =====================================================================
# R4.1 — Closed ask sender refuses deliver='answer' (initial + CQ-2)
# =====================================================================


def test_desk_commit_ruling_answer_refuses_closed_ask_sender_without_bouncing(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    # Verify tests import exact checkout-local worktree modules.
    assert Path(desk_store.__file__).resolve().is_relative_to(WORKTREE_ROOT)
    assert Path(oc_desk.__file__).resolve().is_relative_to(WORKTREE_ROOT)
    assert Path(Room.__module__ and __import__("engine.room", fromlist=["Room"]).__file__).resolve().is_relative_to(
        WORKTREE_ROOT
    )

    store, room, desk, cfg = _open_world(tmp_path)
    try:
        _patch_opencode_sessions(monkeypatch, "ses_r41_run")

        # (a) Closed ask sender (exact DR-20261218-081 / M-15279 shape): initial deliver='answer'.
        ask_closed = _insert_passed_message(
            store,
            key="ask:r41:closed",
            kind="ask",
            sender="ses_asker_closed",
            to="role:desk",
            passed_to="ses_desk",
            passed_seq=1,
        )
        ask_open = _insert_passed_message(
            store,
            key="ask:r41:open",
            kind="ask",
            sender="ses_asker_open",
            to="role:desk",
            passed_to="ses_desk",
            passed_seq=2,
        )
        w1 = _start_run(desk, "DK-20261218-004101", [ask_closed, ask_open], now=300.0)

        msg_count_before = _count_rows(store, "messages")
        ruling_count_before = _count_rows(store, "desk_rulings")
        counter_before = _counter_value(store, "DR-19700101")

        with pytest.raises(StateRefused) as exc_closed:
            desk.commit_ruling(
                "DK-20261218-004101",
                ask_closed,
                _draft_payload(outcome="decided", program="[ap:PRGCLS]", root_message_id=ask_closed),
                deliver="answer",
                caller=w1,
                env=_env(w1),
                now=310.0,
            )

        assert exc_closed.value.code == "ask_sender_deleted"
        assert "ses_asker_closed" in exc_closed.value.message
        assert "--deliver to-program" in exc_closed.value.message
        assert "--deliver to-manager" in exc_closed.value.message
        assert "--deliver recorded" in exc_closed.value.message
        assert exc_closed.value.details == {
            "root_message_id": ask_closed,
            "sender": "ses_asker_closed",
            "sender_purge_state": "purged",
            "sender_program": "[ap:PRGCLS]",
            "sender_seat": "program:[ap:PRGCLS]",
        }
        # Refused BEFORE allocating ruling_id or inserting any message; item stays open.
        assert _count_rows(store, "desk_rulings") == ruling_count_before
        assert _count_rows(store, "messages") == msg_count_before
        assert _counter_value(store, "DR-19700101") == counter_before
        item_row = room.desk_open_item_for_root(ask_closed)["data"]
        assert item_row is not None
        assert item_row["state"] == "open" and item_row["exit"] is None and item_row["ruling_id"] is None

        # CLI presentation: both plain stderr and --json surface ask_sender_closed details plainly.
        draft_closed = _write_draft(
            tmp_path,
            "r41_closed.yaml",
            _draft_payload(outcome="decided", program="[ap:PRGCLS]", root_message_id=ask_closed),
        )
        rc_plain = oc_desk.cmd_rule(
            argparse.Namespace(
                run="DK-20261218-004101",
                root=f"M-{ask_closed}",
                file=str(draft_closed),
                deliver="answer",
                answer_found=None,
                revises=None,
                dry_run=False,
                json=False,
            ),
            cfg,
            caller=w1,
            ingest=lambda _c: {"ok": True},
            env=_env(w1),
            now=311.0,
            desk=desk,
        )
        assert rc_plain == 1
        plain_cap = capsys.readouterr()
        assert "REFUSED: ask_sender_deleted:" in plain_cap.err
        assert "ses_asker_closed" in plain_cap.err
        assert "[ap:PRGCLS]" in plain_cap.err
        assert "--deliver to-program" in plain_cap.err
        assert "--deliver to-manager" in plain_cap.err
        assert "--deliver recorded" in plain_cap.err

        rc_json = oc_desk.cmd_rule(
            argparse.Namespace(
                run="DK-20261218-004101",
                root=f"M-{ask_closed}",
                file=str(draft_closed),
                deliver="answer",
                answer_found=None,
                revises=None,
                dry_run=False,
                json=True,
            ),
            cfg,
            caller=w1,
            ingest=lambda _c: {"ok": True},
            env=_env(w1),
            now=312.0,
            desk=desk,
        )
        assert rc_json == 1
        json_err = json.loads(capsys.readouterr().out)
        assert json_err["ok"] is False
        assert json_err["error"]["code"] == "ask_sender_deleted"
        assert json_err["error"]["details"]["sender"] == "ses_asker_closed"
        assert json_err["error"]["details"]["sender_program"] == "[ap:PRGCLS]"
        assert json_err["error"]["details"]["root_message_id"] == ask_closed

        # Verify parser --answer-found help distinguishes purge from a stopped sender.
        rule_help = oc_desk.build_parser()._subparsers._group_actions[0].choices["rule"].format_help()
        assert "deleted" in rule_help.lower() and "--answer-found" in rule_help
        normalized_help = " ".join(rule_help.split())
        assert "sender is purged or has no recorded session" in normalized_help

        # (b) Unchanged open-sender deliver='answer' still succeeds cleanly.
        dr_open, ans_open, created_open = desk.commit_ruling(
            "DK-20261218-004101",
            ask_open,
            _draft_payload(outcome="decided", ruling="Initial open ruling", root_message_id=ask_open),
            deliver="answer",
            caller=w1,
            env=_env(w1),
            now=315.0,
        )
        assert created_open is True
        assert ans_open is not None and ans_open["kind"] == "answer" and ans_open["to"] == "ses_asker_open"
        assert dr_open["answer_message_id"] == ans_open["id"]

        # Finish run 1 (escalating ask_closed so we can run a CQ-2 revision on ask_open).
        desk.finish_run(
            "DK-20261218-004101",
            escalate=[ask_closed],
            caller=w1,
            env=_env(w1),
            now=320.0,
        )

        # (c) Open-sender CQ-2 revision still succeeds while sender is open.
        rel_open = desk.relay_from_primary(
            [ask_open],
            key="r41-rev-open",
            revises=dr_open["id"],
            caller="ses_primary",
            env=_env("ses_primary"),
            now=325.0,
        )
        with store.write("state") as tx:
            tx.execute(
                "UPDATE messages SET state='passed', passed_to='ses_desk', passed_seq=3, passed_at=326.0 WHERE id=?",
                (rel_open["relay_message_id"],),
            )
        w2 = _start_run(desk, "DK-20261218-004102", [rel_open["relay_message_id"]], now=330.0)
        dr_rev_open, rev_msg, rev_created = desk.commit_ruling(
            "DK-20261218-004102",
            ask_open,
            _draft_payload(outcome="decided", ruling="Open CQ-2 revision", root_message_id=ask_open),
            deliver="answer",
            revises=dr_open["id"],
            caller=w2,
            env=_env(w2),
            now=335.0,
        )
        assert rev_created is True
        assert rev_msg is not None and rev_msg["kind"] == "steer" and rev_msg["supersedes"] == ans_open["id"]
        desk.finish_run("DK-20261218-004102", caller=w2, env=_env(w2), now=340.0)

        # (d) Now close ses_asker_open and attempt a CQ-2 revision -> refuses ask_sender_closed before allocating DR id!
        with store.write(("purge", "state")) as tx:
            tx.execute(
                "UPDATE sessions SET live_state='stopped' WHERE id = 'ses_asker_open'"
            )
            tx.execute(
                "INSERT INTO purges(target, engine, state, plan_count, members_json) "
                "VALUES ('ses_asker_open', 'opencode', 'purged', 0, '[]')"
            )
        rel_closed_rev = desk.relay_from_primary(
            [ask_open],
            key="r41-rev-closed",
            revises=dr_rev_open["id"],
            caller="ses_primary",
            env=_env("ses_primary"),
            now=350.0,
        )
        with store.write("state") as tx:
            tx.execute(
                "UPDATE messages SET state='passed', passed_to='ses_desk', passed_seq=4, passed_at=351.0 WHERE id=?",
                (rel_closed_rev["relay_message_id"],),
            )
        w3 = _start_run(desk, "DK-20261218-004103", [rel_closed_rev["relay_message_id"]], now=355.0)
        msgs_before_cq2 = _count_rows(store, "messages")
        rulings_before_cq2 = _count_rows(store, "desk_rulings")
        counter_before_cq2 = _counter_value(store, "DR-19700101")

        with pytest.raises(StateRefused) as exc_cq2_closed:
            desk.commit_ruling(
                "DK-20261218-004103",
                ask_open,
                _draft_payload(outcome="decided", ruling="Closed CQ-2 revision", root_message_id=ask_open),
                deliver="answer",
                revises=dr_rev_open["id"],
                caller=w3,
                env=_env(w3),
                now=360.0,
            )
        assert exc_cq2_closed.value.code == "ask_sender_deleted"
        assert exc_cq2_closed.value.details["sender"] == "ses_asker_open"
        assert exc_cq2_closed.value.details["sender_purge_state"] == "purged"
        assert _count_rows(store, "messages") == msgs_before_cq2
        assert _count_rows(store, "desk_rulings") == rulings_before_cq2
        assert _counter_value(store, "DR-19700101") == counter_before_cq2
        open_rev_item = room.desk_open_item_for_root(ask_open)["data"]
        assert open_rev_item is not None and open_rev_item["state"] == "open" and open_rev_item["exit"] is None
    finally:
        store.close()


# =====================================================================
# R4.2 — deliver='recorded' on closed sender + bounced recovery + B2
# =====================================================================


def test_desk_commit_ruling_recorded_admits_closed_sender_ask_without_fake_answer_and_satisfies_b2(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    store, room, desk, cfg = _open_world(tmp_path)
    try:
        _patch_opencode_sessions(monkeypatch, "ses_r42_run")

        # Seed 5 asks covering every closed/open/bounced/active/non-session combination.
        ask_closed_none = _insert_passed_message(
            store,
            key="ask:r42:closed-none",
            kind="ask",
            sender="ses_asker_closed",
            to="role:desk",
            passed_to="ses_desk",
            passed_seq=1,
        )
        ask_closed_bounced = _insert_passed_message(
            store,
            key="ask:r42:closed-bounced",
            kind="ask",
            sender="ses_asker_closed",
            to="role:desk",
            passed_to="ses_desk",
            passed_seq=2,
        )
        ask_closed_active = _insert_passed_message(
            store,
            key="ask:r42:closed-active",
            kind="ask",
            sender="ses_asker_closed",
            to="role:desk",
            passed_to="ses_desk",
            passed_seq=3,
        )
        ask_open_none = _insert_passed_message(
            store,
            key="ask:r42:open-none",
            kind="ask",
            sender="ses_asker_open",
            to="role:desk",
            passed_to="ses_desk",
            passed_seq=4,
        )
        ask_nonsession = _insert_passed_message(
            store,
            key="ask:r42:nonsession",
            kind="ask",
            sender="job:oc-tripwire",
            to="role:desk",
            passed_to="ses_desk",
            passed_seq=5,
        )

        # Seed returned (bounced) answer on ask_closed_bounced and active passed answer on ask_closed_active.
        with store.write("state") as tx:
            cur_bounced = tx.execute(
                """INSERT INTO messages (
                    key, kind, sender, "to", body, reply_to, wake, delivery, created_at,
                    state, claims, returned_why
                ) VALUES (
                    ?, 'answer', 'ses_primary', 'ses_asker_closed', 'Bounced answer', ?,
                    'now', 'steer', 255.0, 'returned', 0, 'session_closed'
                )""",
                (f"answer:{ask_closed_bounced}", ask_closed_bounced),
            )
            bounced_ans_id = int(cur_bounced.lastrowid)

            cur_active = tx.execute(
                """INSERT INTO messages (
                    key, kind, sender, "to", body, reply_to, wake, delivery, created_at,
                    state, passed_to, native_id, generation, claims, marked_at, passed_at, passed_seq
                ) VALUES (
                    ?, 'answer', 'ses_primary', 'ses_asker_closed', 'Delivered before close', ?,
                    'now', 'steer', 200.0, 'passed', 'ses_asker_closed', 'nat-a', 1, 1, 200.0, 201.0, 1
                )""",
                (f"answer:{ask_closed_active}", ask_closed_active),
            )
            active_ans_id = int(cur_active.lastrowid)

        w1 = _start_run(
            desk,
            "DK-20261218-004201",
            [ask_closed_none, ask_closed_bounced, ask_closed_active, ask_open_none, ask_nonsession],
            now=300.0,
        )

        # (a) Closed-sender ask with NO answer row: bogus --answer-found MUST still refuse answer_not_found.
        with pytest.raises(StateRefused) as exc_bogus:
            desk.commit_ruling(
                "DK-20261218-004201",
                ask_closed_none,
                _draft_payload(outcome="parked", program="[ap:PRGCLS]", root_message_id=ask_closed_none),
                deliver="recorded",
                answer_found=999999,
                caller=w1,
                env=_env(w1),
                now=305.0,
            )
        assert exc_bogus.value.code == "answer_not_found"
        assert room.desk_open_item_for_root(ask_closed_none)["data"]["exit"] is None

        # Valid closed-sender deliver='recorded' (answer_found=None) commits with NULL IDs & zero messages.
        msgs_before_a = _count_rows(store, "messages")
        payload_a = _draft_payload(outcome="parked", program="[ap:PRGCLS]", root_message_id=ask_closed_none)
        ruling_a, sent_a, created_a = desk.commit_ruling(
            "DK-20261218-004201",
            ask_closed_none,
            payload_a,
            deliver="recorded",
            answer_found=None,
            caller=w1,
            env=_env(w1),
            now=306.0,
        )
        assert created_a is True
        assert sent_a is None
        assert _count_rows(store, "messages") == msgs_before_a
        assert ruling_a["deliver"] == "recorded"
        assert ruling_a["answer_message_id"] is None
        assert ruling_a["found_answer_id"] is None
        assert ruling_a["ruling_message_id"] is None
        assert "sent" not in ruling_a
        assert ruling_a.get("sender_deleted") is True

        # Range 4A hydration parity & honest presentation preserved.
        stored_a = room.desk_ruling(ruling_a["id"])["data"]
        assert stored_a == desk.ruling_by_id(ruling_a["id"])
        assert "sent" not in stored_a and stored_a["deliver"] == "recorded" and stored_a["found_answer_id"] is None
        assert "Sent: recorded (no message sent)" in records.render_ruling_record(stored_a)

        # Idempotent retry parity on closed-sender deliver='recorded' (answer_found=None).
        retry_a, retry_sent_a, retry_created_a = desk.commit_ruling(
            "DK-20261218-004201",
            ask_closed_none,
            payload_a,
            deliver="recorded",
            answer_found=None,
            caller=w1,
            env=_env(w1),
            now=307.0,
        )
        assert retry_created_a is False
        assert retry_sent_a is None
        assert retry_a["id"] == ruling_a["id"]
        assert retry_a.get("sender_deleted") is True
        assert _count_rows(store, "messages") == msgs_before_a

        # Mismatched retry (passing bogus answer_found or changed ruling) refuses ruling_payload_mismatch.
        with pytest.raises(StateRefused) as exc_retry_mis:
            desk.commit_ruling(
                "DK-20261218-004201",
                ask_closed_none,
                payload_a,
                deliver="recorded",
                answer_found=999999,
                caller=w1,
                env=_env(w1),
                now=308.0,
            )
        assert exc_retry_mis.value.code == "ruling_payload_mismatch"

        obl_a = room.ask_obligation(ask_closed_none)["data"]
        assert obl_a["obligation_state"] == "recorded_sender_deleted"
        assert obl_a["answer_id"] is None
        assert obl_a["recorded_ruling_id"] == ruling_a["id"]

        # (b) Bounced-answer recovery (exact Tower B2 route): before vs after deliver='recorded' via oc_desk.cmd_rule.
        obl_b_before = room.ask_obligation(ask_closed_bounced)["data"]
        assert obl_b_before["obligation_state"] == "answer_returned"
        assert obl_b_before["answer_id"] == bounced_ans_id
        assert obl_b_before["answer_state"] == "returned"
        assert obl_b_before["answer_returned_why"] == "session_closed"
        assert obl_b_before["recorded_ruling_id"] is None

        unanswered_before = oc_room._mail_asks_unanswered(room, {"to": "role:desk"}, {"limit": 50, "cursor": None})
        assert unanswered_before["ok"] is True
        assert ask_closed_bounced in [it["id"] for it in unanswered_before["items"]]
        assert ask_closed_none not in [it["id"] for it in unanswered_before["items"]]

        msgs_before_b = _count_rows(store, "messages")
        draft_b = _write_draft(
            tmp_path,
            "r42_bounced.yaml",
            _draft_payload(outcome="parked", program="[ap:PRGCLS]", root_message_id=ask_closed_bounced),
        )
        rc_b = oc_desk.cmd_rule(
            argparse.Namespace(
                run="DK-20261218-004201",
                root=f"M-{ask_closed_bounced}",
                file=str(draft_b),
                deliver="recorded",
                answer_found=None,
                revises=None,
                dry_run=False,
                json=True,
            ),
            cfg,
            caller=w1,
            ingest=lambda _c: {"ok": True},
            env=_env(w1),
            now=310.0,
            desk=desk,
        )
        assert rc_b == 0
        out_b = json.loads(capsys.readouterr().out)
        assert out_b["deliver"] == "recorded"
        assert out_b["message_id"] is None
        assert out_b["created"] is True
        assert out_b["sender_deleted"] is True
        assert _count_rows(store, "messages") == msgs_before_b

        # Tower B2 precedence: Priority 5 recorded_sender_closed wins over Priority 6 answer_returned,
        # while returned-answer evidence remains separately visible and ask leaves asks --unanswered.
        obl_b_after = room.ask_obligation(ask_closed_bounced)["data"]
        assert obl_b_after["obligation_state"] == "recorded_sender_deleted"
        assert obl_b_after["answer_id"] == bounced_ans_id
        assert obl_b_after["answer_state"] == "returned"
        assert obl_b_after["answer_returned_why"] == "session_closed"
        assert obl_b_after["recorded_ruling_id"] == out_b["ruling"]

        unanswered_after = oc_room._mail_asks_unanswered(room, {"to": "role:desk"}, {"limit": 50, "cursor": None})
        assert unanswered_after["ok"] is True
        assert ask_closed_bounced not in [it["id"] for it in unanswered_after["items"]]

        # Overruling the recorded ruling cleanly restores Priority 6 answer_returned.
        desk.record_fate(
            out_b["ruling"],
            "overrule",
            note="reopening for explicit program follow-up",
            caller="ses_primary",
            env=_env("ses_primary"),
            now=312.0,
        )
        obl_b_reverted = room.ask_obligation(ask_closed_bounced)["data"]
        assert obl_b_reverted["obligation_state"] == "answer_returned"
        assert obl_b_reverted["answer_id"] == bounced_ans_id
        assert obl_b_reverted["recorded_ruling_id"] is None

        # (c) Closed-sender ask with an existing ACTIVE answer still enforces answer_found_required / answer_mismatch!
        with pytest.raises(StateRefused) as exc_req:
            desk.commit_ruling(
                "DK-20261218-004201",
                ask_closed_active,
                _draft_payload(outcome="parked", program="[ap:PRGCLS]", root_message_id=ask_closed_active),
                deliver="recorded",
                answer_found=None,
                caller=w1,
                env=_env(w1),
                now=315.0,
            )
        assert exc_req.value.code == "answer_found_required"
        assert exc_req.value.details["active_answer_id"] == active_ans_id

        with pytest.raises(StateRefused) as exc_mis:
            desk.commit_ruling(
                "DK-20261218-004201",
                ask_closed_active,
                _draft_payload(outcome="parked", program="[ap:PRGCLS]", root_message_id=ask_closed_active),
                deliver="recorded",
                answer_found=active_ans_id + 99,
                caller=w1,
                env=_env(w1),
                now=316.0,
            )
        assert exc_mis.value.code == "answer_mismatch"

        ruling_c, sent_c, created_c = desk.commit_ruling(
            "DK-20261218-004201",
            ask_closed_active,
            _draft_payload(outcome="parked", program="[ap:PRGCLS]", root_message_id=ask_closed_active),
            deliver="recorded",
            answer_found=active_ans_id,
            caller=w1,
            env=_env(w1),
            now=317.0,
        )
        assert created_c is True and sent_c is None
        assert ruling_c["found_answer_id"] == active_ans_id
        assert "sender_deleted" not in ruling_c
        assert (
            f"Sent: recorded (existing answer M-{active_ans_id}; no Desk message sent)"
            in records.render_ruling_record(room.desk_ruling(ruling_c["id"])["data"])
        )

        # (d) Open-sender ask with no active answer MUST STILL refuse answer_not_found.
        with pytest.raises(StateRefused) as exc_open:
            desk.commit_ruling(
                "DK-20261218-004201",
                ask_open_none,
                _draft_payload(outcome="parked", program="[ap:PRGOPN]", root_message_id=ask_open_none),
                deliver="recorded",
                answer_found=None,
                caller=w1,
                env=_env(w1),
                now=318.0,
            )
        assert exc_open.value.code == "answer_not_found"

        # Rev 6 §5.6: record a non-session ask without an answer or a fabricated deletion fact.
        ruling_n, sent_n, created_n = desk.commit_ruling(
            "DK-20261218-004201",
            ask_nonsession,
            _draft_payload(outcome="parked", program="[ap:PRGOPN]", root_message_id=ask_nonsession),
            deliver="recorded",
            answer_found=None,
            caller=w1,
            env=_env(w1),
            now=319.0,
        )
        assert created_n and sent_n is None
        assert ruling_n["answer_message_id"] is None and ruling_n["found_answer_id"] is None
        assert not ruling_n.get("sender_deleted")
    finally:
        store.close()


# =====================================================================
# R4.3 — Explicit deliver='to-program' reports delivery-aware disposition
# =====================================================================


def test_desk_commit_ruling_to_program_preserves_explicit_delivery_and_reports_disposition(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    boot_id = _setup_fake_proc(tmp_path, monkeypatch, alive_pids=((7701, 8801),))
    store, room, desk, cfg = _open_world(tmp_path)
    try:
        _patch_opencode_sessions(monkeypatch, "ses_r43_run")

        # Seed a live Antigravity/Neon Conductor holding program:[ap:PRGNEO] with passed seat_input.
        with store.write("state") as tx:
            tx.execute(
                """INSERT INTO sessions
                   (id, engine, role, program, program_kind, seat, holds_seat,
                     close_on_done, covered_seq, started_at, generation, pid, pid_start, boot_id, live_state)
                   VALUES (
                    'agy-prog-neon', 'antigravity', 'conductor', '[ap:PRGNEO]', 'program',
                    'program:[ap:PRGNEO]', 1, 0, 0, 100.0, 1, 7701, 8801, ?, 'running'
                   )""",
                (boot_id,),
            )
            cur_nm1 = tx.execute(
                """INSERT INTO messages (
                    key, kind, sender, "to", body, wake, delivery, created_at,
                    state, passed_to, native_id, generation, claims, marked_at, passed_at, passed_seq, replied_at
                ) VALUES (
                    'seat-m1:agy-prog-neon', 'steer', 'ses_primary', 'program:[ap:PRGNEO]',
                    'Neon startup M1', 'now', 'steer', 105.0, 'passed', 'agy-prog-neon', 'nat-n1', 1, 1, 105.0, 106.0, 1, 107.0
                )"""
            )
            tx.execute("UPDATE sessions SET seat_input = ? WHERE id = 'agy-prog-neon'", (int(cur_nm1.lastrowid),))
            # Add an active passed unreplied prompt on gen=1 (delivery='steer' passes through!).
            tx.execute(
                """INSERT INTO messages (
                    key, kind, sender, "to", body, wake, delivery, created_at,
                    state, passed_to, native_id, generation, claims, marked_at, passed_at, passed_seq, replied_at
                ) VALUES (
                    'steer:neon-busy:1', 'steer', 'ses_primary', 'program:[ap:PRGNEO]',
                    'Active turn', 'now', 'steer', 120.0, 'passed', 'agy-prog-neon', 'nat-n2', 1, 1, 120.0, 121.0, 2, NULL
                )"""
            )

        ask_to_open = _insert_passed_message(
            store,
            key="ask:r43:open-prog",
            kind="ask",
            sender="ses_asker_closed",
            to="role:desk",
            passed_to="ses_desk",
            passed_seq=1,
        )
        ask_to_closed = _insert_passed_message(
            store,
            key="ask:r43:closed-prog",
            kind="ask",
            sender="ses_asker_closed",
            to="role:desk",
            passed_to="ses_desk",
            passed_seq=2,
        )
        ask_to_neon_busy = _insert_passed_message(
            store,
            key="ask:r43:neon-busy",
            kind="ask",
            sender="ses_asker_closed",
            to="role:desk",
            passed_to="ses_desk",
            passed_seq=3,
        )
        ask_to_neon_unknown = _insert_passed_message(
            store,
            key="ask:r43:neon-unknown",
            kind="ask",
            sender="ses_asker_closed",
            to="role:desk",
            passed_to="ses_desk",
            passed_seq=4,
        )

        w1 = _start_run(
            desk,
            "DK-20261218-004301",
            [ask_to_open, ask_to_closed, ask_to_neon_busy, ask_to_neon_unknown],
            now=300.0,
        )

        # (a) Closed-sender ask delivered explicitly to open program:[ap:PRGOPN] -> deliverable.
        payload_open = _draft_payload(outcome="decided", program="[ap:PRGOPN]", root_message_id=ask_to_open)
        ruling_open, sent_open, created_open = desk.commit_ruling(
            "DK-20261218-004301",
            ask_to_open,
            payload_open,
            deliver="to-program",
            caller=w1,
            env=_env(w1),
            now=310.0,
        )
        assert created_open is True
        assert sent_open is not None
        assert sent_open["kind"] == "steer"
        assert sent_open["delivery"] == "steer"
        assert sent_open["to"] == "program:[ap:PRGOPN]"
        assert sent_open["key"] == f"desk:ruling:{ruling_open['id']}"
        # Zero silently redirected kind='answer' row.
        assert room.active_answer_for(ask_to_open)["code"] == "not_found"
        relay_open = room.desk_relay_for_root(ask_to_open)["data"]
        assert relay_open is not None
        assert relay_open["transfer_kind"] == "ruling_to_program"
        assert relay_open["to_seat"] == "program:[ap:PRGOPN]"

        expected_disp_open = room.recipient_disposition("program:[ap:PRGOPN]", delivery="steer", live=False)["data"]
        assert ruling_open["recipient_disposition"] == expected_disp_open
        assert ruling_open["recipient_disposition"]["disposition"] == "deliverable"
        assert ruling_open["recipient_disposition"]["delivery"] == "steer"
        assert ruling_open["recipient_disposition"]["deliverable_now"] is True
        assert ruling_open["recipient_disposition"]["holder"] == "ses_prog_open"

        # Idempotent retry preserves recipient_disposition without inserting a second message.
        retry_open, retry_sent_open, retry_created_open = desk.commit_ruling(
            "DK-20261218-004301",
            ask_to_open,
            payload_open,
            deliver="to-program",
            caller=w1,
            env=_env(w1),
            now=311.0,
        )
        assert retry_created_open is False
        assert retry_sent_open["id"] == sent_open["id"]
        assert retry_open["recipient_disposition"]["disposition"] == "deliverable"
        assert retry_open["recipient_disposition"]["delivery"] == "steer"

        # (b) Closed-sender ask delivered explicitly via oc_desk.cmd_rule to program:[ap:PRGCLS] (closed holder).
        draft_closed_prog = _write_draft(
            tmp_path,
            "r43_closed_prog.yaml",
            _draft_payload(outcome="decided", program="[ap:PRGCLS]", root_message_id=ask_to_closed),
        )
        rc_closed = oc_desk.cmd_rule(
            argparse.Namespace(
                run="DK-20261218-004301",
                root=f"M-{ask_to_closed}",
                file=str(draft_closed_prog),
                deliver="to-program",
                answer_found=None,
                revises=None,
                dry_run=False,
                json=True,
            ),
            cfg,
            caller=w1,
            ingest=lambda _c: {"ok": True},
            env=_env(w1),
            now=312.0,
            desk=desk,
        )
        assert rc_closed == 0
        out_closed = json.loads(capsys.readouterr().out)
        assert out_closed["deliver"] == "to-program"
        assert out_closed["recipient_disposition"]["target"] == "program:[ap:PRGCLS]"
        assert out_closed["recipient_disposition"]["delivery"] == "steer"
        assert out_closed["recipient_disposition"]["disposition"] == "target_deleted"
        assert out_closed["recipient_disposition"]["deliverable_now"] is False
        assert out_closed["recipient_disposition"]["action_needed"] == "none"
        assert out_closed["recipient_disposition"]["holder"] == "ses_prog_closed"
        assert room.active_answer_for(ask_to_closed)["code"] == "not_found"
        assert room.desk_relay_for_root(ask_to_closed)["data"]["transfer_kind"] == "ruling_to_program"

        # (c) Delivery-aware busy Neon program Conductor: steer passes through already-passed unreplied prompt!
        ruling_neon_busy, sent_neon_busy, _ = desk.commit_ruling(
            "DK-20261218-004301",
            ask_to_neon_busy,
            _draft_payload(outcome="decided", program="[ap:PRGNEO]", root_message_id=ask_to_neon_busy),
            deliver="to-program",
            caller=w1,
            env=_env(w1),
            now=313.0,
        )
        assert sent_neon_busy["delivery"] == "steer"
        assert ruling_neon_busy["recipient_disposition"]["delivery"] == "steer"
        assert ruling_neon_busy["recipient_disposition"]["disposition"] == "deliverable"
        assert ruling_neon_busy["recipient_disposition"]["deliverable_now"] is True
        assert ruling_neon_busy["recipient_disposition"]["blocking_state"] is None

        # Now add an uncertain state='not known' message on Neon gen=1 -> holds even delivery='steer'.
        with store.write("state") as tx:
            tx.execute(
                """INSERT INTO messages (
                    key, kind, sender, "to", body, wake, delivery, created_at,
                    state, passed_to, native_id, generation, claims, marked_at
                ) VALUES (
                    'steer:neon-unk:1', 'steer', 'ses_primary', 'program:[ap:PRGNEO]',
                    'Uncertain write', 'now', 'steer', 125.0, 'not known', 'agy-prog-neon', 'nat-n3', 1, 1, 125.0
                )"""
            )
        ruling_neon_unk, _, _ = desk.commit_ruling(
            "DK-20261218-004301",
            ask_to_neon_unknown,
            _draft_payload(outcome="decided", program="[ap:PRGNEO]", root_message_id=ask_to_neon_unknown),
            deliver="to-program",
            caller=w1,
            env=_env(w1),
            now=314.0,
        )
        assert ruling_neon_unk["recipient_disposition"]["delivery"] == "steer"
        assert ruling_neon_unk["recipient_disposition"]["disposition"] == "neon_prompt_open"
        assert ruling_neon_unk["recipient_disposition"]["deliverable_now"] is False
        assert ruling_neon_unk["recipient_disposition"]["blocking_state"] == "not known"
        assert ruling_neon_unk["recipient_disposition"]["action_needed"] == "inspect"
    finally:
        store.close()


# =====================================================================
# Single answer-chain owner — _active_answer_in_tx deleted
# =====================================================================


def test_desk_store_deletes_active_answer_in_tx_and_uses_room_active_answer_for(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    assert not hasattr(desk_store, "_active_answer_in_tx")

    store, room, desk, _cfg = _open_world(tmp_path)
    try:
        _patch_opencode_sessions(monkeypatch, "ses_r4x_run")
        ask_chain = _insert_passed_message(
            store,
            key="ask:r4x:chain",
            kind="ask",
            sender="ses_asker_open",
            to="role:inbox",
            passed_to="ses_inbox",
            passed_seq=1,
        )
        ask_chain_desk = _insert_passed_message(
            store,
            key="ask:r4x:chain-desk",
            kind="ask",
            sender="ses_asker_open",
            to="role:desk",
            passed_to="ses_desk",
            passed_seq=1,
        )
        # Seed a 2-hop CQ-2 supersedes chain on both asks.
        with store.write("state") as tx:
            a1 = int(
                tx.execute(
                    """INSERT INTO messages (
                        key, kind, sender, "to", body, reply_to, wake, delivery, created_at, state, claims
                    ) VALUES (?, 'answer', 'ses_primary', 'ses_asker_open', 'A1', ?, 'now', 'steer', 200.0, 'passed', 1)""",
                    (f"answer:{ask_chain}", ask_chain),
                ).lastrowid
            )
            a2 = int(
                tx.execute(
                    """INSERT INTO messages (
                        key, kind, sender, "to", body, reply_to, supersedes, wake, delivery, created_at, state, claims
                    ) VALUES ('rev:r4x:1', 'steer', 'ses_primary', 'ses_asker_open', 'A2', ?, ?, 'now', 'steer', 205.0, 'passed', 1)""",
                    (ask_chain, a1),
                ).lastrowid
            )
            b1 = int(
                tx.execute(
                    """INSERT INTO messages (
                        key, kind, sender, "to", body, reply_to, wake, delivery, created_at, state, claims
                    ) VALUES (?, 'answer', 'ses_primary', 'ses_asker_open', 'B1', ?, 'now', 'steer', 200.0, 'passed', 1)""",
                    (f"answer:{ask_chain_desk}", ask_chain_desk),
                ).lastrowid
            )
            b2 = int(
                tx.execute(
                    """INSERT INTO messages (
                        key, kind, sender, "to", body, reply_to, supersedes, wake, delivery, created_at, state, claims
                    ) VALUES ('rev:r4x:2', 'steer', 'ses_primary', 'ses_asker_open', 'B2', ?, ?, 'now', 'steer', 205.0, 'passed', 1)""",
                    (ask_chain_desk, b1),
                ).lastrowid
            )

        # record_inbox_relay delegates to Room.active_answer_for(tx=tx) and sees tip a2.
        with pytest.raises(StateRefused) as exc_rel:
            desk.record_inbox_relay(
                "role:desk",
                [ask_chain],
                key="r4x-rel",
                caller="ses_inbox",
                env=_env("ses_inbox"),
                now=250.0,
            )
        assert exc_rel.value.code == "already_answered"
        assert exc_rel.value.details["active_answer_id"] == a2

        # commit_ruling(deliver='recorded') delegates to Room.active_answer_for(tx=tx) and requires tip b2.
        w1 = _start_run(desk, "DK-20261218-004401", [ask_chain_desk], now=300.0)
        with pytest.raises(StateRefused) as exc_mis:
            desk.commit_ruling(
                "DK-20261218-004401",
                ask_chain_desk,
                _draft_payload(outcome="parked", root_message_id=ask_chain_desk),
                deliver="recorded",
                answer_found=b1,
                caller=w1,
                env=_env(w1),
                now=305.0,
            )
        assert exc_mis.value.code == "answer_mismatch"
        assert exc_mis.value.details["active_answer_id"] == b2

        ruling, sent_msg, created = desk.commit_ruling(
            "DK-20261218-004401",
            ask_chain_desk,
            _draft_payload(outcome="parked", root_message_id=ask_chain_desk),
            deliver="recorded",
            answer_found=b2,
            caller=w1,
            env=_env(w1),
            now=306.0,
        )
        assert created is True and sent_msg is None
        assert ruling["found_answer_id"] == b2
        assert room.active_answer_for(ask_chain_desk)["data"]["id"] == b2
    finally:
        store.close()


def test_p23_desk_answer_and_cq2_revision_route_to_seated_asker_seat(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """P23 ([ap:40QKKD] rev 8 §11): Desk initial answer and CQ-2 revision route via resolve_answer_target while keeping ask_sender_deleted."""
    store, room, desk, _cfg = _open_world(tmp_path)
    try:
        _patch_opencode_sessions(monkeypatch, "ses_p23_desk_run")
        with store.write("state") as tx:
            tx.execute(
                """INSERT INTO sessions
                   (id, engine, role, program, program_kind, seat, seat_number, holds_seat,
                    close_on_done, covered_seq, started_at, live_state, last_activity_at)
                   VALUES ('ses_c1_displaced', 'opencode', 'conductor', '[ap:PRGOPN]', 'program',
                           'program:[ap:PRGOPN]', 1, 0, 0, 0, 100.0, 'stopped', 100.0)"""
            )
            tx.execute("UPDATE sessions SET seat_number = 2 WHERE id = 'ses_prog_open'")

        ask_displaced = _insert_passed_message(
            store,
            key="ask:p23:displaced",
            kind="ask",
            sender="ses_c1_displaced",
            to="role:desk",
            passed_to="ses_desk",
            passed_seq=10,
        )
        ask_purged = _insert_passed_message(
            store,
            key="ask:p23:purged",
            kind="ask",
            sender="ses_asker_closed",
            to="role:desk",
            passed_to="ses_desk",
            passed_seq=11,
        )
        w_sid = _start_run(desk, "DK-20261221-002302", [ask_displaced, ask_purged], now=310.0)

        # 1. Initial Desk answer routes to recorded seat 'program:[ap:PRGOPN]', never 'ses_c1_displaced'.
        r1, m1, c1 = desk.commit_ruling(
            "DK-20261221-002302",
            ask_displaced,
            _draft_payload(ruling="Initial seat-routed ruling", root_message_id=ask_displaced),
            deliver="answer",
            caller=w_sid,
            env=_env(w_sid),
            now=315.0,
        )
        assert c1 is True and m1 is not None
        assert m1["kind"] == "answer"
        assert m1["to"] == "program:[ap:PRGOPN]"
        assert room.active_answer_for(ask_displaced)["data"]["id"] == m1["id"]

        # 2. Purged seated asker still refuses ask_sender_deleted upfront (before finishing run 1).
        with pytest.raises(StateRefused) as exc_purged:
            desk.commit_ruling(
                "DK-20261221-002302",
                ask_purged,
                _draft_payload(ruling="Should refuse", program="[ap:PRGCLS]", root_message_id=ask_purged),
                deliver="answer",
                caller=w_sid,
                env=_env(w_sid),
                now=316.0,
            )
        assert exc_purged.value.code == "ask_sender_deleted"

        # 3. CQ-2 answer revision (via finish_run -> relay_from_primary -> run 2) also routes to recorded seat 'program:[ap:PRGOPN]', superseding m1.
        desk.finish_run("DK-20261221-002302", escalate=[ask_purged], caller=w_sid, env=_env(w_sid), now=317.0)
        rel_rev = desk.relay_from_primary(
            [ask_displaced],
            key="p23-desk-rev-relay",
            revises=r1["id"],
            caller="ses_primary",
            env=_env("ses_primary"),
            now=317.5,
        )
        with store.write("state") as tx:
            tx.execute(
                "UPDATE messages SET state='passed', passed_to='ses_desk', passed_seq=12, passed_at=317.8 WHERE id=?",
                (rel_rev["relay_message_id"],),
            )
        w_sid2 = _start_run(desk, "DK-20261221-002302B", [rel_rev["relay_message_id"]], now=318.0)
        r2, m2, c2 = desk.commit_ruling(
            "DK-20261221-002302B",
            ask_displaced,
            _draft_payload(ruling="Revised seat-routed ruling", root_message_id=ask_displaced),
            deliver="answer",
            revises=r1["id"],
            caller=w_sid2,
            env=_env(w_sid2),
            now=320.0,
        )
        assert c2 is True and m2 is not None
        assert m2["kind"] == "steer"
        assert m2["to"] == "program:[ap:PRGOPN]"
        assert m2["supersedes"] == m1["id"]
        assert room.active_answer_for(ask_displaced)["data"]["id"] == m2["id"]
    finally:
        store.close()
