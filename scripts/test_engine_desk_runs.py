"""Unit 8 8a tests: Desk v4 schema, F6 fillers (X8/X14/X18), Room Desk readers, Desk store, and oc_desk CLI.

Covers all 27 locked post-r18 test IDs (common-base-r18/15-s15-FFE6L8.md:323, 328-329, 333) plus
v3->v4 migration, X14/X18/ring-root contracts, all 14 Room Desk readers, close_run notices,
commit_ruling custody transfers, primary relay CLI, U8-P11 wake, and [ap:CRWY2E] card-close
independence. Every test uses an isolated tmp_path store (zero live DB, send, spawn, or Workflowy I/O).
"""
from __future__ import annotations

import argparse
import importlib
import json
from pathlib import Path
from typing import Any

import pytest
import yaml

import oc_backend
import oc_client
import oc_desk
import oc_seat
import seat_roles
from engine import identity, state
from engine.desk import (
    CARDS_OR_SHOWN_SQL,
    DESK_SCHEMA,
    Desk,
    DeskMigrationBlocked,
    build_f6_fillers,
    schema as desk_schema,
    x8_start_run,
    x14_scheduled_wake,
    x18_answer_custodian,
)
from engine.desk.fillers import _is_ring_root, _load_scheduled_seats
from engine.desk.store import desk_close_write_modules
from engine.msg.store import Mail
from engine.room import Room
from engine.state import (
    BoundFillerContext,
    FillerLoadError,
    StateRefused,
    VALID_EXTENSION_INTERFACES,
    cutover,
    messages as state_messages,
    programs as state_programs,
    schema as state_schema,
    sessions as state_sessions,
)
from engine.store import Store

REPO = Path(__file__).resolve().parent.parent


@pytest.fixture(autouse=True)
def _offline_instruction_entries(monkeypatch):
    """Keep explicit instruction transport in the same private Desk world."""
    monkeypatch.setattr(oc_client, "oc_put_instruction_entry", lambda *a, **kw: (204, None))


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


def _make_cfg(tmp_path: Path, store_path: Path, *, desk_page: str | None = "[ap:DGIFE2]") -> dict[str, Any]:
    return {
        "engine_store_path": str(store_path),
        "state_dir": str(tmp_path / "mem-state"),
        "cache_dir": str(tmp_path / "mem-cache"),
        "index_path": str(tmp_path / "mem-cache" / "index.sqlite3"),
        "nexus_data": str(tmp_path / "nexus-data"),
        "fresh_days": 30,
        "workflowy": {
            "permission_page": "[ap:9CZAZP]",
            "desk_page": desk_page,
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
        for sid, role, seat, holds, prog in (
            ("ses_primary", "manager", "role:primary", 1, None),
            ("ses_inbox", "inbox", "role:inbox", 1, None),
            ("ses_desk", "desk", "role:desk", 1, None),
            ("ses_asker", "conductor", None, 0, None),
            ("ses_prog_open", "conductor", "program:[ap:PRGOPN]", 1, "[ap:PRGOPN]"),
            ("ses_outsider", "worker", None, 0, None),
        ):
            tx.execute(
                """INSERT INTO sessions
                   (id, engine, role, program, program_kind, seat, holds_seat, close_on_done, covered_seq, started_at)
                   VALUES (?, 'opencode', ?, ?, ?, ?, ?, 0, 0, 100.0)""",
                (sid, role, prog, "program" if prog else "freestanding", seat, holds),
            )
        state_programs.birth(
            tx,
            id="[ap:PRGOPN]",
            kind="full",
            title="Open target program",
            started_by="ses_primary",
            excluded_families=[],
            env=_env("ses_primary"),
            now=100.0,
        )
        state_programs.birth(
            tx,
            id="[ap:PRGSLD]",
            kind="full",
            title="Sealed target program",
            started_by="ses_primary",
            excluded_families=[],
            env=_env("ses_primary"),
            now=100.0,
        )
        tx.execute("UPDATE programs SET lifecycle = 'sealed' WHERE id = '[ap:PRGSLD]'")
    room = Room.over(store)
    desk = Desk(store, ensure_schema=False)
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
    carry_of: int | None = None,
    wake: str = "now",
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
                ?, ?, ?, ?, ?, NULL, NULL, NULL, ?,
                ?, 'queue', ?, 'passed',
                ?, 'nat-1', 1, NULL, NULL, NULL,
                1, NULL, ?, ?, ?,
                NULL, NULL, NULL, NULL, NULL, NULL
            )""",
            (key, kind, sender, to, body, carry_of, wake, created_at, passed_to, created_at, created_at, passed_seq),
        )
        return int(cur.lastrowid)


def _draft_payload(
    *,
    outcome: str = "decided",
    title: str = "Sample ruling",
    question: str = "Should we proceed?",
    ruling: str = "Proceed on the documented path.",
    recommend: str | None = "Approve proceeding.",
    program: str | None = "[ap:PRGOPN]",
    show_dan: bool | None = None,
    undoable: bool = True,
    root_message_id: int | None = None,
    grill: dict[str, Any] | None = None,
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
        "undoable": undoable,
        "ruling": ruling,
        "notes": [
            {
                "n": 1,
                "basis": "fact",
                "load_bearing": True,
                "q": "Is the target open?",
                "a": "Verified open in Room.",
                "pointer": "room:program:[ap:PRGOPN]",
            }
        ],
    }
    if outcome in ("to-dan", "to-manager") and recommend is not None:
        doc["recommend"] = recommend
    if outcome == "to-dan":
        doc["gate1"]["hard_to_reverse"] = True
        doc["gate1"]["surprising_without_context"] = True
        doc["gate1"]["real_tradeoff"] = True
    if program is not None:
        doc["program"] = program
    if show_dan is not None:
        doc["show_dan"] = show_dan
    if root_message_id is not None:
        doc["root_message_id"] = root_message_id
    if grill is not None:
        doc["grill"] = grill
    return doc


def _write_draft(tmp_path: Path, name: str, payload: dict[str, Any]) -> Path:
    path = tmp_path / name
    path.write_text(yaml.safe_dump(payload, sort_keys=False), encoding="utf-8")
    return path


def _patch_opencode_sessions(monkeypatch, prefix: str = "ses_run"):
    counter = {"n": 0}

    def _fake_create(**_kw):
        counter["n"] += 1
        return {"id": f"{prefix}_{counter['n']}"}

    monkeypatch.setattr(oc_client, "oc_create_session", _fake_create)
    monkeypatch.setattr(oc_client, "oc_put_instruction_entry", lambda *a, **kw: (204, None))
    return counter


# =====================================================================
# Locked FFE6L8:323 tests (13)
# =====================================================================


def test_start_run_claims_items_and_writes_m1_ring_in_one_tx(tmp_path, monkeypatch):
    store, room, desk, _cfg = _open_world(tmp_path)
    try:
        _patch_opencode_sessions(monkeypatch, "ses_desk_run")
        mid1 = _insert_passed_message(
            store, key="ask:batch:1", kind="ask", sender="ses_asker", to="role:desk", passed_to="ses_desk", passed_seq=1
        )
        mid2 = _insert_passed_message(
            store, key="notice:batch:2", kind="notice", sender="ses_asker", to="role:desk", passed_to="ses_desk", passed_seq=2
        )

        res = desk.start_run(
            "ses_desk",
            [mid1, mid2],
            run_id="DK-20261215-000001",
            engine="opencode",
            socket="[ap:DGIFE2]",
            requested_model="openai/gpt-6-sol",
            env=_env("ses_desk"),
            catalog=_CATALOG,
            now=300.0,
        )
        assert res["status"] == "started"
        assert res["run_id"] == "DK-20261215-000001"
        assert res["desk_session"] == "ses_desk_run_1"
        assert res["m1_message_id"] is not None
        assert res["ring_message_id"] is not None

        run_row = room.desk_run("DK-20261215-000001")["data"]
        assert run_row["state"] == "open"
        assert run_row["desk_session"] == "ses_desk_run_1"
        assert run_row["dispatcher"] == "ses_desk"
        assert run_row["m1_message_id"] == res["m1_message_id"]

        items = room.desk_run_items("DK-20261215-000001")["items"]
        assert [(it["root_message_id"], it["source_message_id"], it["state"], it["exit"]) for it in items] == [
            (mid1, mid1, "open", None),
            (mid2, mid2, "open", None),
        ]

        m1 = room.message(res["m1_message_id"])["data"]
        assert m1["key"] == "desk-run:DK-20261215-000001"
        assert m1["to"] == "ses_desk_run_1"
        assert m1["delivery"] == "steer"

        ring = room.message(res["ring_message_id"])["data"]
        assert ring["kind"] == "ring"
        assert ring["to"] == "role:desk"
        assert ring["key"] == "desk-run-ring:DK-20261215-000001"
        assert ring["wake"] == f"covered:{res['m1_message_id']}"
    finally:
        store.close()


def test_second_run_refuses_claimed_item(tmp_path, monkeypatch):
    store, _room, desk, _cfg = _open_world(tmp_path)
    try:
        counter = _patch_opencode_sessions(monkeypatch, "ses_desk_run")
        mid = _insert_passed_message(
            store, key="ask:claim:1", kind="ask", sender="ses_asker", to="role:desk", passed_to="ses_desk", passed_seq=1
        )
        desk.start_run(
            "ses_desk",
            [mid],
            run_id="DK-20261215-000010",
            engine="opencode",
            requested_model="openai/gpt-6-sol",
            env=_env("ses_desk"),
            catalog=_CATALOG,
            now=300.0,
        )
        assert counter["n"] == 1

        with pytest.raises(StateRefused) as exc:
            desk.start_run(
                "ses_desk",
                [mid],
                run_id="DK-20261215-000011",
                engine="opencode",
                requested_model="openai/gpt-6-sol",
                env=_env("ses_desk"),
                catalog=_CATALOG,
                now=305.0,
            )
        assert exc.value.code == "item_claimed"
        assert "DK-20261215-000010" in str(exc.value)
        assert counter["n"] == 1
    finally:
        store.close()


def test_crash_before_start_tx_leaves_items_unclaimed(tmp_path, monkeypatch):
    store, room, desk, _cfg = _open_world(tmp_path)
    try:
        _patch_opencode_sessions(monkeypatch, "ses_desk_crash")
        mid = _insert_passed_message(
            store, key="ask:crash:1", kind="ask", sender="ses_asker", to="role:desk", passed_to="ses_desk", passed_seq=1
        )
        # Simulate Tx2 crash via stale expected_items directly into U2-P5 dispatch_two_tx (Tx1 succeeded, Tx2 rolled back).
        with pytest.raises(oc_backend.SeatError) as exc:
            oc_seat.dispatch_two_tx(
                store=store,
                room=room,
                engine="opencode",
                role="desk-run",
                program=None,
                socket="[ap:DGIFE2]",
                body="M1 body",
                m1_key="desk-run:DK-20261215-000020",
                ring_to="role:desk",
                ring_key="desk-run-ring:DK-20261215-000020",
                dispatch_args={
                    "run_id": "DK-20261215-000020",
                    "from_messages": [mid],
                    "expected_items": [(99999, 99999, None)],
                    "desk_label": "Desk-001",
                },
                requested_model="openai/gpt-6-sol",
                no_wait=True,
                env=_env("ses_desk"),
                catalog=_CATALOG,
                now=310.0,
            )
        assert exc.value.code == "batch_changed_before_dispatch"
        assert room.desk_run("DK-20261215-000020")["data"] is None
        assert room.desk_open_item_for_root(mid)["data"] is None
        assert room.message_by_key("desk-run:DK-20261215-000020")["code"] == "not_found"
        # W closed via I-8, and a subsequent real start_run claims the item cleanly.
        w = room.session("ses_desk_crash_1", live=False)["data"]
        assert w["live_state"] == "stopped"
        res = desk.start_run(
            "ses_desk",
            [mid],
            run_id="DK-20261215-000021",
            engine="opencode",
            requested_model="openai/gpt-6-sol",
            env=_env("ses_desk"),
            catalog=_CATALOG,
            now=320.0,
        )
        assert res["status"] == "started"
        assert room.desk_open_item_for_root(mid)["data"]["run_id"] == "DK-20261215-000021"
    finally:
        store.close()


def test_commit_ruling_admits_only_run_session(tmp_path, monkeypatch):
    store, _room, desk, _cfg = _open_world(tmp_path)
    try:
        _patch_opencode_sessions(monkeypatch, "ses_desk_run")
        mid = _insert_passed_message(
            store, key="ask:admit:1", kind="ask", sender="ses_asker", to="role:desk", passed_to="ses_desk", passed_seq=1
        )
        res = desk.start_run(
            "ses_desk",
            [mid],
            run_id="DK-20261215-000030",
            engine="opencode",
            requested_model="openai/gpt-6-sol",
            env=_env("ses_desk"),
            catalog=_CATALOG,
            now=300.0,
        )
        w_sid = res["desk_session"]

        for wrong_caller in ("ses_desk", "ses_primary", "ses_outsider"):
            with pytest.raises(StateRefused) as exc:
                desk.commit_ruling(
                    "DK-20261215-000030",
                    mid,
                    _draft_payload(outcome="decided", root_message_id=mid),
                    deliver="answer",
                    caller=wrong_caller,
                    env=_env(wrong_caller),
                    now=310.0,
                )
            assert exc.value.code == "not_run_session"

        ruling, msg, created = desk.commit_ruling(
            "DK-20261215-000030",
            mid,
            _draft_payload(outcome="decided", root_message_id=mid),
            deliver="answer",
            caller=w_sid,
            env=_env(w_sid),
            now=315.0,
        )
        assert created is True
        assert msg is not None and msg["kind"] == "answer"
        assert ruling["written"]["by"] == w_sid
    finally:
        store.close()


def test_ask_item_answers_root_once_collides_with_room_answer(tmp_path, monkeypatch):
    store, room, desk, _cfg = _open_world(tmp_path)
    try:
        _patch_opencode_sessions(monkeypatch, "ses_desk_run")
        mid = _insert_passed_message(
            store, key="ask:once:1", kind="ask", sender="ses_asker", to="role:desk", passed_to="ses_desk", passed_seq=1
        )
        res = desk.start_run(
            "ses_desk",
            [mid],
            run_id="DK-20261215-000040",
            engine="opencode",
            requested_model="openai/gpt-6-sol",
            env=_env("ses_desk"),
            catalog=_CATALOG,
            now=300.0,
        )
        w_sid = res["desk_session"]

        ruling, ans_msg, created = desk.commit_ruling(
            "DK-20261215-000040",
            mid,
            _draft_payload(outcome="decided", root_message_id=mid),
            deliver="answer",
            caller=w_sid,
            env=_env(w_sid),
            now=310.0,
        )
        assert created is True
        assert ans_msg["key"] == f"answer:{mid}"
        assert ans_msg["to"] == "ses_asker"
        assert room.active_answer_for(mid)["data"]["id"] == ans_msg["id"]

        # Direct Mail.send(kind='answer') collides via X18 (item exited -> not_answer_holder) or unique key.
        with pytest.raises(StateRefused) as exc_x18:
            Mail(store).send(
                kind="answer",
                reply_to=mid,
                body="Duplicate answer attempt",
                env=_env(w_sid),
                now=312.0,
            )
        assert exc_x18.value.code == "not_answer_holder"

        # Even before exit, if an answer already existed on an ask, Desk.commit_ruling refuses already_answered.
        mid2 = _insert_passed_message(
            store, key="ask:once:2", kind="ask", sender="ses_asker", to="role:desk", passed_to="ses_desk", passed_seq=2
        )
        res2 = desk.start_run(
            "ses_desk",
            [mid2],
            run_id="DK-20261215-000041",
            engine="opencode",
            requested_model="openai/gpt-6-sol",
            env=_env("ses_desk"),
            catalog=_CATALOG,
            now=320.0,
        )
        w2 = res2["desk_session"]
        pre_ans, pre_created = Mail(store).send(
            kind="answer",
            reply_to=mid2,
            body="Direct room answer from owning desk-run",
            env=_env(w2),
            now=321.0,
        )
        assert pre_created is True
        with pytest.raises(StateRefused) as exc_dup:
            desk.commit_ruling(
                "DK-20261215-000041",
                mid2,
                _draft_payload(outcome="decided", root_message_id=mid2),
                deliver="answer",
                caller=w2,
                env=_env(w2),
                now=322.0,
            )
        assert exc_dup.value.code == "already_answered"
        assert str(pre_ans["id"]) in str(exc_dup.value)
        assert ruling["answer_message_id"] == ans_msg["id"]
    finally:
        store.close()


def test_non_ask_item_ruling_by_outcome_no_answer_kind(tmp_path, monkeypatch):
    store, _room, desk, _cfg = _open_world(tmp_path)
    try:
        _patch_opencode_sessions(monkeypatch, "ses_desk_run")
        mid = _insert_passed_message(
            store, key="notice:nonask:1", kind="notice", sender="ses_asker", to="role:desk", passed_to="ses_desk", passed_seq=1
        )
        res = desk.start_run(
            "ses_desk",
            [mid],
            run_id="DK-20261215-000050",
            engine="opencode",
            requested_model="openai/gpt-6-sol",
            env=_env("ses_desk"),
            catalog=_CATALOG,
            now=300.0,
        )
        w_sid = res["desk_session"]

        with pytest.raises(StateRefused) as exc:
            desk.commit_ruling(
                "DK-20261215-000050",
                mid,
                _draft_payload(outcome="decided", root_message_id=mid),
                deliver="answer",
                caller=w_sid,
                env=_env(w_sid),
                now=310.0,
            )
        assert exc.value.code == "not_an_ask"

        ruling, sent, created = desk.commit_ruling(
            "DK-20261215-000050",
            mid,
            _draft_payload(outcome="decided", program="[ap:PRGOPN]", root_message_id=mid),
            deliver="to-program",
            caller=w_sid,
            env=_env(w_sid),
            now=312.0,
        )
        assert created is True
        assert sent["kind"] == "steer"
        assert sent["to"] == "program:[ap:PRGOPN]"
        assert ruling["answer_message_id"] is None
        assert ruling["ruling_message_id"] == sent["id"]
    finally:
        store.close()


def test_finish_run_cards_notice_and_escalation_in_one_tx(tmp_path, monkeypatch):
    store, room, desk, _cfg = _open_world(tmp_path)
    try:
        _patch_opencode_sessions(monkeypatch, "ses_desk_run")
        m_card = _insert_passed_message(
            store, key="notice:fin:1", kind="notice", sender="ses_asker", to="role:desk", passed_to="ses_desk", passed_seq=1
        )
        m_esc = _insert_passed_message(
            store, key="ask:fin:2", kind="ask", sender="ses_asker", to="role:desk", passed_to="ses_desk", passed_seq=2
        )
        res = desk.start_run(
            "ses_desk",
            [m_card, m_esc],
            run_id="DK-20261215-000060",
            engine="opencode",
            requested_model="openai/gpt-6-sol",
            env=_env("ses_desk"),
            catalog=_CATALOG,
            now=300.0,
        )
        w_sid = res["desk_session"]

        card_ruling, _, _ = desk.commit_ruling(
            "DK-20261215-000060",
            m_card,
            _draft_payload(outcome="to-dan", root_message_id=m_card),
            deliver="recorded",
            caller=w_sid,
            env=_env(w_sid),
            now=310.0,
        )
        fin_run, esc_msg, card_msg, created = desk.finish_run(
            "DK-20261215-000060",
            escalate=[m_esc],
            for_dan=[card_ruling["id"]],
            caller=w_sid,
            env=_env(w_sid),
            now=320.0,
        )
        assert created is True
        assert fin_run["state"] == "finished"
        assert esc_msg is not None and esc_msg["key"] == "desk-escalate:DK-20261215-000060"
        assert esc_msg["to"] == "role:primary" and esc_msg["wake"] == "now"
        assert card_msg is not None and card_msg["key"] == "desk-cards:DK-20261215-000060"
        assert card_msg["to"] == "role:primary" and card_msg["wake"] == "now"
        assert fin_run["escalate_message_id"] == esc_msg["id"]
        assert fin_run["card_notice_message_id"] == card_msg["id"]
        assert json.loads(fin_run["for_dan_json"]) == [card_ruling["id"]]

        # Escalated ask transferred custody atomically to role:primary so primary can answer it via X18.
        rel = room.desk_relay_for_root(m_esc)["data"]
        assert rel["transfer_kind"] == "escalate"
        assert rel["to_seat"] == "role:primary"
        ans, ok_ans = Mail(store).send(kind="answer", reply_to=m_esc, body="Primary answers escalation", env=_env("ses_primary"), now=325.0)
        assert ok_ans is True and ans["to"] == "ses_asker"
    finally:
        store.close()


def test_run_close_superseded_frees_accepted_items(tmp_path, monkeypatch):
    store, room, desk, _cfg = _open_world(tmp_path)
    try:
        _patch_opencode_sessions(monkeypatch, "ses_desk_run")
        mid = _insert_passed_message(
            store, key="ask:sup:1", kind="ask", sender="ses_asker", to="role:desk", passed_to="ses_desk", passed_seq=1
        )
        desk.start_run(
            "ses_desk",
            [mid],
            run_id="DK-20261215-000070",
            engine="opencode",
            requested_model="openai/gpt-6-sol",
            env=_env("ses_desk"),
            catalog=_CATALOG,
            now=300.0,
        )
        closed = desk.close_run("DK-20261215-000070", reason="superseded", caller="ses_desk", env=_env("ses_desk"), now=310.0)
        assert closed["run"]["state"] == "superseded"
        assert closed["released_roots"] == [mid]
        assert room.desk_open_item_for_root(mid)["data"] is None

        # Freed item can be claimed by a fresh run carrying prior_released_run_id.
        res2 = desk.start_run(
            "ses_desk",
            [mid],
            run_id="DK-20261215-000071",
            engine="opencode",
            requested_model="openai/gpt-6-sol",
            env=_env("ses_desk"),
            catalog=_CATALOG,
            now=320.0,
        )
        assert res2["items"][0]["prior_released_run_id"] == "DK-20261215-000070"
        m1 = room.message(res2["m1_message_id"])["data"]
        assert "DK-20261215-000070" in m1["body"]
    finally:
        store.close()


def test_desk_close_write_modules_uses_core_selector_at_each_call(monkeypatch):
    monkeypatch.setattr(state, "park_write_modules", lambda: "state")
    assert desk_close_write_modules() == ("desk", "state")
    monkeypatch.setattr(state, "park_write_modules", lambda: ("state", "supervision"))
    assert desk_close_write_modules() == ("desk", "state", "supervision")


@pytest.mark.parametrize("refuse_after_close", [False, True], ids=["commits", "rolls_back"])
def test_close_run_with_bound_x22_filler_is_one_transaction(tmp_path, monkeypatch, refuse_after_close):
    store, room, desk, _cfg = _open_world(tmp_path)
    try:
        exts = identity.load_extension_fillers()
        assert exts.get_hook("F2", "X6") is None
        assert exts.get_hook("F5", "X22") is not None
        assert desk_close_write_modules() == ("desk", "state", "supervision")
        _patch_opencode_sessions(monkeypatch, "ses_close_fillers")
        m_card = _insert_passed_message(
            store, key="notice:close-fillers:card", kind="notice", sender="ses_asker",
            to="role:desk", passed_to="ses_desk", passed_seq=1,
        )
        m_open = _insert_passed_message(
            store, key="ask:close-fillers:open", kind="ask", sender="ses_asker",
            to="role:desk", passed_to="ses_desk", passed_seq=2,
        )
        run_id = "DK-20261215-000072"
        run = desk.start_run(
            "ses_desk", [m_card, m_open], run_id=run_id, engine="opencode",
            requested_model="openai/gpt-6-sol", env=_env("ses_desk"), catalog=_CATALOG, now=300.0,
        )
        sid = run["desk_session"]
        desk.commit_ruling(
            run_id, m_card, _draft_payload(outcome="to-dan", root_message_id=m_card),
            deliver="recorded", caller=sid, env=_env(sid), now=305.0,
        )
        deadline_id = store.read("SELECT deadline_id FROM session_supervision WHERE session = ?", (sid,))[0][0]
        assert room.message(deadline_id)["data"]["state"] == "waiting"
        tables = ("desk_runs", "desk_run_items", "messages", "sessions", "purges", "session_supervision")
        before = {table: [tuple(row) for row in store.read(f"SELECT * FROM {table} ORDER BY 1")] for table in tables}
        send_message = state_messages.send_message

        def refuse_timeout_notice(tx, **kwargs):
            if kwargs.get("key") == f"desk-run-timeout:{run_id}":
                # The real X22 act and surviving card notice share this transaction.
                assert tx.modules == frozenset({"desk", "state", "supervision"})
                assert tx.execute("SELECT live_state FROM sessions WHERE id = ?", (sid,)).fetchone()[0] == "stopped"
                assert tx.execute("SELECT state FROM purges WHERE target = ?", (sid,)).fetchone() is None
                # Lifecycle [ap:40QKKD] rev 5 §5.5: a closed desk run owes no work, so the same X22 act
                # retires its waiting deadline ring (returned_why='retired') inside this one transaction.
                deadline_row = tx.execute(
                    "SELECT state, returned_why FROM messages WHERE id = ?", (deadline_id,)
                ).fetchone()
                assert (deadline_row[0], deadline_row[1]) == ("returned", "retired")
                assert tx.execute("SELECT 1 FROM messages WHERE key = ?", (f"desk-cards:{run_id}",)).fetchone()
                raise StateRefused("test_close_refused", "Refuse after the bound X22 act.")
            return send_message(tx, **kwargs)

        if refuse_after_close:
            monkeypatch.setattr(state_messages, "send_message", refuse_timeout_notice)
        statements = []
        store.db.set_trace_callback(statements.append)
        try:
            if refuse_after_close:
                with pytest.raises(StateRefused, match="test_close_refused"):
                    desk.close_run(run_id, reason="timed_out", caller="ses_desk", env=_env("ses_desk"), now=310.0)
            else:
                closed = desk.close_run(run_id, reason="timed_out", caller="ses_desk", env=_env("ses_desk"), now=310.0)
        finally:
            store.db.set_trace_callback(None)
        boundaries = [sql for sql in statements if sql in ("BEGIN IMMEDIATE", "COMMIT", "ROLLBACK")]
        assert boundaries == ["BEGIN IMMEDIATE", "ROLLBACK" if refuse_after_close else "COMMIT"]
        if refuse_after_close:
            after = {table: [tuple(row) for row in store.read(f"SELECT * FROM {table} ORDER BY 1")] for table in tables}
            assert after == before
        else:
            assert closed["run"]["state"] == "superseded"
            assert closed["done_count"] == 1 and closed["released_roots"] == [m_open]
            assert closed["card_notice"] is not None and closed["timeout_notice"] is not None
            session = room.session(sid, live=False)["data"]
            assert session["live_state"] == "stopped"
            assert store.read("SELECT state FROM purges WHERE target = ?", (sid,)) == []
            deadline = room.message(deadline_id)["data"]
            # Lifecycle [ap:40QKKD] rev 5 §5.5: X22 retired the unowed deadline with the close, in the one transaction.
            assert (deadline["state"], deadline["returned_why"]) == ("returned", "retired")
    finally:
        store.close()


def test_grill_rounds_ask_and_answers_for(tmp_path, monkeypatch, capsys):
    from engine.msg.worker import pass_one

    store, room, desk, cfg = _open_world(tmp_path)
    try:
        native_created = _patch_opencode_sessions(monkeypatch, "ses_desk_grill")
        mid = _insert_passed_message(
            store, key="ask:grill:1", kind="ask", sender="ses_asker", to="role:desk", passed_to="ses_desk", passed_seq=1
        )
        res = desk.start_run(
            "ses_desk",
            [mid],
            run_id="DK-20261215-000080",
            engine="opencode",
            requested_model="openai/gpt-6-sol",
            env=_env("ses_desk"),
            catalog=_CATALOG,
            now=300.0,
        )
        w_sid = res["desk_session"]

        round_file = tmp_path / "round-1.yaml"
        round_file.write_text(
            yaml.safe_dump(
                {
                    "round": 1,
                    "bar": [1, 2],
                    "program": "[ap:PRGOPN]",
                    "context": "Check standing rule.",
                    "questions": [{"n": 1, "q": "Does Dan allow this?", "recommended": "Yes"}],
                },
                sort_keys=False,
            ),
            encoding="utf-8",
        )
        rc_send = oc_desk.cmd_ask_proxy(
            argparse.Namespace(run="DK-20261215-000080", round_file=str(round_file), collect=False, round=None, proxy_session=None, json=True),
            cfg,
            caller=w_sid,
            engine="opencode",
            catalog=_CATALOG,
            env=_env(w_sid),
            now=310.0,
            desk=desk,
        )
        assert rc_send == 0
        sent_out = json.loads(capsys.readouterr().out)
        proxy_sid = sent_out["proxy_session"]
        ask_id = sent_out["ask_message_id"]
        ring_id = sent_out["ring_message_id"]

        # Verify role='desk-grill' started via U2-P5, ask keyed grill:<run>:1, and covered ring recorded.
        assert room.session(proxy_sid, live=False)["data"]["role"] == "desk-grill"
        ask_row = room.message(ask_id)["data"]
        assert ask_row["kind"] == "ask" and ask_row["key"] == "grill:DK-20261215-000080:1"
        assert ask_row["to"] == proxy_sid
        ring_row = room.message(ring_id)["data"]
        assert ring_row["kind"] == "ring" and ring_row["wake"] == f"covered:{ask_id}"
        assert room.session(proxy_sid, live=False)["data"]["close_on_done"] == 0

        def deliver(mid, now=311.0):
            return pass_one(
                store, mid, halt_lock_path=tmp_path / "no-halt.lock",
                opencode_prompt=lambda *_args, **_kwargs: (200, {"id": f"native-{mid}"}),
                capture_self_witness=lambda _pid: {"pid": 4242, "pid_start": 99, "boot_id": "private-boot"},
                catalog=_CATALOG, clock=lambda: now,
            )

        first = room.message_by_key("desk-grill:DK-20261215-000080")["data"]["id"]
        assert deliver(first)["outcome"] == "passed"
        assert deliver(ask_id)["outcome"] == "passed"

        # Before answer exists, --collect returns 2 with zero polling/sleep.
        rc_wait = oc_desk.cmd_ask_proxy(
            argparse.Namespace(run="DK-20261215-000080", round_file=None, collect=True, round=1, proxy_session=None, json=True),
            cfg,
            caller=w_sid,
            env=_env(w_sid),
            now=312.0,
            desk=desk,
        )
        assert rc_wait == 2
        wait_out = json.loads(capsys.readouterr().out)
        assert wait_out["answered"] is False

        # Stand-in answers via core Mail.send(kind='answer', reply_to=ask_id).
        reply_yaml = "```yaml\nanswers:\n  - n: 1\n    status: none\n    leads: []\n```\n"
        ans_msg, created = Mail(store).send(
            kind="answer",
            reply_to=ask_id,
            body=reply_yaml,
            env=_env(proxy_sid),
            now=315.0,
        )
        assert created is True
        assert [a["id"] for a in room.answers_for(ask_id)["items"]] == [ans_msg["id"]]

        rc_col = oc_desk.cmd_ask_proxy(
            argparse.Namespace(run="DK-20261215-000080", round_file=None, collect=True, round=1, proxy_session=None, json=True),
            cfg,
            caller=w_sid,
            env=_env(w_sid),
            now=316.0,
            desk=desk,
        )
        assert rc_col == 0
        col_out = json.loads(capsys.readouterr().out)
        assert col_out["answered"] is True
        assert col_out["grill"] == {"used": True, "proxy_session": proxy_sid, "rounds": 1}

        # A finished round is done, but the fresh proxy remains open for another round.
        state_sessions.stop(
            store, caller=proxy_sid, covers=ask_id, kind="done", env=_env(proxy_sid), now=317.0,
        )
        assert room.session(proxy_sid, live=False)["data"]["live_state"] == "running"
        with store.write("state") as tx:
            ring = dict(tx.execute("SELECT * FROM messages WHERE id=?", (ring_id,)).fetchone())
            assert state_messages.evaluate_wake(tx, ring, now=318.0) == (True, "covered:done", None)
        count = native_created["n"]
        round_file.write_text(yaml.safe_dump({
            "round": 2, "bar": [1, 2], "program": "[ap:PRGOPN]", "context": "Check the next point.",
            "questions": [{"n": 1, "q": "Does the same policy apply?", "recommended": "Yes"}],
        }), encoding="utf-8")
        assert oc_desk.cmd_ask_proxy(
            argparse.Namespace(run="DK-20261215-000080", round_file=str(round_file),
                               collect=False, round=None, proxy_session=None, json=True),
            cfg, caller=w_sid, engine="opencode", catalog=_CATALOG, env=_env(w_sid), now=318.0, desk=desk,
        ) == 0
        second = json.loads(capsys.readouterr().out)
        assert second["proxy_session"] == proxy_sid and native_created["n"] == count
        assert deliver(second["ask_message_id"], now=318.5)["outcome"] == "passed"
        second_answer, _ = Mail(store).send(
            kind="answer", reply_to=second["ask_message_id"], body=reply_yaml,
            env=_env(proxy_sid), now=319.0,
        )
        assert room.answers_for(second["ask_message_id"])["items"][0]["id"] == second_answer["id"]
        state_sessions.stop(
            store, caller=proxy_sid, covers=second["ask_message_id"], kind="done",
            close=True, env=_env(proxy_sid), now=320.0,
        )
        assert room.session(proxy_sid, live=False)["data"]["live_state"] == "stopped"
        with store.write("state") as tx:
            ring = dict(tx.execute("SELECT * FROM messages WHERE id=?", (second["ring_message_id"],)).fetchone())
            assert state_messages.evaluate_wake(tx, ring, now=320.0) == (True, "covered:done", None)
        assert oc_desk.cmd_ask_proxy(
            argparse.Namespace(run="DK-20261215-000080", round_file=None, collect=True,
                               round=2, proxy_session=None, json=True),
            cfg, caller=w_sid, env=_env(w_sid), now=321.0, desk=desk,
        ) == 0
        col_out = json.loads(capsys.readouterr().out)
        assert col_out["grill"] == {"used": True, "proxy_session": proxy_sid, "rounds": 2}

        # commit_ruling records grill_json verbatim.
        ruling, _, _ = desk.commit_ruling(
            "DK-20261215-000080",
            mid,
            _draft_payload(outcome="decided", root_message_id=mid),
            deliver="answer",
            grill=col_out["grill"],
            caller=w_sid,
            env=_env(w_sid),
            now=322.0,
        )
        assert ruling["grill"] == {"used": True, "proxy_session": proxy_sid, "rounds": 2}
    finally:
        store.close()


def test_rule_foreground_ingest_failure_exits_nonzero(tmp_path, monkeypatch, capsys):
    store, room, desk, cfg = _open_world(tmp_path)
    try:
        desk.set_mode("default", bar=[1, 2], grill_mode="auto", caller="ses_primary", env=_env("ses_primary"), now_ms=1000)
        _patch_opencode_sessions(monkeypatch, "ses_desk_run")
        mid = _insert_passed_message(
            store, key="ask:ing:1", kind="ask", sender="ses_asker", to="role:desk", passed_to="ses_desk", passed_seq=1
        )
        res = desk.start_run(
            "ses_desk",
            [mid],
            run_id="DK-20261215-000090",
            engine="opencode",
            requested_model="openai/gpt-6-sol",
            env=_env("ses_desk"),
            catalog=_CATALOG,
            now=300.0,
        )
        w_sid = res["desk_session"]
        draft_path = _write_draft(tmp_path, "d1.yaml", _draft_payload(outcome="decided", root_message_id=mid))

        def _failing_ingest(_cfg):
            raise RuntimeError("disk full during L5 ingest")

        rc = oc_desk.cmd_rule(
            argparse.Namespace(
                run="DK-20261215-000090",
                root=f"M-{mid}",
                file=str(draft_path),
                deliver="answer",
                answer_found=None,
                revises=None,
                dry_run=False,
                json=True,
            ),
            cfg,
            caller=w_sid,
            ingest=_failing_ingest,
            env=_env(w_sid),
            now=310.0,
            desk=desk,
        )
        assert rc == 1
        err_out = json.loads(capsys.readouterr().out)
        assert err_out["error"]["code"] == "ingest_failed"
        assert err_out["committed"] is True
        rid = err_out["ruling"]
        assert rid in err_out["error"]["message"]
        # Committed ruling and answer message stand intact in the database.
        stored = room.desk_ruling(rid)["data"]
        assert stored is not None and stored["outcome"] == "decided"
        assert room.active_answer_for(mid)["ok"] is True
    finally:
        store.close()


def test_desk_page_unreadable_refuses_run(tmp_path, monkeypatch, capsys):
    store, room, desk, cfg = _open_world(tmp_path)
    try:
        counter = _patch_opencode_sessions(monkeypatch, "ses_desk_run")
        mid = _insert_passed_message(
            store, key="ask:page:1", kind="ask", sender="ses_asker", to="role:desk", passed_to="ses_desk", passed_seq=1
        )

        def _broken_page(_handle: str) -> str:
            raise RuntimeError("workflowy daemon offline")

        rc = oc_desk.cmd_run(
            argparse.Namespace(from_messages=[f"M-{mid}"], run_id="DK-20261215-000100", dry_run=False, json=True),
            cfg,
            caller="ses_desk",
            read_desk_page=_broken_page,
            engine="opencode",
            catalog=_CATALOG,
            env=_env("ses_desk"),
            now=300.0,
            desk=desk,
        )
        assert rc == 1
        out = json.loads(capsys.readouterr().out)
        assert out["error"]["code"] == "desk_page_unreadable"
        assert counter["n"] == 0
        assert room.desk_run("DK-20261215-000100")["data"] is None
    finally:
        store.close()


def test_no_sqlite_master_probe(tmp_path, capsys):
    store, _room, desk, cfg = _open_world(tmp_path)
    try:
        needle = "sqlite_" + "master"
        for rel in (
            "scripts/engine/desk/__init__.py",
            "scripts/engine/desk/schema.py",
            "scripts/engine/desk/store.py",
            "scripts/engine/desk/fillers.py",
            "scripts/oc_desk.py",
        ):
            text = (REPO / rel).read_text(encoding="utf-8")
            assert needle not in text, f"forbidden {needle} found in {rel}"

        rc = oc_desk.cmd_status(
            oc_desk.build_parser().parse_args(["status", "--json"]),
            cfg,
            desk_session="ses_desk",
            desk=desk,
        )
        assert rc == 0
        out = json.loads(capsys.readouterr().out)
        assert out["desk_holder"] == "ses_desk"
        assert out["open_runs"] == []
    finally:
        store.close()


def test_desk_sweep_deleted_whole():
    for rel in (
        "scripts/engine/desk/sweep.py",
        "scripts/systemd/oc-desk-sweep.service",
        "scripts/systemd/oc-desk-sweep.timer",
        "scripts/test_engine_desk_sweep.py",
    ):
        assert not (REPO / rel).exists(), f"retired sweep file still exists: {rel}"

    with pytest.raises(ModuleNotFoundError):
        importlib.import_module("engine.desk.sweep")

    assert "sweep" not in oc_desk.COMMANDS
    assert "import-legacy" not in oc_desk.COMMANDS
    with pytest.raises(SystemExit):
        oc_desk.build_parser().parse_args(["sweep"])
    with pytest.raises(SystemExit):
        oc_desk.build_parser().parse_args(["import-legacy"])


# =====================================================================
# Locked FFE6L8:328 tests (5)
# =====================================================================


def test_already_answered_refuses_and_commits_nothing(tmp_path, monkeypatch):
    store, room, desk, _cfg = _open_world(tmp_path)
    try:
        _patch_opencode_sessions(monkeypatch, "ses_desk_run")
        mid = _insert_passed_message(
            store, key="ask:alr:1", kind="ask", sender="ses_asker", to="role:desk", passed_to="ses_desk", passed_seq=1
        )
        res = desk.start_run(
            "ses_desk",
            [mid],
            run_id="DK-20261215-000110",
            engine="opencode",
            requested_model="openai/gpt-6-sol",
            env=_env("ses_desk"),
            catalog=_CATALOG,
            now=300.0,
        )
        w_sid = res["desk_session"]
        ans, _ = Mail(store).send(kind="answer", reply_to=mid, body="First answer", env=_env(w_sid), now=305.0)
        seq_before = room.desk_seq_witness(0)["data"]["ruling_seq"]

        with pytest.raises(StateRefused) as exc:
            desk.commit_ruling(
                "DK-20261215-000110",
                mid,
                _draft_payload(outcome="decided", root_message_id=mid),
                deliver="answer",
                caller=w_sid,
                env=_env(w_sid),
                now=310.0,
            )
        assert exc.value.code == "already_answered"
        assert str(ans["id"]) in str(exc.value)
        assert desk.run_rulings("DK-20261215-000110") == []
        assert room.desk_seq_witness(0)["data"]["ruling_seq"] == seq_before
        assert room.desk_open_item_for_root(mid)["data"]["exit"] is None
    finally:
        store.close()


def test_finish_escalates_named_then_refuses_unexited(tmp_path, monkeypatch):
    store, room, desk, _cfg = _open_world(tmp_path)
    try:
        _patch_opencode_sessions(monkeypatch, "ses_desk_run")
        m1 = _insert_passed_message(
            store, key="ask:unex:1", kind="ask", sender="ses_asker", to="role:desk", passed_to="ses_desk", passed_seq=1
        )
        m2 = _insert_passed_message(
            store, key="ask:unex:2", kind="ask", sender="ses_asker", to="role:desk", passed_to="ses_desk", passed_seq=2
        )
        res = desk.start_run(
            "ses_desk",
            [m1, m2],
            run_id="DK-20261215-000120",
            engine="opencode",
            requested_model="openai/gpt-6-sol",
            env=_env("ses_desk"),
            catalog=_CATALOG,
            now=300.0,
        )
        w_sid = res["desk_session"]

        # Escalating m1 while m2 is still unexited MUST roll back step 1 (no escalate message, no relay, m1 still exit NULL).
        with pytest.raises(StateRefused) as exc:
            desk.finish_run(
                "DK-20261215-000120",
                escalate=[m1],
                caller=w_sid,
                env=_env(w_sid),
                now=310.0,
            )
        assert exc.value.code == "unexited_items"
        assert str(m2) in str(exc.value)
        assert room.desk_run("DK-20261215-000120")["data"]["state"] == "open"
        assert room.message_by_key("desk-escalate:DK-20261215-000120")["code"] == "not_found"
        assert room.desk_relay_for_root(m1)["data"] is None
        assert room.desk_open_item_for_root(m1)["data"]["exit"] is None
    finally:
        store.close()


def test_finish_retry_returns_recorded_result_no_reenroll(tmp_path, monkeypatch, capsys):
    store, _room, desk, cfg = _open_world(tmp_path)
    try:
        _patch_opencode_sessions(monkeypatch, "ses_desk_run")
        mid = _insert_passed_message(
            store, key="notice:retry:1", kind="notice", sender="ses_asker", to="role:desk", passed_to="ses_desk", passed_seq=1
        )
        res = desk.start_run(
            "ses_desk",
            [mid],
            run_id="DK-20261215-000130",
            engine="opencode",
            requested_model="openai/gpt-6-sol",
            env=_env("ses_desk"),
            catalog=_CATALOG,
            now=300.0,
        )
        w_sid = res["desk_session"]
        ruling, _, _ = desk.commit_ruling(
            "DK-20261215-000130",
            mid,
            _draft_payload(outcome="to-dan", root_message_id=mid),
            deliver="recorded",
            caller=w_sid,
            env=_env(w_sid),
            now=310.0,
        )
        explain_calls = {"n": 0}

        def _fake_explain(_cfg, **_kw):
            explain_calls["n"] += 1
            return 0

        ns = argparse.Namespace(run="DK-20261215-000130", escalate=[], for_dan=[ruling["id"]], json=True)
        assert oc_desk.cmd_finish(ns, cfg, caller=w_sid, explain_fn=_fake_explain, env=_env(w_sid), now=320.0, desk=desk) == 0
        out1 = json.loads(capsys.readouterr().out)
        assert out1["created"] is True
        assert explain_calls["n"] == 1

        # Exact retry returns recorded result with created=False and zero re-invocation of explain.
        assert oc_desk.cmd_finish(ns, cfg, caller=w_sid, explain_fn=_fake_explain, env=_env(w_sid), now=325.0, desk=desk) == 0
        out2 = json.loads(capsys.readouterr().out)
        assert out2["created"] is False
        assert out2["card_notice_message_id"] == out1["card_notice_message_id"]
        assert explain_calls["n"] == 1

        # Drifting retry refuses finish_payload_mismatch.
        with pytest.raises(StateRefused) as exc_drift:
            desk.finish_run("DK-20261215-000130", escalate=[], for_dan=["DR-OTHER"], caller=w_sid, env=_env(w_sid), now=330.0)
        assert exc_drift.value.code == "finish_payload_mismatch"
    finally:
        store.close()


def test_run_close_requests_run_session_close(tmp_path, monkeypatch):
    store, room, desk, _cfg = _open_world(tmp_path)
    try:
        _patch_opencode_sessions(monkeypatch, "ses_desk_run")
        mid = _insert_passed_message(
            store, key="ask:cls:1", kind="ask", sender="ses_asker", to="role:desk", passed_to="ses_desk", passed_seq=1
        )
        res = desk.start_run(
            "ses_desk",
            [mid],
            run_id="DK-20261215-000140",
            engine="opencode",
            requested_model="openai/gpt-6-sol",
            env=_env("ses_desk"),
            catalog=_CATALOG,
            now=300.0,
        )
        w_sid = res["desk_session"]
        assert room.session(w_sid, live=False)["data"]["live_state"] == "running"

        desk.close_run("DK-20261215-000140", reason="superseded", caller="ses_desk", env=_env("ses_desk"), now=330.0)
        w_after = room.session(w_sid, live=False)["data"]
        assert w_after["live_state"] == "stopped"
    finally:
        store.close()


def test_relayed_carry_answers_root_ask(tmp_path, monkeypatch):
    store, room, desk, _cfg = _open_world(tmp_path)
    try:
        _patch_opencode_sessions(monkeypatch, "ses_desk_run")
        # 1. Asker sends ask to role:inbox; passed to ses_inbox.
        ask_id = _insert_passed_message(
            store, key="ask:rel:1", kind="ask", sender="ses_asker", to="role:inbox", passed_to="ses_inbox", passed_seq=1
        )
        # 2. Inbox relays to role:desk atomically via Desk.record_inbox_relay (writes desk_relays seq=1).
        rel_out = desk.record_inbox_relay("role:desk", [ask_id], key="k-rel-1", caller="ses_inbox", env=_env("ses_inbox"), now=200.0)
        relay_mid = rel_out["relay_message_id"]
        # Mark relay message passed to ses_desk, then create a §5.6 carry of relay_mid on role:desk.
        with store.write("state") as tx:
            tx.execute(
                "UPDATE messages SET state='passed', passed_to='ses_desk', passed_seq=1, passed_at=210.0 WHERE id=?",
                (relay_mid,),
            )
        carry_mid = _insert_passed_message(
            store,
            key="carry:rel:1",
            kind="carry",
            sender="ses_inbox",
            to="role:desk",
            passed_to="ses_desk",
            passed_seq=2,
            carry_of=relay_mid,
            created_at=220.0,
        )

        # 3. Desk starts run from the carry message; expands desk_relays -> root_message_id=ask_id, source=relay_mid.
        res = desk.start_run(
            "ses_desk",
            [carry_mid],
            run_id="DK-20261215-000150",
            engine="opencode",
            requested_model="openai/gpt-6-sol",
            env=_env("ses_desk"),
            catalog=_CATALOG,
            now=300.0,
        )
        assert res["items"] == [{"root_message_id": ask_id, "source_message_id": relay_mid, "prior_released_run_id": None}]
        w_sid = res["desk_session"]

        # 4. Run session answers the ORIGINAL ask root via commit_ruling(deliver='answer') admitted by X18.
        ruling, ans, created = desk.commit_ruling(
            "DK-20261215-000150",
            ask_id,
            _draft_payload(outcome="decided", root_message_id=ask_id),
            deliver="answer",
            caller=w_sid,
            env=_env(w_sid),
            now=310.0,
        )
        assert created is True
        assert ans["kind"] == "answer"
        assert ans["reply_to"] == ask_id
        assert ans["to"] == "ses_asker"
        assert ans["key"] == f"answer:{ask_id}"
        assert ruling["root_message_id"] == ask_id
        assert room.active_answer_for(ask_id)["data"]["id"] == ans["id"]
    finally:
        store.close()


# =====================================================================
# Locked FFE6L8:329 tests (7)
# =====================================================================


def test_recorded_exit_names_found_answer(tmp_path, monkeypatch):
    store, _room, desk, _cfg = _open_world(tmp_path)
    try:
        _patch_opencode_sessions(monkeypatch, "ses_desk_run")
        mid = _insert_passed_message(
            store, key="ask:rec:1", kind="ask", sender="ses_asker", to="role:desk", passed_to="ses_desk", passed_seq=1
        )
        res = desk.start_run(
            "ses_desk",
            [mid],
            run_id="DK-20261215-000160",
            engine="opencode",
            requested_model="openai/gpt-6-sol",
            env=_env("ses_desk"),
            catalog=_CATALOG,
            now=300.0,
        )
        w_sid = res["desk_session"]

        # Without an active answer in Room -> answer_not_found.
        with pytest.raises(StateRefused) as exc_none:
            desk.commit_ruling(
                "DK-20261215-000160",
                mid,
                _draft_payload(outcome="parked", root_message_id=mid),
                deliver="recorded",
                caller=w_sid,
                env=_env(w_sid),
                now=305.0,
            )
        assert exc_none.value.code == "answer_not_found"

        # Record an active answer first, then test missing/wrong/matching answer_found.
        ans, _ = Mail(store).send(kind="answer", reply_to=mid, body="Recorded answer", env=_env(w_sid), now=306.0)
        with pytest.raises(StateRefused) as exc_req:
            desk.commit_ruling(
                "DK-20261215-000160",
                mid,
                _draft_payload(outcome="parked", root_message_id=mid),
                deliver="recorded",
                caller=w_sid,
                env=_env(w_sid),
                now=307.0,
            )
        assert exc_req.value.code == "answer_found_required"

        with pytest.raises(StateRefused) as exc_mis:
            desk.commit_ruling(
                "DK-20261215-000160",
                mid,
                _draft_payload(outcome="parked", root_message_id=mid),
                deliver="recorded",
                answer_found=ans["id"] + 99,
                caller=w_sid,
                env=_env(w_sid),
                now=308.0,
            )
        assert exc_mis.value.code == "answer_mismatch"

        ruling, sent_msg, created = desk.commit_ruling(
            "DK-20261215-000160",
            mid,
            _draft_payload(outcome="parked", root_message_id=mid),
            deliver="recorded",
            answer_found=ans["id"],
            caller=w_sid,
            env=_env(w_sid),
            now=309.0,
        )
        assert created is True
        assert sent_msg is None
        assert ruling["found_answer_id"] == ans["id"]
    finally:
        store.close()


def test_answer_needs_declared_deliver(tmp_path, capsys):
    store, _room, desk, cfg = _open_world(tmp_path)
    try:
        draft_path = _write_draft(tmp_path, "d_nodeliv.yaml", _draft_payload(outcome="decided", root_message_id=1))
        # Parser requires explicit --deliver.
        with pytest.raises(SystemExit):
            oc_desk.build_parser().parse_args(["rule", "--run", "DK-20261215-000170", "--root", "M-1", "--file", str(draft_path)])

        # Programmatic call without valid deliver refuses loudly without inferring from outcome.
        rc = oc_desk.cmd_rule(
            argparse.Namespace(
                run="DK-20261215-000170",
                root="M-1",
                file=str(draft_path),
                deliver=None,
                answer_found=None,
                revises=None,
                dry_run=False,
                json=True,
            ),
            cfg,
            desk=desk,
        )
        assert rc == 1
        out = json.loads(capsys.readouterr().out)
        assert out["error"]["code"] == "invalid_argument"
    finally:
        store.close()


def test_revision_supersedes_own_answer_only(tmp_path, monkeypatch):
    store, room, desk, _cfg = _open_world(tmp_path)
    try:
        _patch_opencode_sessions(monkeypatch, "ses_desk_run")
        # 1. Run 1 answers ask via Desk ruling DR1.
        ask1 = _insert_passed_message(
            store, key="ask:rev:1", kind="ask", sender="ses_asker", to="role:desk", passed_to="ses_desk", passed_seq=1
        )
        r1 = desk.start_run(
            "ses_desk",
            [ask1],
            run_id="DK-20261215-000180",
            engine="opencode",
            requested_model="openai/gpt-6-sol",
            env=_env("ses_desk"),
            catalog=_CATALOG,
            now=300.0,
        )
        w1 = r1["desk_session"]
        dr1, ans1, _ = desk.commit_ruling(
            "DK-20261215-000180",
            ask1,
            _draft_payload(outcome="decided", ruling="First ruling", root_message_id=ask1),
            deliver="answer",
            caller=w1,
            env=_env(w1),
            now=310.0,
        )
        desk.finish_run("DK-20261215-000180", caller=w1, env=_env(w1), now=315.0)

        # 2. Primary relays ask1 back to role:desk as a revision of DR1.
        rel = desk.relay_from_primary(
            [ask1], key="rev-1", revises=dr1["id"], caller="ses_primary", env=_env("ses_primary"), now=320.0
        )
        rel_mid = rel["relay_message_id"]
        with store.write("state") as tx:
            tx.execute(
                "UPDATE messages SET state='passed', passed_to='ses_desk', passed_seq=2, passed_at=325.0 WHERE id=?",
                (rel_mid,),
            )

        # 3. Run 2 revises DR1 -> succeeds using CQ-2 kind='steer' superseding ans1["id"].
        r2 = desk.start_run(
            "ses_desk",
            [rel_mid],
            run_id="DK-20261215-000181",
            engine="opencode",
            requested_model="openai/gpt-6-sol",
            env=_env("ses_desk"),
            catalog=_CATALOG,
            now=330.0,
        )
        w2 = r2["desk_session"]
        dr2, rev_msg, created = desk.commit_ruling(
            "DK-20261215-000181",
            ask1,
            _draft_payload(outcome="decided", ruling="Revised ruling", root_message_id=ask1),
            deliver="answer",
            revises=dr1["id"],
            caller=w2,
            env=_env(w2),
            now=335.0,
        )
        assert created is True
        assert rev_msg["kind"] == "steer"
        assert rev_msg["to"] == "ses_asker"
        assert rev_msg["reply_to"] == ask1
        assert rev_msg["supersedes"] == ans1["id"]
        assert rev_msg["key"] == f"desk:ruling:{dr2['id']}"
        assert dr2["revises"] == dr1["id"]
        assert dr2["answer_message_id"] == rev_msg["id"]
        desk.finish_run("DK-20261215-000181", caller=w2, env=_env(w2), now=340.0)

        # 4. Now trying to revise DR1 again (when DR2 already superseded DR1's answer) refuses not_own_answer!
        rel2 = desk.relay_from_primary(
            [ask1], key="rev-2", revises=dr1["id"], caller="ses_primary", env=_env("ses_primary"), now=345.0
        )
        rel2_mid = rel2["relay_message_id"]
        with store.write("state") as tx:
            tx.execute(
                "UPDATE messages SET state='passed', passed_to='ses_desk', passed_seq=3, passed_at=350.0 WHERE id=?",
                (rel2_mid,),
            )
        r3 = desk.start_run(
            "ses_desk",
            [rel2_mid],
            run_id="DK-20261215-000182",
            engine="opencode",
            requested_model="openai/gpt-6-sol",
            env=_env("ses_desk"),
            catalog=_CATALOG,
            now=355.0,
        )
        w3 = r3["desk_session"]
        with pytest.raises(StateRefused) as exc_own:
            desk.commit_ruling(
                "DK-20261215-000182",
                ask1,
                _draft_payload(outcome="decided", ruling="Stale DR1 revision", root_message_id=ask1),
                deliver="answer",
                revises=dr1["id"],
                caller=w3,
                env=_env(w3),
                now=360.0,
            )
        assert exc_own.value.code == "not_own_answer"
        assert room.message(rev_msg["id"])["data"]["supersedes"] == ans1["id"]
    finally:
        store.close()


def test_items_keyed_by_root_one_open_run(tmp_path, monkeypatch):
    store, _room, desk, _cfg = _open_world(tmp_path)
    try:
        _patch_opencode_sessions(monkeypatch, "ses_desk_run")
        ask_id = _insert_passed_message(
            store, key="ask:rootkey:1", kind="ask", sender="ses_asker", to="role:desk", passed_to="ses_desk", passed_seq=1
        )
        carry_id = _insert_passed_message(
            store,
            key="carry:rootkey:1",
            kind="carry",
            sender="ses_asker",
            to="role:desk",
            passed_to="ses_desk",
            passed_seq=2,
            carry_of=ask_id,
        )
        # First run claims ask_id directly.
        desk.start_run(
            "ses_desk",
            [ask_id],
            run_id="DK-20261215-000190",
            engine="opencode",
            requested_model="openai/gpt-6-sol",
            env=_env("ses_desk"),
            catalog=_CATALOG,
            now=300.0,
        )
        # Second run passing carry_id resolves to the SAME root ask_id and is refused by desk_run_items_open_root.
        with pytest.raises(StateRefused) as exc:
            desk.start_run(
                "ses_desk",
                [carry_id],
                run_id="DK-20261215-000191",
                engine="opencode",
                requested_model="openai/gpt-6-sol",
                env=_env("ses_desk"),
                catalog=_CATALOG,
                now=305.0,
            )
        assert exc.value.code == "item_claimed"
    finally:
        store.close()


def test_run_close_ruled_done_rest_released(tmp_path, monkeypatch):
    store, room, desk, _cfg = _open_world(tmp_path)
    try:
        _patch_opencode_sessions(monkeypatch, "ses_desk_run")
        m_ruled = _insert_passed_message(
            store, key="ask:split:1", kind="ask", sender="ses_asker", to="role:desk", passed_to="ses_desk", passed_seq=1
        )
        m_unruled = _insert_passed_message(
            store, key="ask:split:2", kind="ask", sender="ses_asker", to="role:desk", passed_to="ses_desk", passed_seq=2
        )
        res = desk.start_run(
            "ses_desk",
            [m_ruled, m_unruled],
            run_id="DK-20261215-000200",
            engine="opencode",
            requested_model="openai/gpt-6-sol",
            env=_env("ses_desk"),
            catalog=_CATALOG,
            now=300.0,
        )
        w_sid = res["desk_session"]
        ruling, ans, _ = desk.commit_ruling(
            "DK-20261215-000200",
            m_ruled,
            _draft_payload(outcome="decided", root_message_id=m_ruled),
            deliver="answer",
            caller=w_sid,
            env=_env(w_sid),
            now=310.0,
        )

        closed = desk.close_run("DK-20261215-000200", reason="superseded", caller="ses_desk", env=_env("ses_desk"), now=320.0)
        assert closed["done_count"] == 1
        assert closed["released_roots"] == [m_unruled]

        items = {it["root_message_id"]: it for it in room.desk_run_items("DK-20261215-000200")["items"]}
        assert items[m_ruled]["state"] == "done" and items[m_ruled]["ruling_id"] == ruling["id"]
        assert items[m_unruled]["state"] == "released" and items[m_unruled]["exit"] is None
        assert room.active_answer_for(m_ruled)["data"]["id"] == ans["id"]
    finally:
        store.close()


def test_dispatcher_decides_by_finished_not_rang_on(tmp_path, monkeypatch):
    store, room, desk, _cfg = _open_world(tmp_path)
    try:
        _patch_opencode_sessions(monkeypatch, "ses_desk_run")
        mid = _insert_passed_message(
            store, key="ask:rang:1", kind="ask", sender="ses_asker", to="role:desk", passed_to="ses_desk", passed_seq=1
        )
        res = desk.start_run(
            "ses_desk",
            [mid],
            run_id="DK-20261215-000210",
            engine="opencode",
            requested_model="openai/gpt-6-sol",
            env=_env("ses_desk"),
            catalog=_CATALOG,
            now=300.0,
        )
        # Even if the dispatcher's covered:M1 ring carries rang_on='covered:done', desk_runs.state is still 'open'!
        with store.write("state") as tx:
            tx.execute(
                "UPDATE messages SET state='passed', rang_on='covered:done', passed_to='ses_desk', passed_seq=2 WHERE id=?",
                (res["ring_message_id"],),
            )
        ring = room.message(res["ring_message_id"])["data"]
        run = room.desk_run("DK-20261215-000210")["data"]
        assert ring["rang_on"] == "covered:done"
        assert run["state"] == "open"
        # Therefore run-close succeeds because the sole decider is desk_runs.state != 'finished'.
        closed = desk.close_run("DK-20261215-000210", reason="superseded", caller="ses_desk", env=_env("ses_desk"), now=320.0)
        assert closed["run"]["state"] == "superseded"
        assert closed["released_roots"] == [mid]
    finally:
        store.close()


def test_dispatcher_covers_only_below_open_items(tmp_path, monkeypatch):
    store, _room, desk, _cfg = _open_world(tmp_path)
    try:
        _patch_opencode_sessions(monkeypatch, "ses_desk_run")
        m1 = _insert_passed_message(
            store, key="notice:cov:1", kind="notice", sender="ses_asker", to="role:desk", passed_to="ses_desk", passed_seq=1
        )
        m2 = _insert_passed_message(
            store, key="notice:cov:2", kind="notice", sender="ses_asker", to="role:desk", passed_to="ses_desk", passed_seq=2
        )
        m3 = _insert_passed_message(
            store, key="notice:cov:3", kind="notice", sender="ses_asker", to="role:desk", passed_to="ses_desk", passed_seq=3
        )
        # Nothing done yet -> cover bound is 0.
        assert desk.dispatcher_cover_bound("ses_desk") == 0

        # Finish m1 and m3, leave m2 open -> cover bound MUST stop at 1 (below open m2)!
        r1 = desk.start_run(
            "ses_desk",
            [m1],
            run_id="DK-20261215-000220",
            engine="opencode",
            requested_model="openai/gpt-6-sol",
            env=_env("ses_desk"),
            catalog=_CATALOG,
            now=300.0,
        )
        desk.commit_ruling(
            "DK-20261215-000220", m1, _draft_payload(outcome="parked", root_message_id=m1),
            deliver="recorded", caller=r1["desk_session"], env=_env(r1["desk_session"]), now=305.0,
        )
        desk.finish_run("DK-20261215-000220", caller=r1["desk_session"], env=_env(r1["desk_session"]), now=306.0)

        r2 = desk.start_run(
            "ses_desk",
            [m2],
            run_id="DK-20261215-000221",
            engine="opencode",
            requested_model="openai/gpt-6-sol",
            env=_env("ses_desk"),
            catalog=_CATALOG,
            now=310.0,
        )
        r3 = desk.start_run(
            "ses_desk",
            [m3],
            run_id="DK-20261215-000222",
            engine="opencode",
            requested_model="openai/gpt-6-sol",
            env=_env("ses_desk"),
            catalog=_CATALOG,
            now=312.0,
        )
        desk.commit_ruling(
            "DK-20261215-000222", m3, _draft_payload(outcome="parked", root_message_id=m3),
            deliver="recorded", caller=r3["desk_session"], env=_env(r3["desk_session"]), now=315.0,
        )
        desk.finish_run("DK-20261215-000222", caller=r3["desk_session"], env=_env(r3["desk_session"]), now=316.0)

        assert desk.dispatcher_cover_bound("ses_desk") == 1

        # Once m2 finishes, bound advances all the way through seq 3.
        desk.commit_ruling(
            "DK-20261215-000221", m2, _draft_payload(outcome="parked", root_message_id=m2),
            deliver="recorded", caller=r2["desk_session"], env=_env(r2["desk_session"]), now=320.0,
        )
        desk.finish_run("DK-20261215-000221", caller=r2["desk_session"], env=_env(r2["desk_session"]), now=321.0)
        assert desk.dispatcher_cover_bound("ses_desk") == 3
    finally:
        store.close()


# =====================================================================
# Locked FFE6L8:333 tests (2)
# =====================================================================


def test_explain_named_id_read_only_default_no_write_or_gate(tmp_path, monkeypatch, capsys):
    store, room, desk, cfg = _open_world(tmp_path)
    try:
        _patch_opencode_sessions(monkeypatch, "ses_desk_run")
        mid = _insert_passed_message(
            store, key="notice:expro:1", kind="notice", sender="ses_asker", to="role:desk", passed_to="ses_desk", passed_seq=1
        )
        res = desk.start_run(
            "ses_desk",
            [mid],
            run_id="DK-20261215-000230",
            engine="opencode",
            requested_model="openai/gpt-6-sol",
            env=_env("ses_desk"),
            catalog=_CATALOG,
            now=300.0,
        )
        w_sid = res["desk_session"]
        ruling, _, _ = desk.commit_ruling(
            "DK-20261215-000230",
            mid,
            _draft_payload(outcome="to-dan", title="Read-only lookup", root_message_id=mid),
            deliver="recorded",
            caller=w_sid,
            env=_env(w_sid),
            now=310.0,
        )
        # Strip desk_reports config AND provide zero caller identity: read-only default MUST still succeed.
        cfg_no_reports = {**cfg, "desk_reports": {}}
        side_effects = {"captured": 0, "dispatched": 0}

        def _forbid_capture(*_a, **_kw):
            side_effects["captured"] += 1
            raise AssertionError("read-only explain must never capture")

        def _forbid_dispatch(**_kw):
            side_effects["dispatched"] += 1
            raise AssertionError("read-only explain must never dispatch")

        # Bare explain -> prints help and exits 0.
        rc_bare = oc_desk.cmd_explain(
            argparse.Namespace(rulings=[], write_report=False, start=False, owed=False, again=False, json=False),
            cfg_no_reports,
            capture_page=_forbid_capture,
            dispatch_fn=_forbid_dispatch,
            desk=desk,
        )
        assert rc_bare == 0
        assert "--write-report" in capsys.readouterr().out

        # Named ruling with --again alone -> still read-only, zero write, zero gate!
        rc_ro = oc_desk.cmd_explain(
            argparse.Namespace(rulings=[ruling["id"]], write_report=False, start=False, owed=False, again=True, json=False),
            cfg_no_reports,
            capture_page=_forbid_capture,
            dispatch_fn=_forbid_dispatch,
            desk=desk,
        )
        assert rc_ro == 0
        text_out = capsys.readouterr().out
        assert ruling["id"] in text_out and "Read-only lookup" in text_out
        assert side_effects == {"captured": 0, "dispatched": 0}
        assert room.desk_ruling(ruling["id"])["data"]["report_ap"] is None

        # Missing ruling id exits 1 without mutating anything.
        rc_miss = oc_desk.cmd_explain(
            argparse.Namespace(rulings=["DR-20261215-999"], write_report=False, start=False, owed=False, again=False, json=False),
            cfg_no_reports,
            desk=desk,
        )
        assert rc_miss == 1
        assert "no such ruling" in capsys.readouterr().out
    finally:
        store.close()


def test_explain_write_report_named_id_starts_and_backlog_runs_owed(tmp_path, monkeypatch, capsys):
    store, room, desk, cfg = _open_world(tmp_path)
    try:
        _patch_opencode_sessions(monkeypatch, "ses_desk_exp")
        m1 = _insert_passed_message(
            store, key="notice:expw:1", kind="notice", sender="ses_asker", to="role:desk", passed_to="ses_desk", passed_seq=1
        )
        m2 = _insert_passed_message(
            store, key="notice:expw:2", kind="notice", sender="ses_asker", to="role:desk", passed_to="ses_desk", passed_seq=2
        )
        m3 = _insert_passed_message(
            store, key="notice:expw:3", kind="notice", sender="ses_asker", to="role:desk", passed_to="ses_desk", passed_seq=3
        )
        res = desk.start_run(
            "ses_desk",
            [m1, m2, m3],
            run_id="DK-20261215-000240",
            engine="opencode",
            requested_model="openai/gpt-6-sol",
            env=_env("ses_desk"),
            catalog=_CATALOG,
            now=300.0,
        )
        w_sid = res["desk_session"]
        r_named, _, _ = desk.commit_ruling(
            "DK-20261215-000240", m1, _draft_payload(outcome="to-dan", title="Named card", root_message_id=m1),
            deliver="recorded", caller=w_sid, env=_env(w_sid), now=310.0,
        )
        r_owed, _, _ = desk.commit_ruling(
            "DK-20261215-000240", m2, _draft_payload(outcome="to-dan", title="Backlog card", root_message_id=m2),
            deliver="recorded", caller=w_sid, env=_env(w_sid), now=311.0,
        )
        r_not_selected, _, _ = desk.commit_ruling(
            "DK-20261215-000240", m3, _draft_payload(outcome="parked", title="Not in for", root_message_id=m3),
            deliver="recorded", caller=w_sid, env=_env(w_sid), now=312.0,
        )

        captures: list[tuple[str, str, str]] = []

        def _fake_capture(dock: str, name: str, brief: str) -> str:
            captures.append((dock, name, brief))
            return f"[ap:exp{len(captures):03d}]"

        # 1. Named ID with --write-report captures once, records canonical [ap:...] report_ap, and starts role='desk-explain' via U2-P5.
        rc1 = oc_desk.cmd_explain(
            argparse.Namespace(rulings=[r_named["id"]], write_report=True, start=False, owed=False, again=False, json=True),
            cfg,
            capture_page=_fake_capture,
            engine="opencode",
            catalog=_CATALOG,
            env=_env("ses_desk"),
            now=320.0,
            desk=desk,
        )
        assert rc1 == 0
        out1 = json.loads(capsys.readouterr().out)
        assert len(out1["results"]) == 1
        row1 = out1["results"][0]
        assert row1["id"] == r_named["id"]
        assert row1["result"] == "started"
        assert row1["report_ap"] == "[ap:EXP001]"
        stored_named = room.desk_ruling(r_named["id"])["data"]
        assert type(stored_named["report_ap"]) is str
        assert stored_named["report_ap"] == "[ap:EXP001]"
        raw_ap = store.read("SELECT report_ap FROM desk_rulings WHERE ruling_id = ?", (r_named["id"],))[0]["report_ap"]
        assert type(raw_ap) is str and raw_ap == "[ap:EXP001]"
        # Direct record_report_ap contract: idempotent on same canonical AP, refuses different AP and non-AP handles.
        assert desk.record_report_ap(r_named["id"], "[ap:exp001]", now_ms=321000)["report_ap"] == "[ap:EXP001]"
        with pytest.raises(StateRefused) as exc_set:
            desk.record_report_ap(r_named["id"], "[ap:EXP999]", now_ms=322000)
        assert exc_set.value.code == "report_ap_already_set"
        with pytest.raises(StateRefused) as exc_non_ap:
            desk.record_report_ap(r_owed["id"], "12345678", now_ms=323000)
        assert exc_non_ap.value.code == "invalid_argument"
        assert room.session(row1["session"], live=False)["data"]["role"] == "desk-explain"
        assert room.message(row1["message_id"])["data"]["key"] == f"desk-explain:{r_named['id']}"

        # Calling --write-report on the same named ruling reuses report_ap without capturing a second page.
        rc1_repeat = oc_desk.cmd_explain(
            argparse.Namespace(rulings=[r_named["id"]], write_report=True, start=False, owed=False, again=False, json=True),
            cfg,
            capture_page=_fake_capture,
            engine="opencode",
            catalog=_CATALOG,
            env=_env("ses_desk"),
            now=325.0,
            desk=desk,
        )
        assert rc1_repeat == 0
        out1_rep = json.loads(capsys.readouterr().out)
        assert out1_rep["results"][0]["result"] == "already"
        assert out1_rep["results"][0]["report_ap"] == "[ap:EXP001]"
        assert len(captures) == 1

        # 2. Bare --write-report (backlog / --owed) exhausts Room.desk_explanations_active, picks r_owed, skips r_named (has report_ap) & r_not_selected.
        rc2 = oc_desk.cmd_explain(
            argparse.Namespace(rulings=[], write_report=True, start=False, owed=False, again=False, json=True),
            cfg,
            capture_page=_fake_capture,
            engine="opencode",
            catalog=_CATALOG,
            env=_env("ses_desk"),
            now=330.0,
            desk=desk,
        )
        assert rc2 == 0
        out2 = json.loads(capsys.readouterr().out)
        assert [r["id"] for r in out2["results"]] == [r_owed["id"]]
        assert out2["results"][0]["report_ap"] == "[ap:EXP002]"
        assert room.desk_ruling(r_owed["id"])["data"]["report_ap"] == "[ap:EXP002]"
        assert room.desk_ruling(r_not_selected["id"])["data"]["report_ap"] is None
        assert len(captures) == 2
    finally:
        store.close()


# =====================================================================
# Additional 8a Contract & Closure Tests (including [ap:CRWY2E] & U8-P11)
# =====================================================================


def test_v3_to_v4_migration_refuses_open_run_and_migrates_terminal_history(tmp_path):
    # Part A: Open pre-C7 run refuses migration with DeskMigrationBlocked naming every open run_id.
    p_open = tmp_path / "v3_open.sqlite3"
    s_open = Store.open(p_open, create=True)
    try:
        s_open.schema("desk", DESK_SCHEMA[:3], min_writer_version=1, min_reader_version=1)
        with s_open.write("desk") as tx:
            tx.execute(
                """INSERT INTO desk_runs (run_id, desk_label, state, started_at_ms)
                   VALUES ('DK-20261214-000001', 'Desk-001', 'running', 1700000000000)"""
            )
            tx.execute(
                """INSERT INTO desk_runs (run_id, desk_label, state, started_at_ms)
                   VALUES ('DK-20261214-000002', 'Desk-002', 'starting', 1700000001000)"""
            )
        with pytest.raises(DeskMigrationBlocked) as exc:
            desk_schema.ensure(s_open)
        assert "DK-20261214-000001" in str(exc.value)
        assert "DK-20261214-000002" in str(exc.value)
    finally:
        s_open.close()

    # Part B: Terminal v3 rows migrate cleanly into v4 with legacy_imported=1, pre_c7_report JSON,
    # dropped legacy tables/counters/'schema' mode, and floors 4/4.
    p_mig = tmp_path / "v3_term.sqlite3"
    s_mig = Store.open(p_mig, create=True)
    try:
        s_mig.schema("desk", DESK_SCHEMA[:3], min_writer_version=1, min_reader_version=1)
        with s_mig.write("desk") as tx:
            tx.execute(
                """INSERT INTO desk_runs (run_id, desk_label, state, started_at_ms, finished_at_ms, why)
                   VALUES ('DK-20261214-000010', 'Desk-010', 'finished', 1700000000000, 1700000060000, 'ok')"""
            )
            tx.execute(
                """INSERT INTO desk_runs (run_id, desk_label, state, started_at_ms, why)
                   VALUES ('DK-20261214-000011', 'Desk-011', 'failed', 1700000100000, 'boom')"""
            )
            tx.execute(
                """INSERT INTO desk_rulings (
                    ruling_id, run_id, item_ref, outcome, state, authority_rev, authority_actor,
                    written_at_ms, written_day, report_id, report_folder, report_opened_at_ms,
                    report_writer, report_error, legacy_imported, updated_seq, updated_at_ms
                ) VALUES (
                    'DR-20261214-001', 'DK-20261214-000010', 'B1.1', 'to-dan', 'active', 1, 'desk',
                    1700000010000, '2026-12-14', 'OLDAP1', 'reports/old', 1700000020000,
                    'cc-old', NULL, 0, 1, 1700000010000
                )"""
            )
            tx.execute("INSERT INTO desk_modes VALUES ('default', '[1,2]', 'auto', 'schema', 1700000000000)")
            tx.execute("INSERT INTO desk_modes VALUES ('[ap:PRG1]', '[1]', 'required', 'ses_mgr', 1700000000000)")
            for k in ("cutover_state", "cutover_phase", "sweep_heartbeat", "desk_label"):
                tx.execute("INSERT INTO desk_counters VALUES (?, 5, 'v', 1700000000000)", (k,))

        ver = desk_schema.ensure(s_mig)
        assert ver == 4

        runs = {r["run_id"]: dict(r) for r in s_mig.read("SELECT * FROM desk_runs")}
        assert runs["DK-20261214-000010"]["state"] == "finished"
        assert runs["DK-20261214-000010"]["started_at"] == pytest.approx(1700000000.0)
        assert runs["DK-20261214-000010"]["finished_at"] == pytest.approx(1700000060.0)
        assert runs["DK-20261214-000010"]["legacy_imported"] == 1
        assert runs["DK-20261214-000011"]["state"] == "superseded"
        assert runs["DK-20261214-000011"]["why"] == "pre_c7:failed: boom"

        rul = dict(s_mig.read("SELECT * FROM desk_rulings WHERE ruling_id='DR-20261214-001'")[0])
        assert rul["legacy_imported"] == 1
        assert rul["report_ap"] is None
        pre_rep = json.loads(rul["pre_c7_report"])
        assert pre_rep["id"] == "OLDAP1" and pre_rep["folder"] == "reports/old" and pre_rep["writer"] == "cc-old"

        modes = Desk(s_mig, ensure_schema=False).get_modes()
        assert modes["default"] is None
        assert "[ap:PRG1]" in modes["programs"]

        counters = {r["key"] for r in s_mig.read("SELECT key FROM desk_counters")}
        assert not (counters & {"cutover_state", "cutover_phase", "sweep_heartbeat"})
        assert {"store_id", "ruling_seq", "ruling_chain_hash", "desk_label"} <= counters

        # Dropped tables no longer exist.
        for dropped in ("desk_deliveries", "desk_proxy_rounds", "desk_proxy_answers", "desk_import_errors"):
            assert s_mig.read(f"PRAGMA table_info({dropped})") == []

        # Floors 4/4 recorded in engine_schema.
        es = dict(s_mig.read("SELECT version, min_writer_version, min_reader_version FROM engine_schema WHERE name='desk'")[0])
        assert es == {"version": 4, "min_writer_version": 4, "min_reader_version": 4}
    finally:
        s_mig.close()


def test_x14_scheduled_seat_wake_and_step0_fail_closed(tmp_path, monkeypatch):
    # Clock-aligned 5-minute ticks for role:inbox & role:desk; passthrough for carry, ring, explicit wake, non-scheduled.
    assert x14_scheduled_wake(None, phase="wake", sender="ses_a", to="role:inbox", kind="ask", key="k1", wake=None, now=300.0) == "at:600"
    assert x14_scheduled_wake(None, phase="wake", sender="ses_a", to="role:desk", kind="steer", key="k2", wake=None, now=599.9) == "at:600"
    assert x14_scheduled_wake(None, phase="wake", sender="ses_a", to="role:desk", kind="carry", key="k3", wake=None, now=301.0) is None
    assert x14_scheduled_wake(None, phase="wake", sender="ses_a", to="role:desk", kind="ring", key="k4", wake=None, now=301.0) is None
    assert x14_scheduled_wake(None, phase="wake", sender="ses_a", to="role:desk", kind="steer", key="k5", wake="now", now=301.0) is None
    assert x14_scheduled_wake(None, phase="wake", sender="ses_a", to="role:primary", kind="steer", key="k6", wake=None, now=301.0) is None
    assert x14_scheduled_wake(None, phase="record", sender="ses_a", to="role:desk", kind="steer", key="k7", wake=None, now=301.0) is None

    # Step 0 fail-closed on missing required key or disallowed seat.
    bad_toml = tmp_path / "bad_roles.toml"
    bad_toml.write_text(
        'schema_version = 1\n'
        '[roles]\n'
        'all = ["manager", "worker"]\n'
        'launchable_by_script = ["worker"]\n'
        'concurrency_capped = ["worker"]\n'
        'manager_only = ["manager"]\n'
        '[scheduled_seats]\n'
        '"role:inbox" = 300\n',
        encoding="utf-8",
    )
    with pytest.raises(StateRefused) as exc_miss:
        _load_scheduled_seats(bad_toml)
    assert exc_miss.value.code == "seat_schedule_unconfigured"

    bad_primary = tmp_path / "bad_primary.toml"
    bad_primary.write_text(
        'schema_version = 1\n'
        '[roles]\n'
        'all = ["manager", "worker"]\n'
        'launchable_by_script = ["worker"]\n'
        'concurrency_capped = ["worker"]\n'
        'manager_only = ["manager"]\n'
        '[scheduled_seats]\n'
        '"role:inbox" = 300\n'
        '"role:desk" = 300\n'
        '"role:primary" = 60\n',
        encoding="utf-8",
    )
    with pytest.raises(StateRefused) as exc_pri:
        _load_scheduled_seats(bad_primary)
    assert exc_pri.value.code == "seat_schedule_unconfigured"

    # build_f6_fillers translates misconfiguration into FillerLoadError at startup.
    monkeypatch.setattr(seat_roles, "SEAT_ROLES_PATH", bad_toml)
    ctx = BoundFillerContext(piece="F6", key_prefixes=())
    with pytest.raises(FillerLoadError) as exc_fl:
        build_f6_fillers(ctx)
    assert exc_fl.value.code == "seat_schedule_unconfigured"


def test_x18_all_four_custodian_cases_and_unknown_coverage_fail_closed(tmp_path, monkeypatch):
    store, _room, desk, _cfg = _open_world(tmp_path)
    try:
        _patch_opencode_sessions(monkeypatch, "ses_desk_run")
        # Case A: custodian == 'role:desk'
        ask_a = _insert_passed_message(
            store, key="ask:x18:a", kind="ask", sender="ses_asker", to="role:inbox", passed_to="ses_inbox", passed_seq=1
        )
        rel_a = desk.record_inbox_relay("role:desk", [ask_a], key="x18-a", caller="ses_inbox", env=_env("ses_inbox"), now=200.0)
        with store.write("state") as tx:
            tx.execute(
                "UPDATE messages SET state='passed', passed_to='ses_desk', passed_seq=1, passed_at=205.0 WHERE id=?",
                (rel_a["relay_message_id"],),
            )
        # Before any open run: inbox -> obligation_relayed, desk -> must_answer_in_desk_run, outsider -> not_answer_holder.
        with store.write(("desk", "state")) as tx:
            root_a = state_messages.root_of(tx, ask_a)
            with pytest.raises(StateRefused) as e1:
                x18_answer_custodian(tx, caller="ses_inbox", root=root_a, reply_to_id=ask_a)
            assert e1.value.code == "obligation_relayed"
            with pytest.raises(StateRefused) as e2:
                x18_answer_custodian(tx, caller="ses_desk", root=root_a, reply_to_id=ask_a)
            assert e2.value.code == "must_answer_in_desk_run"
            with pytest.raises(StateRefused) as e3:
                x18_answer_custodian(tx, caller="ses_outsider", root=root_a, reply_to_id=ask_a)
            assert e3.value.code == "not_answer_holder"

        # Start two desk-runs: run1 owns ask_a, run2 owns ask_other -> run2 gets item_not_in_run, run1 admitted.
        ask_other = _insert_passed_message(
            store, key="ask:x18:other", kind="ask", sender="ses_asker", to="role:desk", passed_to="ses_desk", passed_seq=2
        )
        r1 = desk.start_run("ses_desk", [rel_a["relay_message_id"]], run_id="DK-20261215-000301", engine="opencode", requested_model="openai/gpt-6-sol", env=_env("ses_desk"), catalog=_CATALOG, now=300.0)
        r2 = desk.start_run("ses_desk", [ask_other], run_id="DK-20261215-000302", engine="opencode", requested_model="openai/gpt-6-sol", env=_env("ses_desk"), catalog=_CATALOG, now=301.0)
        with store.write(("desk", "state")) as tx:
            root_a = state_messages.root_of(tx, ask_a)
            with pytest.raises(StateRefused) as e4:
                x18_answer_custodian(tx, caller=r2["desk_session"], root=root_a, reply_to_id=ask_a)
            assert e4.value.code == "item_not_in_run"
            assert x18_answer_custodian(tx, caller=r1["desk_session"], root=root_a, reply_to_id=ask_a) is None

        # Case B: custodian == 'role:primary' (after escalation)
        desk.finish_run("DK-20261215-000301", escalate=[ask_a], caller=r1["desk_session"], env=_env(r1["desk_session"]), now=310.0)
        with store.write(("desk", "state")) as tx:
            root_a = state_messages.root_of(tx, ask_a)
            for blocked in ("ses_inbox", "ses_desk", r1["desk_session"]):
                with pytest.raises(StateRefused) as eb:
                    x18_answer_custodian(tx, caller=blocked, root=root_a, reply_to_id=ask_a)
                assert eb.value.code == "obligation_escalated_to_primary"
            with pytest.raises(StateRefused) as eb_out:
                x18_answer_custodian(tx, caller="ses_outsider", root=root_a, reply_to_id=ask_a)
            assert eb_out.value.code == "not_answer_holder"
            assert x18_answer_custodian(tx, caller="ses_primary", root=root_a, reply_to_id=ask_a) is None

        # Case C: custodian == 'program:[ap:PRGOPN]' (after ruling_to_program)
        desk.commit_ruling(
            "DK-20261215-000302",
            ask_other,
            _draft_payload(outcome="decided", program="[ap:PRGOPN]", root_message_id=ask_other),
            deliver="to-program",
            caller=r2["desk_session"],
            env=_env(r2["desk_session"]),
            now=315.0,
        )
        with store.write(("desk", "state")) as tx:
            root_c = state_messages.root_of(tx, ask_other)
            for blocked in ("ses_inbox", "ses_desk", r2["desk_session"]):
                with pytest.raises(StateRefused) as ec:
                    x18_answer_custodian(tx, caller=blocked, root=root_c, reply_to_id=ask_other)
                assert ec.value.code == "obligation_delegated_to_program"
            with pytest.raises(StateRefused) as ec_out:
                x18_answer_custodian(tx, caller="ses_outsider", root=root_c, reply_to_id=ask_other)
            assert ec_out.value.code == "not_answer_holder"
            assert x18_answer_custodian(tx, caller="ses_prog_open", root=root_c, reply_to_id=ask_other) is None

        # Case D: direct concrete session custodian (latest is None)
        ask_d = _insert_passed_message(
            store, key="ask:x18:d", kind="ask", sender="ses_asker", to="ses_outsider", passed_to="ses_outsider", passed_seq=1
        )
        with store.write(("desk", "state")) as tx:
            root_d = state_messages.root_of(tx, ask_d)
            assert x18_answer_custodian(tx, caller="ses_outsider", root=root_d, reply_to_id=ask_d) is None
            with pytest.raises(StateRefused) as ed:
                x18_answer_custodian(tx, caller="ses_primary", root=root_d, reply_to_id=ask_d)
            assert ed.value.code == "not_answer_holder"
    finally:
        store.close()

    # Fail-closed unknown_coverage when desk_relays table does not exist (core state-only store).
    s_core = Store.open(tmp_path / "core_only.sqlite3", create=True)
    try:
        state_schema.ensure(s_core)
        with s_core.write("state") as tx:
            tx.execute(
                """INSERT INTO sessions (id, engine, role, program_kind, close_on_done, holds_seat, covered_seq, started_at)
                   VALUES ('ses_c1', 'opencode', 'worker', 'freestanding', 0, 0, 0, 100.0)"""
            )
            ask_c, _ = state_messages.send_message(
                tx, kind="ask", key="ask:coreonly:1", to="ses_c1", body="q", sender="ses_c1", env=_env("ses_c1"), now=101.0
            )
        with s_core.write("state") as tx:
            with pytest.raises(StateRefused) as exc_uc:
                state_messages.send_message(
                    tx, kind="answer", reply_to=ask_c["id"], body="a", sender="ses_c1", env=_env("ses_c1"), now=102.0
                )
            assert exc_uc.value.code == "unknown_coverage"
    finally:
        s_core.close()


def test_is_ring_root_rejects_direct_and_carried_rings_uniformly(tmp_path, monkeypatch):
    store, _room, desk, _cfg = _open_world(tmp_path)
    try:
        _patch_opencode_sessions(monkeypatch, "ses_desk_run")
        # Direct ring and carried ring on role:inbox and role:desk.
        ring_in = _insert_passed_message(
            store, key="ring:in:1", kind="ring", sender="ses_asker", to="role:inbox", passed_to="ses_inbox", passed_seq=1, wake="at:500"
        )
        carry_ring_in = _insert_passed_message(
            store, key="carry:ring:in:1", kind="carry", sender="ses_asker", to="role:inbox", passed_to="ses_inbox", passed_seq=2, carry_of=ring_in
        )
        ring_dk = _insert_passed_message(
            store, key="ring:dk:1", kind="ring", sender="ses_asker", to="role:desk", passed_to="ses_desk", passed_seq=1, wake="at:500"
        )
        carry_ring_dk = _insert_passed_message(
            store, key="carry:ring:dk:1", kind="carry", sender="ses_asker", to="role:desk", passed_to="ses_desk", passed_seq=2, carry_of=ring_dk
        )

        with store.write("state") as tx:
            assert _is_ring_root(tx, ring_in) is True
            assert _is_ring_root(tx, carry_ring_in) is True
            assert _is_ring_root(tx, ring_dk) is True
            assert _is_ring_root(tx, carry_ring_dk) is True

        for bad_in in (ring_in, carry_ring_in):
            with pytest.raises(StateRefused) as e_in:
                desk.record_inbox_relay("role:desk", [bad_in], key=f"k-in-{bad_in}", caller="ses_inbox", env=_env("ses_inbox"), now=200.0)
            assert e_in.value.code == "ring_not_relayable"

        for bad_dk in (ring_dk, carry_ring_dk):
            with pytest.raises(StateRefused) as e_pr:
                desk.relay_from_primary([bad_dk], key=f"k-pr-{bad_dk}", caller="ses_primary", env=_env("ses_primary"), now=200.0)
            assert e_pr.value.code == "ring_not_relayable"

            with pytest.raises(StateRefused) as e_sr:
                desk.start_run("ses_desk", [bad_dk], run_id=f"DK-20261215-00040{bad_dk}", engine="opencode", requested_model="openai/gpt-6-sol", env=_env("ses_desk"), catalog=_CATALOG, now=200.0)
            assert e_sr.value.code == "ring_not_batch_item"

        # X8 directly inside Tx2 also rejects carried ring.
        with store.write(("desk", "state")) as tx:
            tx.execute(
                """INSERT INTO sessions (id, engine, role, parent, program_kind, close_on_done, holds_seat, covered_seq, started_at, live_state)
                   VALUES ('ses_x8_w', 'opencode', 'desk-run', 'ses_desk', 'freestanding', 0, 0, 0, 200.0, 'running')"""
            )
            with pytest.raises(StateRefused) as e_x8:
                x8_start_run(
                    tx,
                    caller="ses_desk",
                    session_id="ses_x8_w",
                    m1_message_id=ring_dk,
                    role="desk-run",
                    run_id="DK-20261215-000410",
                    from_messages=[carry_ring_dk],
                    expected_items=[(ring_dk, ring_dk, None)],
                    now=210.0,
                )
            assert e_x8.value.code == "ring_not_batch_item"

        # dispatcher_cover_bound advances cleanly across BOTH direct rings and carried rings!
        assert desk.dispatcher_cover_bound("ses_desk") == 2
    finally:
        store.close()


def test_all_14_room_desk_readers_bounds_and_keyset_paging(tmp_path, monkeypatch):
    store, room, desk, _cfg = _open_world(tmp_path)
    try:
        _patch_opencode_sessions(monkeypatch, "ses_desk_run")
        # Seed modes, relays, multiple open runs, multiple items per source, and multiple rulings.
        desk.set_mode("default", bar=[1, 2], grill_mode="auto", caller="ses_primary", env=_env("ses_primary"), now_ms=1000)
        desk.set_mode("[ap:PRGOPN]", bar=[1], grill_mode="required", caller="ses_primary", env=_env("ses_primary"), now_ms=1001)

        a1 = _insert_passed_message(store, key="ask:rm:1", kind="ask", sender="ses_asker", to="role:inbox", passed_to="ses_inbox", passed_seq=1)
        a2 = _insert_passed_message(store, key="ask:rm:2", kind="ask", sender="ses_asker", to="role:inbox", passed_to="ses_inbox", passed_seq=2)
        a3 = _insert_passed_message(store, key="ask:rm:3", kind="ask", sender="ses_asker", to="role:desk", passed_to="ses_desk", passed_seq=3)
        rel = desk.record_inbox_relay("role:desk", [a1, a2], key="rm-rel", caller="ses_inbox", env=_env("ses_inbox"), now=200.0)
        rel_mid = rel["relay_message_id"]
        with store.write("state") as tx:
            tx.execute("UPDATE messages SET state='passed', passed_to='ses_desk', passed_seq=1, passed_at=205.0 WHERE id=?", (rel_mid,))

        r1 = desk.start_run("ses_desk", [rel_mid], run_id="DK-20261215-000501", engine="opencode", requested_model="openai/gpt-6-sol", env=_env("ses_desk"), catalog=_CATALOG, now=300.0)
        r2 = desk.start_run("ses_desk", [a3], run_id="DK-20261215-000502", engine="opencode", requested_model="openai/gpt-6-sol", env=_env("ses_desk"), catalog=_CATALOG, now=301.0)

        dr1, _, _ = desk.commit_ruling("DK-20261215-000501", a1, _draft_payload(outcome="decided", root_message_id=a1), deliver="answer", caller=r1["desk_session"], env=_env(r1["desk_session"]), now=310.0)
        dr2, _, _ = desk.commit_ruling("DK-20261215-000501", a2, _draft_payload(outcome="to-dan", root_message_id=a2), deliver="to-manager", caller=r1["desk_session"], env=_env(r1["desk_session"]), now=311.0)

        # 1. desk_relay_for_root
        assert room.desk_relay_for_root(a1)["data"]["relay_message_id"] == rel_mid
        # 2. desk_relays_for_message (paged limit=1)
        p1 = room.desk_relays_for_message(rel_mid, limit=1)
        assert len(p1["items"]) == 1 and p1["has_more"] is True
        p2 = room.desk_relays_for_message(rel_mid, limit=1, cursor=p1["next_cursor"])
        assert len(p2["items"]) == 1 and p2["has_more"] is False
        # 3. desk_run
        assert room.desk_run("DK-20261215-000501")["data"]["state"] == "open"
        # 4. desk_open_runs (paged limit=1)
        or1 = room.desk_open_runs(limit=1)
        assert or1["items"][0]["run_id"] == "DK-20261215-000501" and or1["has_more"] is True
        or2 = room.desk_open_runs(limit=1, cursor=or1["next_cursor"])
        assert or2["items"][0]["run_id"] == "DK-20261215-000502" and or2["has_more"] is False
        # 5. desk_run_items (paged limit=1)
        ri1 = room.desk_run_items("DK-20261215-000501", limit=1)
        assert ri1["items"][0]["root_message_id"] == a1 and ri1["has_more"] is True
        ri2 = room.desk_run_items("DK-20261215-000501", limit=1, cursor=ri1["next_cursor"])
        assert ri2["items"][0]["root_message_id"] == a2 and ri2["has_more"] is False
        # 6. desk_open_item_for_root
        assert room.desk_open_item_for_root(a3)["data"]["run_id"] == "DK-20261215-000502"
        # 7. desk_items_for_source (immutable keyset survives open -> done between pages!)
        src_p1 = room.desk_items_for_source(rel_mid, limit=1)
        assert src_p1["items"][0]["root_message_id"] == a1 and src_p1["has_more"] is True
        desk.finish_run("DK-20261215-000501", caller=r1["desk_session"], env=_env(r1["desk_session"]), now=315.0)
        src_p2 = room.desk_items_for_source(rel_mid, limit=1, cursor=src_p1["next_cursor"])
        assert src_p2["items"][0]["root_message_id"] == a2 and src_p2["items"][0]["state"] == "done" and src_p2["has_more"] is False
        # 8. desk_explanations_active (paged limit=1, drops written report_ap cleanly)
        ex1 = room.desk_explanations_active(limit=1)
        assert ex1["items"][0]["ruling_id"] == dr1["id"] and ex1["has_more"] is True
        ex2 = room.desk_explanations_active(limit=1, cursor=ex1["next_cursor"])
        assert ex2["items"][0]["ruling_id"] == dr2["id"] and ex2["has_more"] is False
        # 9. desk_ruling
        assert room.desk_ruling(dr1["id"])["data"]["id"] == dr1["id"]
        # 10. desk_seq_witness
        w = room.desk_seq_witness(1)["data"]
        assert w["ruling_seq"] >= 2 and w["chain_hash"] is not None and w["store_id"] is not None
        # 11. desk_settled_since
        st = room.desk_settled_since(0, limit=10)
        assert [r["id"] for r in st["items"]] == [dr1["id"]]
        # 12. desk_history (paged limit=1 + single ruling_id)
        h1 = room.desk_history(limit=1)
        assert len(h1["items"]) == 1 and h1["has_more"] is True
        h2 = room.desk_history(limit=1, cursor=h1["next_cursor"])
        assert len(h2["items"]) == 1 and h2["has_more"] is False
        assert room.desk_history(ruling_id=dr2["id"])["items"][0]["id"] == dr2["id"]
        # 13. desk_changes_since
        ch = room.desk_changes_since(0, limit=1)
        assert len(ch["items"]) == 1 and ch["data"]["has_more"] is True and ch["data"]["end_seq"] == 1
        # 14. desk_modes (paged limit=1)
        m_p1 = room.desk_modes(limit=1)
        assert len(m_p1["items"]) == 1 and m_p1["has_more"] is True
        m_p2 = room.desk_modes(limit=1, cursor=m_p1["next_cursor"])
        assert len(m_p2["items"]) == 1 and m_p2["has_more"] is False

        # Hard bounds (limit <= 0 or > 500), invalid cursor, and invalid state refuse via Room invalid_argument.
        for bad_lim in (0, -1, 501):
            bad_res = room.desk_open_runs(limit=bad_lim)
            assert bad_res["ok"] is False and bad_res["code"] == "invalid_argument"
        bad_cur = room.desk_history(cursor="not-a-valid-cursor")
        assert bad_cur["ok"] is False and bad_cur["code"] == "invalid_argument"
        bad_st = room.desk_items_for_source(rel_mid, state="bogus")
        assert bad_st["ok"] is False and bad_st["code"] == "invalid_argument"
        assert r2["run_id"] == "DK-20261215-000502"
    finally:
        store.close()


def test_close_run_surviving_cards_timeout_notice_and_commit_custody_transfers(tmp_path, monkeypatch):
    store, room, desk, _cfg = _open_world(tmp_path)
    try:
        _patch_opencode_sessions(monkeypatch, "ses_desk_run")
        m_card = _insert_passed_message(store, key="ask:cust:1", kind="ask", sender="ses_asker", to="role:desk", passed_to="ses_desk", passed_seq=1)
        m_prog = _insert_passed_message(store, key="ask:cust:2", kind="ask", sender="ses_asker", to="role:desk", passed_to="ses_desk", passed_seq=2)
        m_left = _insert_passed_message(store, key="ask:cust:3", kind="ask", sender="ses_asker", to="role:desk", passed_to="ses_desk", passed_seq=3)

        r1 = desk.start_run("ses_desk", [m_card, m_prog, m_left], run_id="DK-20261215-000601", engine="opencode", requested_model="openai/gpt-6-sol", env=_env("ses_desk"), catalog=_CATALOG, now=300.0)
        w1 = r1["desk_session"]

        # Sealed program target refuses target_program_sealed.
        with pytest.raises(StateRefused) as exc_sealed:
            desk.commit_ruling(
                "DK-20261215-000601",
                m_prog,
                _draft_payload(outcome="decided", program="[ap:PRGSLD]", root_message_id=m_prog),
                deliver="to-program",
                caller=w1,
                env=_env(w1),
                now=305.0,
            )
        assert exc_sealed.value.code == "target_program_sealed"

        # to-manager on ask transfers custody to role:primary (ruling_to_manager); also mark to-dan/show_dan so T37-4 card notice fires!
        desk.commit_ruling(
            "DK-20261215-000601",
            m_card,
            _draft_payload(outcome="to-dan", show_dan=True, root_message_id=m_card),
            deliver="to-manager",
            caller=w1,
            env=_env(w1),
            now=310.0,
        )
        assert room.desk_relay_for_root(m_card)["data"]["transfer_kind"] == "ruling_to_manager"
        assert room.desk_relay_for_root(m_card)["data"]["to_seat"] == "role:primary"

        # to-program on ask transfers custody to program:[ap:PRGOPN] (ruling_to_program).
        desk.commit_ruling(
            "DK-20261215-000601",
            m_prog,
            _draft_payload(outcome="decided", program="[ap:PRGOPN]", root_message_id=m_prog),
            deliver="to-program",
            caller=w1,
            env=_env(w1),
            now=312.0,
        )
        assert room.desk_relay_for_root(m_prog)["data"]["transfer_kind"] == "ruling_to_program"
        assert room.desk_relay_for_root(m_prog)["data"]["to_seat"] == "program:[ap:PRGOPN]"

        # close_run(timed_out) preserves 2 done items, releases m_left, sends BOTH desk-cards (T37-4) AND desk-run-timeout!
        closed = desk.close_run("DK-20261215-000601", reason="timed_out", caller="ses_desk", env=_env("ses_desk"), now=350.0)
        assert closed["done_count"] == 2
        assert closed["released_roots"] == [m_left]
        assert closed["card_notice"] is not None and closed["card_notice"]["key"] == "desk-cards:DK-20261215-000601"
        assert closed["timeout_notice"] is not None and closed["timeout_notice"]["key"] == "desk-run-timeout:DK-20261215-000601"
        assert f"M-{m_left}" in closed["timeout_notice"]["body"]

        # Now role:primary can answer m_card and program:[ap:PRGOPN]'s Conductor can answer m_prog via X18!
        ans_pri, ok1 = Mail(store).send(kind="answer", reply_to=m_card, body="Primary answers", env=_env("ses_primary"), now=360.0)
        ans_prg, ok2 = Mail(store).send(kind="answer", reply_to=m_prog, body="Program answers", env=_env("ses_prog_open"), now=361.0)
        assert ok1 is True and ans_pri["to"] == "ses_asker"
        assert ok2 is True and ans_prg["to"] == "ses_asker"
    finally:
        store.close()


def test_cmd_relay_primary_relay_and_primary_revision_idempotent(tmp_path, monkeypatch, capsys):
    store, room, desk, cfg = _open_world(tmp_path)
    try:
        _patch_opencode_sessions(monkeypatch, "ses_desk_run")
        # Un-relayed role:inbox ask is NOT relayable by primary.
        m_in = _insert_passed_message(store, key="ask:pr:in", kind="ask", sender="ses_asker", to="role:inbox", passed_to="ses_inbox", passed_seq=1)
        rc_bad = oc_desk.cmd_relay(
            argparse.Namespace(items=[f"M-{m_in}"], revises=None, file=None, key="bad-1", json=True),
            cfg,
            caller="ses_primary",
            env=_env("ses_primary"),
            now=200.0,
            desk=desk,
        )
        assert rc_bad == 1
        assert json.loads(capsys.readouterr().out)["error"]["code"] == "not_relayable_by_primary"

        # Case (1) primary_relay from a passed role:primary message, with exact-repeat idempotence and mismatch refusal.
        m_pri = _insert_passed_message(store, key="ask:pr:1", kind="ask", sender="ses_asker", to="role:primary", passed_to="ses_primary", passed_seq=1)
        body_file = tmp_path / "rel_body.txt"
        body_file.write_text("Please handle this at the Desk.", encoding="utf-8")

        rc1 = oc_desk.cmd_relay(
            argparse.Namespace(items=[f"M-{m_pri}"], revises=None, file=str(body_file), key="pr-k1", json=True),
            cfg,
            caller="ses_primary",
            env=_env("ses_primary"),
            now=210.0,
            desk=desk,
        )
        assert rc1 == 0
        out1 = json.loads(capsys.readouterr().out)
        assert out1["created"] is True and out1["roots"] == [m_pri]
        assert room.desk_relay_for_root(m_pri)["data"]["transfer_kind"] == "primary_relay"
        # X14 wrote clock-aligned 5-min wake at:300 on the relayed message to role:desk.
        assert room.message(out1["relay_message_id"])["data"]["wake"] == "at:300"

        rc1_rep = oc_desk.cmd_relay(
            argparse.Namespace(items=[f"M-{m_pri}"], revises=None, file=str(body_file), key="pr-k1", json=True),
            cfg,
            caller="ses_primary",
            env=_env("ses_primary"),
            now=215.0,
            desk=desk,
        )
        assert rc1_rep == 0
        out1_rep = json.loads(capsys.readouterr().out)
        assert out1_rep["created"] is False and out1_rep["relay_message_id"] == out1["relay_message_id"]

        body_file_drift = tmp_path / "rel_body2.txt"
        body_file_drift.write_text("Different body", encoding="utf-8")
        rc1_drift = oc_desk.cmd_relay(
            argparse.Namespace(items=[f"M-{m_pri}"], revises=None, file=str(body_file_drift), key="pr-k1", json=True),
            cfg,
            caller="ses_primary",
            env=_env("ses_primary"),
            now=216.0,
            desk=desk,
        )
        assert rc1_drift == 1
        assert json.loads(capsys.readouterr().out)["error"]["code"] == "relay_key_mismatch"
    finally:
        store.close()


def test_close_card_leaves_ruling_message_in_force_no_docket_crwy2e(tmp_path, monkeypatch, capsys):
    """[ap:CRWY2E] (Desk-921, Desk-922, Desk-923): closing show_dan/to-dan/parked cards never supersedes messages; overrule/wipe do."""
    store, room, desk, cfg = _open_world(tmp_path)
    try:
        _patch_opencode_sessions(monkeypatch, "ses_desk_run")
        # Confirm no dk_decisions table exists in v4 engine.sqlite3.
        assert store.read("PRAGMA table_info(dk_decisions)") == []

        m_show = _insert_passed_message(store, key="notice:crwy:1", kind="notice", sender="ses_asker", to="role:desk", passed_to="ses_desk", passed_seq=1)
        m_card = _insert_passed_message(store, key="notice:crwy:2", kind="notice", sender="ses_asker", to="role:desk", passed_to="ses_desk", passed_seq=2)
        m_park = _insert_passed_message(store, key="notice:crwy:3", kind="notice", sender="ses_asker", to="role:desk", passed_to="ses_desk", passed_seq=3)
        m_over = _insert_passed_message(store, key="notice:crwy:4", kind="notice", sender="ses_asker", to="role:desk", passed_to="ses_desk", passed_seq=4)

        res = desk.start_run(
            "ses_desk",
            [m_show, m_card, m_park, m_over],
            run_id="DK-20261215-000700",
            engine="opencode",
            requested_model="openai/gpt-6-sol",
            env=_env("ses_desk"),
            catalog=_CATALOG,
            now=300.0,
        )
        w_sid = res["desk_session"]

        # Desk-921: show_dan ruling delivered to program.
        dr_show, msg_show, _ = desk.commit_ruling(
            "DK-20261215-000700", m_show,
            _draft_payload(outcome="decided", show_dan=True, program="[ap:PRGOPN]", root_message_id=m_show),
            deliver="to-program", caller=w_sid, env=_env(w_sid), now=305.0,
        )
        # Desk-922: to-dan card delivered to standing role:primary.
        dr_card, msg_card, _ = desk.commit_ruling(
            "DK-20261215-000700", m_card,
            _draft_payload(outcome="to-dan", root_message_id=m_card),
            deliver="to-manager", caller=w_sid, env=_env(w_sid), now=306.0,
        )
        # Desk-923: parked card.
        dr_park, msg_park, _ = desk.commit_ruling(
            "DK-20261215-000700", m_park,
            _draft_payload(outcome="parked", root_message_id=m_park),
            deliver="recorded", caller=w_sid, env=_env(w_sid), now=307.0,
        )
        assert msg_park is None
        # Contrast ruling to be overruled.
        dr_over, msg_over, _ = desk.commit_ruling(
            "DK-20261215-000700", m_over,
            _draft_payload(outcome="decided", program="[ap:PRGOPN]", root_message_id=m_over),
            deliver="to-program", caller=w_sid, env=_env(w_sid), now=308.0,
        )
        desk.finish_run("DK-20261215-000700", caller=w_sid, env=_env(w_sid), now=310.0)

        # Close all three (show_dan, to-dan, parked) through cmd_fate -> Desk.record_fate.
        for rid in (dr_show["id"], dr_card["id"], dr_park["id"]):
            rc = oc_desk.cmd_fate(
                argparse.Namespace(command="close", ruling=rid, note="Dan reviewed", by_turn="T-1", json=True),
                cfg,
                caller="ses_primary",
                env=_env("ses_primary"),
                now=320.0,
                desk=desk,
            )
            assert rc == 0
            out = json.loads(capsys.readouterr().out)
            assert out["state"] == "answered"

        # Cards left open_cards and CARDS_OR_SHOWN_SQL.
        assert desk.open_cards() == []
        assert store.read(CARDS_OR_SHOWN_SQL, ("DK-20261215-000700",)) == []

        # Ruling messages stay completely untouched and unsuperseded in core messages!
        for mid_in_force in (msg_show["id"], msg_card["id"]):
            assert room.message(mid_in_force)["data"]["state"] == "waiting"
            assert room.messages(supersedes=mid_in_force)["items"] == []

        # By contrast, overrule on dr_over sends a superseding notice referencing msg_over["id"].
        rc_ov = oc_desk.cmd_fate(
            argparse.Namespace(command="overrule", ruling=dr_over["id"], note="Dan chose option B", by_turn="T-2", json=True),
            cfg,
            caller="ses_primary",
            env=_env("ses_primary"),
            now=325.0,
            desk=desk,
        )
        assert rc_ov == 0
        assert json.loads(capsys.readouterr().out)["state"] == "overruled"
        sup_items = room.messages(supersedes=msg_over["id"])["items"]
        assert len(sup_items) == 1
        assert sup_items[0]["key"] == f"desk:fate:{dr_over['id']}:2"
        assert sup_items[0]["to"] == "program:[ap:PRGOPN]"
    finally:
        store.close()


def test_cmd_wake_sends_at_timer_as_attested_session(tmp_path, capsys):
    store, room, desk, cfg = _open_world(tmp_path)
    try:
        body_file = tmp_path / "wake_body.txt"
        body_file.write_text("Follow up on pending check.", encoding="utf-8")

        # Unattested caller refuses loudly via I-3.
        rc_un = oc_desk.cmd_wake(
            argparse.Namespace(target="[ap:PRGOPN]", at="2026-12-15T18:00:00Z", file=str(body_file), json=True),
            cfg,
            env={},
            now=300.0,
            desk=desk,
        )
        assert rc_un == 1
        capsys.readouterr()

        # Attested session sends I-10 ring timer with wake='at:<epoch>' to program:[ap:PRGOPN].
        rc_ok = oc_desk.cmd_wake(
            argparse.Namespace(target="[ap:PRGOPN]", at="2026-12-15T18:00:00Z", file=str(body_file), json=True),
            cfg,
            env=_env("ses_desk"),
            now=300.0,
            desk=desk,
        )
        assert rc_ok == 0
        out = json.loads(capsys.readouterr().out)
        assert out["created"] is True
        assert out["to"] == "program:[ap:PRGOPN]"
        assert out["wake"] == "at:1797357600"
        row = room.message(out["message_id"])["data"]
        assert row["kind"] == "ring"
        assert row["sender"] == "ses_desk"
        assert row["wake"] == "at:1797357600"
        assert row["body"] == "Follow up on pending check."
    finally:
        store.close()


def test_room_desk_released_roots_and_item_status_bounded_keyset_and_errors(tmp_path, monkeypatch):
    """WO-2 Leg 2: Room.desk_released_roots & Room.desk_item_status decide Desk item/released-root state directly via declared indexes."""
    store, room, desk, _cfg = _open_world(tmp_path)
    try:
        _patch_opencode_sessions(monkeypatch, "ses_desk_run")
        assert not hasattr(room, "desk_released_items")

        # Empty store returns empty page and all-false/None item status.
        empty_all = room.desk_released_roots()
        assert empty_all["ok"] is True and empty_all["items"] == []
        assert empty_all["has_more"] is False and empty_all["next_cursor"] is None
        empty_st = room.desk_item_status(999999, 999999)
        assert empty_st["ok"] is True and empty_st["data"] == {
            "root_message_id": 999999,
            "source_message_id": 999999,
            "done": False,
            "open_for_source": False,
            "open_run_id": None,
            "prior_released_run_id": None,
        }

        m1 = _insert_passed_message(store, key="ask:relp:1", kind="ask", sender="ses_asker", to="role:desk", passed_to="ses_desk", passed_seq=1)
        m2 = _insert_passed_message(store, key="ask:relp:2", kind="ask", sender="ses_asker", to="role:desk", passed_to="ses_desk", passed_seq=2)
        m3 = _insert_passed_message(store, key="ask:relp:3", kind="ask", sender="ses_asker", to="role:desk", passed_to="ses_desk", passed_seq=3)
        m4 = _insert_passed_message(store, key="ask:relp:4", kind="ask", sender="ses_asker", to="role:desk", passed_to="ses_desk", passed_seq=4)
        m5 = _insert_passed_message(store, key="ask:relp:5", kind="ask", sender="ses_asker", to="role:desk", passed_to="ses_desk", passed_seq=5)
        m6 = _insert_passed_message(store, key="ask:relp:6", kind="ask", sender="ses_asker", to="role:desk", passed_to="ses_desk", passed_seq=6)

        # Run 801 releases m1, m2, m6.
        desk.start_run("ses_desk", [m1, m2, m6], run_id="DK-20261215-000801", engine="opencode", requested_model="openai/gpt-6-sol", env=_env("ses_desk"), catalog=_CATALOG, now=300.0)
        desk.close_run("DK-20261215-000801", reason="timed_out", caller="ses_desk", env=_env("ses_desk"), now=305.0)

        # Run 802 releases m1 a second time, plus m3 and m4.
        desk.start_run("ses_desk", [m1, m3, m4], run_id="DK-20261215-000802", engine="opencode", requested_model="openai/gpt-6-sol", env=_env("ses_desk"), catalog=_CATALOG, now=310.0)
        desk.close_run("DK-20261215-000802", reason="superseded", caller="ses_desk", env=_env("ses_desk"), now=315.0)

        # Run 803 finishes m2 (done on same source) — must be excluded from desk_released_roots.
        r3 = desk.start_run("ses_desk", [m2], run_id="DK-20261215-000803", engine="opencode", requested_model="openai/gpt-6-sol", env=_env("ses_desk"), catalog=_CATALOG, now=320.0)
        desk.commit_ruling("DK-20261215-000803", m2, _draft_payload(outcome="decided", root_message_id=m2), deliver="answer", caller=r3["desk_session"], env=_env(r3["desk_session"]), now=325.0)
        desk.finish_run("DK-20261215-000803", caller=r3["desk_session"], env=_env(r3["desk_session"]), now=330.0)

        # Run 804 opens m4 — must be excluded from desk_released_roots.
        desk.start_run("ses_desk", [m4], run_id="DK-20261215-000804", engine="opencode", requested_model="openai/gpt-6-sol", env=_env("ses_desk"), catalog=_CATALOG, now=335.0)

        # Run 805 finishes m5, then primary relays --revises creating new source rev_mid, and Run 806 releases (m5, rev_mid).
        r5 = desk.start_run("ses_desk", [m5], run_id="DK-20261215-000805", engine="opencode", requested_model="openai/gpt-6-sol", env=_env("ses_desk"), catalog=_CATALOG, now=340.0)
        dr5, _, _ = desk.commit_ruling("DK-20261215-000805", m5, _draft_payload(outcome="decided", root_message_id=m5), deliver="answer", caller=r5["desk_session"], env=_env(r5["desk_session"]), now=345.0)
        desk.finish_run("DK-20261215-000805", caller=r5["desk_session"], env=_env(r5["desk_session"]), now=350.0)
        rev5 = desk.relay_from_primary([m5], key="relp-rev5", revises=dr5["id"], body="Revise m5", caller="ses_primary", env=_env("ses_primary"), now=355.0)
        rev5_mid = rev5["relay_message_id"]
        with store.write("state") as tx:
            tx.execute("UPDATE messages SET state='passed', passed_to='ses_desk', passed_seq=7, passed_at=356.0 WHERE id=?", (rev5_mid,))
        desk.start_run("ses_desk", [rev5_mid], run_id="DK-20261215-000806", engine="opencode", requested_model="openai/gpt-6-sol", env=_env("ses_desk"), catalog=_CATALOG, now=360.0)
        desk.close_run("DK-20261215-000806", reason="timed_out", caller="ses_desk", env=_env("ses_desk"), now=365.0)

        # Run 807 finishes m6 on a newer source row — newest row is done, so m6 must be excluded from desk_released_roots.
        m6_src2 = _insert_passed_message(store, key="ask:relp:6:src2", kind="steer", sender="ses_primary", to="role:desk", passed_to="ses_desk", passed_seq=8)
        with store.write("desk") as tx:
            tx.execute(
                "INSERT INTO desk_runs (run_id, desk_label, desk_session, dispatcher, state, m1_message_id, started_at, finished_at, legacy_imported) "
                "VALUES ('DK-20261215-000807', 'Desk-807', 'ses_run_807', 'ses_desk', 'finished', ?, 370.0, 375.0, 0)",
                (m6_src2,),
            )
            tx.execute(
                "INSERT INTO desk_run_items (run_id, root_message_id, source_message_id, state, exit) "
                "VALUES ('DK-20261215-000807', ?, ?, 'done', 'ruled')",
                (m6, m6_src2),
            )

        # Keyset paging (limit=1) returns each currently-released root once with newest prior_released_run_id in root_message_id ASC order.
        expected = [
            {"root_message_id": m1, "source_message_id": m1, "prior_released_run_id": "DK-20261215-000802"},
            {"root_message_id": m3, "source_message_id": m3, "prior_released_run_id": "DK-20261215-000802"},
            {"root_message_id": m5, "source_message_id": rev5_mid, "prior_released_run_id": "DK-20261215-000806"},
        ]
        got: list[dict[str, Any]] = []
        cursor = None
        for idx in range(len(expected)):
            page = room.desk_released_roots(limit=1, cursor=cursor)
            assert page["ok"] is True
            assert len(page["items"]) == 1
            got.append(page["items"][0])
            if idx < len(expected) - 1:
                assert page["has_more"] is True and page["next_cursor"] is not None
            else:
                assert page["has_more"] is False and page["next_cursor"] is None
            cursor = page["next_cursor"]
        assert got == expected

        # limit=2 paging produces exact same sequence in two pages, and immutable cursor survives state change on earlier root.
        p1 = room.desk_released_roots(limit=2)
        assert p1["ok"] is True and p1["has_more"] is True and p1["items"] == expected[:2]
        p2 = room.desk_released_roots(limit=2, cursor=p1["next_cursor"])
        assert p2["ok"] is True and p2["has_more"] is False and p2["next_cursor"] is None and p2["items"] == expected[2:]

        # desk_item_status returns exact single-source/root facts from declared indexes (accepting int and "M-<id>").
        assert room.desk_item_status(f"M-{m1}", m1)["data"] == {
            "root_message_id": m1,
            "source_message_id": m1,
            "done": False,
            "open_for_source": False,
            "open_run_id": None,
            "prior_released_run_id": "DK-20261215-000802",
        }
        assert room.desk_item_status(m2, f"M-{m2}")["data"] == {
            "root_message_id": m2,
            "source_message_id": m2,
            "done": True,
            "open_for_source": False,
            "open_run_id": None,
            "prior_released_run_id": "DK-20261215-000801",
        }
        assert room.desk_item_status(m4, m4)["data"] == {
            "root_message_id": m4,
            "source_message_id": m4,
            "done": False,
            "open_for_source": True,
            "open_run_id": "DK-20261215-000804",
            "prior_released_run_id": "DK-20261215-000802",
        }
        assert room.desk_item_status(m5, m5)["data"]["done"] is True
        assert room.desk_item_status(m5, rev5_mid)["data"] == {
            "root_message_id": m5,
            "source_message_id": rev5_mid,
            "done": False,
            "open_for_source": False,
            "open_run_id": None,
            "prior_released_run_id": "DK-20261215-000806",
        }

        # Hard limit enforcement (1..500), bad ids, and malformed/wrong-kind cursor refuse invalid_argument.
        assert room.desk_released_roots(limit=500)["ok"] is True
        for bad_lim in (0, -1, 501, True):
            res = room.desk_released_roots(limit=bad_lim)
            assert res["ok"] is False and res["code"] == "invalid_argument"
        bad_cur = room.desk_released_roots(cursor="not-a-cursor")
        assert bad_cur["ok"] is False and bad_cur["code"] == "invalid_argument"
        other_cur = room.desk_items_for_source(m1, limit=1)["next_cursor"]
        assert other_cur is not None
        wrong_kind = room.desk_released_roots(cursor=other_cur)
        assert wrong_kind["ok"] is False and wrong_kind["code"] == "invalid_argument"
        for bad_id in (0, -5, "not-an-id", True):
            r_bad_root = room.desk_item_status(bad_id, m1)
            r_bad_src = room.desk_item_status(m1, bad_id)
            assert r_bad_root["ok"] is False and r_bad_root["code"] == "invalid_argument"
            assert r_bad_src["ok"] is False and r_bad_src["code"] == "invalid_argument"

        # EXPLAIN QUERY PLAN confirms zero table scan and zero TEMP B-TREE on both readers.
        plan_sql = (
            "EXPLAIN QUERY PLAN "
            "SELECT r.root_message_id, r.source_message_id, r.run_id AS prior_released_run_id "
            "FROM desk_run_items r INDEXED BY desk_run_items_root_released "
            "WHERE r.state = 'released' AND r.root_message_id > ? "
            "AND NOT EXISTS (SELECT 1 FROM desk_run_items o INDEXED BY desk_run_items_open_root WHERE o.root_message_id = r.root_message_id AND o.state = 'open') "
            "AND NOT EXISTS (SELECT 1 FROM desk_run_items d INDEXED BY desk_run_items_root_source WHERE d.root_message_id = r.root_message_id AND d.source_message_id = r.source_message_id AND d.state IN ('open', 'done')) "
            "AND NOT EXISTS (SELECT 1 FROM desk_run_items newer INDEXED BY desk_run_items_root_source WHERE newer.root_message_id = r.root_message_id AND newer.run_id > r.run_id) "
            "ORDER BY r.root_message_id ASC LIMIT ?"
        )
        plans = [row[3] for row in store.read(plan_sql, (m1, 2))]
        assert any("desk_run_items_root_released" in p for p in plans), plans
        assert not any("TEMP B-TREE" in p for p in plans), plans
        assert not any(p.startswith("SCAN ") and "USING INDEX" not in p for p in plans), plans
    finally:
        store.close()

    # Absent desk tables fail closed with unknown_coverage (no sqlite_master probe).
    bare = Store.memory()
    try:
        missing_rel = Room.over(bare).desk_released_roots()
        assert missing_rel["ok"] is False and missing_rel["code"] == "unknown_coverage"
        missing_st = Room.over(bare).desk_item_status(1, 1)
        assert missing_st["ok"] is False and missing_st["code"] == "unknown_coverage"
    finally:
        bare.close()


def test_cmd_status_and_run_dry_run_room_only_over_open_done_released(tmp_path, monkeypatch, capsys):
    """WO-2 Leg 2: oc_desk._preview_batch_items and cmd_status print Room answers directly with zero client-side composition."""
    oc_desk_text = (REPO / "scripts/oc_desk.py").read_text(encoding="utf-8")
    for forbidden in (
        "FROM desk_",
        "snap.read(",
        "_active_or_done_roots",
        "done_by_source",
        "seen_rel",
        "desk_released_items",
    ):
        assert forbidden not in oc_desk_text, f"forbidden {forbidden!r} remains in scripts/oc_desk.py"

    store, room, desk, cfg = _open_world(tmp_path)
    try:
        counter = _patch_opencode_sessions(monkeypatch, "ses_desk_run")
        desk.set_mode("default", bar=[1, 2], grill_mode="auto", caller="ses_primary", env=_env("ses_primary"), now_ms=1000)
        m_done = _insert_passed_message(store, key="ask:st:done", kind="ask", sender="ses_asker", to="role:desk", passed_to="ses_desk", passed_seq=1)
        m_rel = _insert_passed_message(store, key="ask:st:rel", kind="ask", sender="ses_asker", to="role:desk", passed_to="ses_desk", passed_seq=2)
        m_open = _insert_passed_message(store, key="ask:st:open", kind="ask", sender="ses_asker", to="role:desk", passed_to="ses_desk", passed_seq=3)
        m_new = _insert_passed_message(store, key="ask:st:new", kind="ask", sender="ses_asker", to="role:desk", passed_to="ses_desk", passed_seq=4)
        m_rel2 = _insert_passed_message(store, key="ask:st:rel2", kind="ask", sender="ses_asker", to="role:desk", passed_to="ses_desk", passed_seq=5)

        # m_done: released once, then retried and finished done (must NOT appear as released_roots or uncovered).
        desk.start_run("ses_desk", [m_done], run_id="DK-20261215-000900", engine="opencode", requested_model="openai/gpt-6-sol", env=_env("ses_desk"), catalog=_CATALOG, now=295.0)
        desk.close_run("DK-20261215-000900", reason="timed_out", caller="ses_desk", env=_env("ses_desk"), now=297.0)
        r_done = desk.start_run("ses_desk", [m_done], run_id="DK-20261215-000901", engine="opencode", requested_model="openai/gpt-6-sol", env=_env("ses_desk"), catalog=_CATALOG, now=300.0)
        desk.commit_ruling("DK-20261215-000901", m_done, _draft_payload(outcome="decided", root_message_id=m_done), deliver="answer", caller=r_done["desk_session"], env=_env(r_done["desk_session"]), now=305.0)
        desk.finish_run("DK-20261215-000901", caller=r_done["desk_session"], env=_env(r_done["desk_session"]), now=310.0)

        # m_rel: released twice (902 then 903) — latest prior_released_run_id must be 903.
        desk.start_run("ses_desk", [m_rel], run_id="DK-20261215-000902", engine="opencode", requested_model="openai/gpt-6-sol", env=_env("ses_desk"), catalog=_CATALOG, now=315.0)
        desk.close_run("DK-20261215-000902", reason="timed_out", caller="ses_desk", env=_env("ses_desk"), now=320.0)
        desk.start_run("ses_desk", [m_rel], run_id="DK-20261215-000903", engine="opencode", requested_model="openai/gpt-6-sol", env=_env("ses_desk"), catalog=_CATALOG, now=325.0)
        desk.close_run("DK-20261215-000903", reason="superseded", caller="ses_desk", env=_env("ses_desk"), now=330.0)

        # m_open: currently open in run 904.
        desk.start_run("ses_desk", [m_open], run_id="DK-20261215-000904", engine="opencode", requested_model="openai/gpt-6-sol", env=_env("ses_desk"), catalog=_CATALOG, now=335.0)

        # m_rel2: released once in run 905 — tests true multi-root paging on cmd_status.
        desk.start_run("ses_desk", [m_rel2], run_id="DK-20261215-000905", engine="opencode", requested_model="openai/gpt-6-sol", env=_env("ses_desk"), catalog=_CATALOG, now=340.0)
        desk.close_run("DK-20261215-000905", reason="timed_out", caller="ses_desk", env=_env("ses_desk"), now=345.0)
        spawns_before = counter["n"]

        parser = oc_desk.build_parser()

        # Default cmd_status via real CLI parser: open_runs=[904], uncovered=[m_rel, m_new, m_rel2], released_roots=[m_rel @ 903, m_rel2 @ 905].
        rc_st = oc_desk.cmd_status(parser.parse_args(["status", "--json"]), cfg, desk_session="ses_desk", desk=desk)
        assert rc_st == 0
        st = json.loads(capsys.readouterr().out)
        assert [r["run_id"] for r in st["open_runs"]] == ["DK-20261215-000904"]
        assert [it["root_message_id"] for it in st["uncovered_items"]] == [m_rel, m_new, m_rel2]
        assert st["released_roots"] == [
            {"root_message_id": m_rel, "source_message_id": m_rel, "prior_released_run_id": "DK-20261215-000903"},
            {"root_message_id": m_rel2, "source_message_id": m_rel2, "prior_released_run_id": "DK-20261215-000905"},
        ]
        assert st["released_has_more"] is False
        assert st["released_next_cursor"] is None

        # Explicit bounded released paging via CLI flags: Room filters m_done and deduplicates m_rel in SQL,
        # so page 1 returns [m_rel @ 903] directly (no wasted empty page) and page 2 returns [m_rel2 @ 905].
        rc_p1 = oc_desk.cmd_status(
            parser.parse_args(["status", "--released-limit", "1", "--json"]),
            cfg,
            desk_session="ses_desk",
            desk=desk,
        )
        assert rc_p1 == 0
        st_p1 = json.loads(capsys.readouterr().out)
        assert st_p1["released_roots"] == [
            {"root_message_id": m_rel, "source_message_id": m_rel, "prior_released_run_id": "DK-20261215-000903"}
        ]
        assert st_p1["released_has_more"] is True and st_p1["released_next_cursor"] is not None

        rc_p2 = oc_desk.cmd_status(
            parser.parse_args(["status", "--released-limit", "1", "--released-cursor", st_p1["released_next_cursor"], "--json"]),
            cfg,
            desk_session="ses_desk",
            desk=desk,
        )
        assert rc_p2 == 0
        st_p2 = json.loads(capsys.readouterr().out)
        assert st_p2["released_roots"] == [
            {"root_message_id": m_rel2, "source_message_id": m_rel2, "prior_released_run_id": "DK-20261215-000905"}
        ]
        assert st_p2["released_has_more"] is False and st_p2["released_next_cursor"] is None

        # cmd_run --dry-run skips m_done, surfaces prior_released_run_id on m_rel, keeps m_new, spawns nothing.
        rc_dry = oc_desk.cmd_run(
            parser.parse_args(["run", "--from-messages", f"M-{m_done}", f"M-{m_rel}", f"M-{m_new}", "--dry-run", "--json"]),
            cfg,
            caller="ses_desk",
            read_desk_page=lambda _h: "Desk standing instructions.",
            conversation=lambda _c, _p: "",
            env=_env("ses_desk"),
            desk=desk,
        )
        assert rc_dry == 0
        dry = json.loads(capsys.readouterr().out)
        assert dry["dry_run"] is True
        assert [(it["root_message_id"], it["prior_released_run_id"]) for it in dry["items"]] == [
            (m_rel, "DK-20261215-000903"),
            (m_new, None),
        ]
        assert "Prior released run: DK-20261215-000903" in dry["message"]
        assert counter["n"] == spawns_before

        # cmd_run --dry-run on an open root refuses item_claimed via Room.desk_item_status.
        rc_claimed = oc_desk.cmd_run(
            parser.parse_args(["run", "--from-messages", f"M-{m_open}", "--dry-run", "--json"]),
            cfg,
            caller="ses_desk",
            read_desk_page=lambda _h: "Desk standing instructions.",
            conversation=lambda _c, _p: "",
            env=_env("ses_desk"),
            desk=desk,
        )
        assert rc_claimed == 1
        assert json.loads(capsys.readouterr().out)["error"]["code"] == "item_claimed"
    finally:
        store.close()


def test_relay_from_primary_key_replay_transfer_kind_check(tmp_path, monkeypatch):
    """WO-20: relay_from_primary compares request transfer_kind strictly; reusing primary_relay key with --revises refuses relay_key_mismatch."""
    store, room, desk, _cfg = _open_world(tmp_path)
    try:
        _patch_opencode_sessions(monkeypatch, "ses_desk_run")
        shared_body = "Shared explicit relay body from file F."

        # 1. Primary relays a passed role:primary ask with key K and explicit body F (no --revises -> primary_relay).
        m_pri = _insert_passed_message(
            store, key="ask:wo20:1", kind="ask", sender="ses_asker", to="role:primary", passed_to="ses_primary", passed_seq=1
        )
        rel1 = desk.relay_from_primary(
            [m_pri], key="wo20-k", body=shared_body, caller="ses_primary", env=_env("ses_primary"), now=200.0
        )
        assert rel1["created"] is True
        rel1_mid = rel1["relay_message_id"]
        assert room.desk_relay_for_root(m_pri)["data"]["transfer_kind"] == "primary_relay"

        # Exact replay of primary_relay returns created=False.
        rel1_rep = desk.relay_from_primary(
            [m_pri], key="wo20-k", body=shared_body, caller="ses_primary", env=_env("ses_primary"), now=205.0
        )
        assert rel1_rep["created"] is False and rel1_rep["relay_message_id"] == rel1_mid

        # 2. Desk processes and finishes ruling DR-prior (custodian stays role:desk).
        with store.write("state") as tx:
            tx.execute(
                "UPDATE messages SET state='passed', passed_to='ses_desk', passed_seq=1, passed_at=210.0 WHERE id=?",
                (rel1_mid,),
            )
        r1 = desk.start_run(
            "ses_desk",
            [rel1_mid],
            run_id="DK-20261215-000950",
            engine="opencode",
            requested_model="openai/gpt-6-sol",
            env=_env("ses_desk"),
            catalog=_CATALOG,
            now=215.0,
        )
        dr1, _, _ = desk.commit_ruling(
            "DK-20261215-000950",
            m_pri,
            _draft_payload(outcome="decided", root_message_id=m_pri),
            deliver="answer",
            caller=r1["desk_session"],
            env=_env(r1["desk_session"]),
            now=220.0,
        )
        desk.finish_run("DK-20261215-000950", caller=r1["desk_session"], env=_env(r1["desk_session"]), now=225.0)

        # 3. Reusing key K + identical body F WITH --revises DR-prior MUST refuse relay_key_mismatch (not silently return created=False!).
        with pytest.raises(StateRefused) as exc_rev_reuse:
            desk.relay_from_primary(
                [m_pri],
                key="wo20-k",
                revises=dr1["id"],
                body=shared_body,
                caller="ses_primary",
                env=_env("ses_primary"),
                now=230.0,
            )
        assert exc_rev_reuse.value.code == "relay_key_mismatch"
        assert room.desk_relay_for_root(m_pri)["data"]["transfer_kind"] == "primary_relay"

        # 4. Fresh key with --revises DR-prior creates primary_revision; exact replay returns created=False;
        # reusing that key without --revises refuses relay_key_mismatch.
        rev1 = desk.relay_from_primary(
            [m_pri],
            key="wo20-k-rev",
            revises=dr1["id"],
            body=shared_body,
            caller="ses_primary",
            env=_env("ses_primary"),
            now=235.0,
        )
        assert rev1["created"] is True
        latest_rev = room.desk_relay_for_root(m_pri)["data"]
        assert latest_rev["transfer_kind"] == "primary_revision"
        assert latest_rev["from_seat"] == "role:desk"

        rev1_rep = desk.relay_from_primary(
            [m_pri],
            key="wo20-k-rev",
            revises=dr1["id"],
            body=shared_body,
            caller="ses_primary",
            env=_env("ses_primary"),
            now=240.0,
        )
        assert rev1_rep["created"] is False and rev1_rep["relay_message_id"] == rev1["relay_message_id"]

        with pytest.raises(StateRefused) as exc_plain_reuse:
            desk.relay_from_primary(
                [m_pri],
                key="wo20-k-rev",
                revises=None,
                body=shared_body,
                caller="ses_primary",
                env=_env("ses_primary"),
                now=245.0,
            )
        assert exc_plain_reuse.value.code == "relay_key_mismatch"

        # 5. Case (1) primary-custody revision (--revises after to-manager returns custody to role:primary)
        # records transfer_kind='primary_revision' so exact replay returns created=False and non-revision replay refuses.
        m_pri2 = _insert_passed_message(
            store, key="ask:wo20:2", kind="ask", sender="ses_asker", to="role:desk", passed_to="ses_desk", passed_seq=2
        )
        r2 = desk.start_run(
            "ses_desk",
            [m_pri2],
            run_id="DK-20261215-000951",
            engine="opencode",
            requested_model="openai/gpt-6-sol",
            env=_env("ses_desk"),
            catalog=_CATALOG,
            now=250.0,
        )
        dr2, _, _ = desk.commit_ruling(
            "DK-20261215-000951",
            m_pri2,
            _draft_payload(outcome="to-manager", root_message_id=m_pri2),
            deliver="to-manager",
            caller=r2["desk_session"],
            env=_env(r2["desk_session"]),
            now=255.0,
        )
        desk.finish_run("DK-20261215-000951", caller=r2["desk_session"], env=_env(r2["desk_session"]), now=260.0)
        assert room.desk_relay_for_root(m_pri2)["data"]["to_seat"] == "role:primary"

        rev2 = desk.relay_from_primary(
            [m_pri2],
            key="wo20-k-pri-rev",
            revises=dr2["id"],
            body=shared_body,
            caller="ses_primary",
            env=_env("ses_primary"),
            now=265.0,
        )
        assert rev2["created"] is True
        latest_rev2 = room.desk_relay_for_root(m_pri2)["data"]
        assert latest_rev2["from_seat"] == "role:primary"
        assert latest_rev2["transfer_kind"] == "primary_revision"

        rev2_rep = desk.relay_from_primary(
            [m_pri2],
            key="wo20-k-pri-rev",
            revises=dr2["id"],
            body=shared_body,
            caller="ses_primary",
            env=_env("ses_primary"),
            now=270.0,
        )
        assert rev2_rep["created"] is False and rev2_rep["relay_message_id"] == rev2["relay_message_id"]

        with pytest.raises(StateRefused) as exc_pri_rev_mismatch:
            desk.relay_from_primary(
                [m_pri2],
                key="wo20-k-pri-rev",
                revises=None,
                body=shared_body,
                caller="ses_primary",
                env=_env("ses_primary"),
                now=275.0,
            )
        assert exc_pri_rev_mismatch.value.code == "relay_key_mismatch"
    finally:
        store.close()


def test_cmd_mode_bootstraps_empty_desk_modes_and_partial_or_rule_fail_closed(tmp_path, monkeypatch, capsys):
    """WO-R4: cmd_mode initializes default on an empty v4 desk_modes table when both --bar and --grill are explicit;
    partial cmd_mode and cmd_rule still fail closed (DeskModesUnreadable / desk_modes_unreadable) with zero fabricated defaults."""
    from memory import desk_records

    store, room, desk, cfg = _open_world(tmp_path)
    try:
        parser = oc_desk.build_parser()
        # Empty v4 table has no schema-authored or fabricated default mode.
        assert desk.get_modes() == {"default": None, "programs": {}}
        with pytest.raises(desk_records.DeskModesUnreadable, match="missing 'default' scope"):
            desk_records.mode_for(desk.get_modes(), None)

        # (b) Partial cmd_mode (only --bar, or only --grill) on an empty table fails closed.
        rc_bar_only = oc_desk.cmd_mode(
            parser.parse_args(["mode", "default", "--bar", "1,2", "--json"]),
            cfg,
            caller="ses_primary",
            env=_env("ses_primary"),
            now_ms=1000,
            desk=desk,
        )
        assert rc_bar_only == 1
        err_bar = json.loads(capsys.readouterr().out)
        assert err_bar["ok"] is False and err_bar["error"]["code"] == "desk_modes_unreadable"
        assert desk.get_modes()["default"] is None

        rc_grill_only = oc_desk.cmd_mode(
            parser.parse_args(["mode", "default", "--grill", "auto", "--json"]),
            cfg,
            caller="ses_primary",
            env=_env("ses_primary"),
            now_ms=1000,
            desk=desk,
        )
        assert rc_grill_only == 1
        err_grill = json.loads(capsys.readouterr().out)
        assert err_grill["ok"] is False and err_grill["error"]["code"] == "desk_modes_unreadable"
        assert desk.get_modes()["default"] is None

        # (c) cmd_rule on an empty table fails closed with desk_modes_unreadable and commits zero rulings.
        _patch_opencode_sessions(monkeypatch, "ses_desk_run")
        mid = _insert_passed_message(
            store, key="ask:wor4:1", kind="ask", sender="ses_asker", to="role:desk", passed_to="ses_desk", passed_seq=1
        )
        run = desk.start_run(
            "ses_desk",
            [mid],
            run_id="DK-20261216-000101",
            engine="opencode",
            requested_model="openai/gpt-6-sol",
            env=_env("ses_desk"),
            catalog=_CATALOG,
            now=300.0,
        )
        w_sid = run["desk_session"]
        draft_path = _write_draft(tmp_path, "wor4.yaml", _draft_payload(outcome="decided", root_message_id=mid))
        rc_rule_empty = oc_desk.cmd_rule(
            parser.parse_args(["rule", "--run", "DK-20261216-000101", "--root", f"M-{mid}", "--file", str(draft_path), "--deliver", "answer", "--json"]),
            cfg,
            caller=w_sid,
            ingest=lambda _c: {"ok": True},
            env=_env(w_sid),
            now=305.0,
            desk=desk,
        )
        assert rc_rule_empty == 1
        err_rule = json.loads(capsys.readouterr().out)
        assert err_rule["ok"] is False and err_rule["error"]["code"] == "desk_modes_unreadable"
        assert store.read("SELECT COUNT(*) FROM desk_rulings")[0][0] == 0

        # Invalid --grill passed directly (bypassing argparse) is rejected without writing.
        with pytest.raises(ValueError, match="grill must be one of"):
            oc_desk.cmd_mode(
                argparse.Namespace(program="default", show=False, bar="1,2", grill="invalid", json=True),
                cfg,
                caller="ses_primary",
                env=_env("ses_primary"),
                now_ms=1000,
                desk=desk,
            )
        assert desk.get_modes()["default"] is None

        # (a) Explicit --bar 1,2 --grill auto initializes default on an empty v4 desk_modes table.
        rc_init = oc_desk.cmd_mode(
            parser.parse_args(["mode", "default", "--bar", "1,2", "--grill", "auto", "--json"]),
            cfg,
            caller="ses_primary",
            env=_env("ses_primary"),
            now_ms=1000,
            desk=desk,
        )
        assert rc_init == 0
        out_init = json.loads(capsys.readouterr().out)
        assert out_init == {"scope": "default", "bar": [1, 2], "grill": "auto", "set_by": "ses_primary", "set_at_ms": 1000}
        assert desk.get_modes() == {"default": {"bar": [1, 2], "grill": "auto"}, "programs": {}}

        # Subsequent partial update merges against stored default cleanly (and per-program inherits default grill).
        rc_partial = oc_desk.cmd_mode(
            parser.parse_args(["mode", "default", "--bar", "1,2,3", "--json"]),
            cfg,
            caller="ses_primary",
            env=_env("ses_primary"),
            now_ms=2000,
            desk=desk,
        )
        assert rc_partial == 0
        assert json.loads(capsys.readouterr().out)["grill"] == "auto"
        assert desk.get_modes()["default"] == {"bar": [1, 2, 3], "grill": "auto"}

        rc_prog_partial = oc_desk.cmd_mode(
            parser.parse_args(["mode", "[ap:PROG42]", "--bar", "1", "--json"]),
            cfg,
            caller="ses_primary",
            env=_env("ses_primary"),
            now_ms=3000,
            desk=desk,
        )
        assert rc_prog_partial == 0
        assert json.loads(capsys.readouterr().out) == {
            "scope": "[ap:PROG42]",
            "bar": [1],
            "grill": "auto",
            "set_by": "ses_primary",
            "set_at_ms": 3000,
        }

        # Once default is initialized, cmd_rule commits cleanly.
        rc_rule_ok = oc_desk.cmd_rule(
            parser.parse_args(["rule", "--run", "DK-20261216-000101", "--root", f"M-{mid}", "--file", str(draft_path), "--deliver", "answer", "--json"]),
            cfg,
            caller=w_sid,
            ingest=lambda _c: {"ok": True},
            env=_env(w_sid),
            now=310.0,
            desk=desk,
        )
        assert rc_rule_ok == 0
        out_rule = json.loads(capsys.readouterr().out)
        assert out_rule["outcome"] == "decided" and out_rule["created"] is True
        assert room.desk_ruling(out_rule["ruling"])["data"] is not None
    finally:
        store.close()


def test_desk_run_explain_and_grill_enforce_declarative_r7_neon_policy(tmp_path, monkeypatch, capsys):
    """Desk seats admit Neon declaratively: start_run admits role:desk and refuses role:inbox; explain and grill start Neon writers."""
    store, room, desk, cfg = _open_world(tmp_path)
    try:
        with store.write("state") as tx:
            tx.execute("UPDATE sessions SET row = 'MGR_TOOL.desk' WHERE id = 'ses_desk'")
            tx.execute("UPDATE sessions SET row = 'MGR_TOOL.inbox' WHERE id = 'ses_inbox'")

        mid_ok = _insert_passed_message(
            store, key="notice:r7:ok", kind="notice", sender="ses_asker", to="role:desk", passed_to="ses_desk", passed_seq=1
        )
        mid_bg = _insert_passed_message(
            store, key="ask:r7:bg", kind="ask", sender="ses_asker", to="role:desk", passed_to="ses_desk", passed_seq=2
        )

        # (a) Desk.start_run with engine='antigravity' and role:desk caller admits Neon and forwards row='MGR_TOOL.desk'.
        dispatched_runs: list[dict[str, Any]] = []

        def _fake_dispatch_two_tx(**kwargs: Any) -> dict[str, Any]:
            dispatched_runs.append(kwargs)
            return {"session": "agy-desk-run-1", "message_id": 901, "ring_id": 902, "deduped": False}

        monkeypatch.setattr(oc_seat, "dispatch_two_tx", _fake_dispatch_two_tx)
        started = desk.start_run(
            "ses_desk",
            [mid_ok],
            run_id="DK-20261216-000501",
            engine="antigravity",
            socket="[ap:DGIFE2]",
            requested_model="antigravity/gemini-4-neon",
            variant="xhigh",
            agent="quick-neon-xhigh",
            env=_env("ses_desk"),
            catalog=_CATALOG,
            now=300.0,
        )
        assert started["status"] == "started"
        assert started["desk_session"] == "agy-desk-run-1"
        assert len(dispatched_runs) == 1
        assert dispatched_runs[0]["engine"] == "antigravity"
        assert dispatched_runs[0]["row"] == "MGR_TOOL.desk"

        # (b) Desk.start_run with engine='antigravity' and role:inbox caller refuses neon_forbidden_for_background BEFORE dispatch_two_tx.
        with pytest.raises(StateRefused) as exc_inbox:
            desk.start_run(
                "ses_inbox",
                [mid_bg],
                run_id="DK-20261216-000502",
                engine="antigravity",
                socket="[ap:DGIFE2]",
                requested_model="antigravity/gemini-4-neon",
                variant="xhigh",
                agent="quick-neon-xhigh",
                env=_env("ses_inbox"),
                catalog=_CATALOG,
                now=305.0,
            )
        assert exc_inbox.value.code == "neon_forbidden_for_background"
        assert len(dispatched_runs) == 1

        # Restore real dispatch_two_tx for OpenCode setup of a ruling and open run for (c) and (d).
        monkeypatch.undo()
        _patch_opencode_sessions(monkeypatch, "ses_r7_setup")
        run = desk.start_run(
            "ses_desk",
            [mid_ok],
            run_id="DK-20261216-000503",
            engine="opencode",
            requested_model="openai/gpt-6-sol",
            env=_env("ses_desk"),
            catalog=_CATALOG,
            now=310.0,
        )
        w_sid = run["desk_session"]
        ruling, _, _ = desk.commit_ruling(
            "DK-20261216-000503",
            mid_ok,
            _draft_payload(outcome="to-dan", title="R7 explain target", root_message_id=mid_ok),
            deliver="recorded",
            caller=w_sid,
            env=_env(w_sid),
            now=315.0,
        )

        # (c) oc_desk.cmd_explain with a Neon writer captures the page and dispatches the Neon writer.
        explain_side_effects = {"captured": 0, "dispatched": 0}
        neon_explain_cfg = {
            **cfg,
            "desk_reports": {**cfg["desk_reports"], "writer": "quick-neon-xhigh"},
        }
        explain_dispatches: list[dict[str, Any]] = []

        def _neon_explain_capture(*_a: Any) -> str:
            explain_side_effects["captured"] += 1
            return "[ap:R7EXP1]"

        def _neon_explain_dispatch(**kw: Any) -> dict[str, Any]:
            explain_side_effects["dispatched"] += 1
            explain_dispatches.append(kw)
            return {"session": "agy-exp-r7", "message_id": 701, "deduped": False}

        rc_exp_neon = oc_desk.cmd_explain(
            argparse.Namespace(rulings=[ruling["id"]], write_report=True, start=False, owed=False, again=False, json=True),
            neon_explain_cfg,
            capture_page=_neon_explain_capture,
            dispatch_fn=_neon_explain_dispatch,
            catalog=_CATALOG,
            env=_env("ses_desk"),
            now=320.0,
            desk=desk,
        )
        assert rc_exp_neon == 0, capsys.readouterr()
        exp_payload = json.loads(capsys.readouterr().out)
        assert exp_payload["results"][0]["session"] == "agy-exp-r7"
        assert explain_side_effects == {"captured": 1, "dispatched": 1}
        assert len(explain_dispatches) == 1
        assert explain_dispatches[0]["engine"] == "antigravity"
        assert explain_dispatches[0]["row"] == "MGR_TOOL.desk_report"
        assert explain_dispatches[0]["agent"] == "quick-neon-xhigh"
        assert room.desk_ruling(ruling["id"])["data"]["report_ap"] == "[ap:R7EXP1]"

        # OpenCode explain passes row='MGR_TOOL.desk_report' to dispatch_fn.
        explain_dispatches = []
        rc_exp_ok = oc_desk.cmd_explain(
            argparse.Namespace(rulings=[ruling["id"]], write_report=True, start=False, owed=False, again=False, json=True),
            cfg,
            capture_page=lambda *_a: "[ap:R7EXP1]",
            dispatch_fn=lambda **kw: (explain_dispatches.append(kw), {"session": "ses_exp_ok", "message_id": 701, "deduped": False})[1],
            engine="opencode",
            catalog=_CATALOG,
            env=_env("ses_desk"),
            now=321.0,
            desk=desk,
        )
        assert rc_exp_ok == 0
        capsys.readouterr()
        assert len(explain_dispatches) == 1
        assert explain_dispatches[0]["row"] == "MGR_TOOL.desk_report"

        # (d) OpenCode grill passes row='MGR_TOOL.desk' to dispatch_fn and starts the proxy session cleanly.
        round_file = tmp_path / "r7-round-1.yaml"
        round_file.write_text(
            yaml.safe_dump(
                {
                    "round": 1,
                    "bar": [1, 2],
                    "program": "[ap:PRGOPN]",
                    "context": "Check R7 grill policy.",
                    "questions": [{"n": 1, "q": "Does the grill start?", "recommended": "Yes"}],
                },
                sort_keys=False,
            ),
            encoding="utf-8",
        )
        grill_dispatches: list[dict[str, Any]] = []

        def _spy_grill_dispatch(**kw: Any) -> dict[str, Any]:
            grill_dispatches.append(kw)
            return oc_seat.dispatch_two_tx(**kw)

        rc_grill_ok = oc_desk.cmd_ask_proxy(
            argparse.Namespace(run="DK-20261216-000503", round_file=str(round_file), collect=False, round=None, proxy_session=None, json=True),
            cfg,
            caller=w_sid,
            dispatch_fn=_spy_grill_dispatch,
            engine="opencode",
            catalog=_CATALOG,
            env=_env(w_sid),
            now=326.0,
            desk=desk,
        )
        assert rc_grill_ok == 0
        capsys.readouterr()
        assert len(grill_dispatches) == 1
        assert grill_dispatches[0]["row"] == "MGR_TOOL.desk"

        # (e) oc_desk.cmd_ask_proxy with a Neon proxy dispatches the Neon proxy on the Desk row.
        mid_ok2 = _insert_passed_message(
            store, key="notice:r7:ok2", kind="notice", sender="ses_asker", to="role:desk", passed_to="ses_desk", passed_seq=3
        )
        run2 = desk.start_run(
            "ses_desk",
            [mid_ok2],
            run_id="DK-20261216-000504",
            engine="opencode",
            requested_model="openai/gpt-6-sol",
            env=_env("ses_desk"),
            catalog=_CATALOG,
            now=326.5,
        )
        w_sid2 = run2["desk_session"]
        neon_round_file = tmp_path / "r7-round-neon-1.yaml"
        neon_round_file.write_text(
            yaml.safe_dump(
                {
                    "round": 1,
                    "bar": [1, 2],
                    "program": "[ap:PRGOPN]",
                    "context": "Check Neon grill policy.",
                    "questions": [{"n": 1, "q": "Does Neon grill run?", "recommended": "Yes"}],
                },
                sort_keys=False,
            ),
            encoding="utf-8",
        )
        neon_grill_cfg = {
            **cfg,
            "seats": {
                **cfg["seats"],
                "proxy": {"agent": "quick-neon-xhigh", "model": "antigravity/gemini-4-neon", "effort": "xhigh", "context_target": 0.6},
            },
        }
        neon_grill_dispatches: list[dict[str, Any]] = []

        def _fake_neon_grill_dispatch(**kw: Any) -> dict[str, Any]:
            neon_grill_dispatches.append(kw)
            with store.write("state") as tx:
                tx.execute(
                    """INSERT INTO sessions
                       (id, engine, role, row, program, program_kind, seat, holds_seat, close_on_done, covered_seq, started_at)
                       VALUES ('agy-grill-r7', 'antigravity', 'desk-grill', 'MGR_TOOL.desk', NULL, 'freestanding', NULL, 0, 0, 0, 100.0)"""
                )
            return {"session": "agy-grill-r7", "message_id": 702}

        rc_grill_neon = oc_desk.cmd_ask_proxy(
            argparse.Namespace(run="DK-20261216-000504", round_file=str(neon_round_file), collect=False, round=None, proxy_session=None, json=True),
            neon_grill_cfg,
            caller=w_sid2,
            dispatch_fn=_fake_neon_grill_dispatch,
            catalog=_CATALOG,
            env=_env(w_sid2),
            now=327.0,
            desk=desk,
        )
        assert rc_grill_neon == 0, capsys.readouterr()
        grill_out = json.loads(capsys.readouterr().out)
        assert grill_out["proxy_session"] == "agy-grill-r7"
        assert len(neon_grill_dispatches) == 1
        assert neon_grill_dispatches[0]["engine"] == "antigravity"
        assert neon_grill_dispatches[0]["row"] == "MGR_TOOL.desk"
        assert neon_grill_dispatches[0]["agent"] == "quick-neon-xhigh"
    finally:
        store.close()


# =====================================================================
# Locked [ap:M1BO23] rev 2 (Desk program ownership from sessions.program)
# =====================================================================


def test_desk_program_ownership_relayed_conductor_ask(tmp_path, monkeypatch, capsys):
    """[ap:M1BO23] rev 2 test 1: relayed Conductor ask resolves [ap:PRGOPN] across dry-run, live cmd_run, and cmd_rule."""
    store, room, desk, cfg = _open_world(tmp_path)
    try:
        _patch_opencode_sessions(monkeypatch, "ses_prog_own")
        desk.set_mode("default", bar=[1, 2], grill_mode="auto", caller="ses_primary", env=_env("ses_primary"), now_ms=1000)
        desk.set_mode("[ap:PRGOPN]", bar=[1], grill_mode="required", caller="ses_primary", env=_env("ses_primary"), now_ms=1001)

        ask_id = _insert_passed_message(
            store,
            key="ask:prog-own:relayed",
            kind="ask",
            sender="ses_prog_open",
            to="role:inbox",
            passed_to="ses_inbox",
            passed_seq=1,
            body="Need Desk ruling for [ap:PRGOPN].",
        )
        rel = desk.record_inbox_relay(
            "role:desk",
            [ask_id],
            key="k-prog-own-1",
            caller="ses_inbox",
            env=_env("ses_inbox"),
            now=200.0,
        )
        rel_mid = rel["relay_message_id"]
        with store.write("state") as tx:
            tx.execute(
                "UPDATE messages SET state='passed', passed_to='ses_desk', passed_seq=1, passed_at=205.0 WHERE id=?",
                (rel_mid,),
            )

        parser = oc_desk.build_parser()

        dry_programs: list[list[str]] = []
        rc_dry = oc_desk.cmd_run(
            parser.parse_args(["run", "--from-messages", f"M-{rel_mid}", "--dry-run", "--json"]),
            cfg,
            caller="ses_desk",
            read_desk_page=lambda _h: "Desk standing instructions.",
            conversation=lambda _c, progs: (dry_programs.append(list(progs)), "")[1],
            env=_env("ses_desk"),
            desk=desk,
        )
        assert rc_dry == 0, capsys.readouterr()
        dry = json.loads(capsys.readouterr().out)
        assert dry["items"][0]["program"] == "[ap:PRGOPN]"
        assert "Program: [ap:PRGOPN]" in dry["message"]
        assert "Bar: 1 · Grill Me: required" in dry["message"]
        assert dry_programs == [["[ap:PRGOPN]"]]

        live_programs: list[list[str]] = []
        rc_run = oc_desk.cmd_run(
            parser.parse_args(
                ["run", "--from-messages", f"M-{rel_mid}", "--run-id", "DK-20261222-000101", "--json"]
            ),
            cfg,
            caller="ses_desk",
            read_desk_page=lambda _h: "Desk standing instructions.",
            conversation=lambda _c, progs: (live_programs.append(list(progs)), "")[1],
            engine="opencode",
            catalog=_CATALOG,
            env=_env("ses_desk"),
            now=300.0,
            desk=desk,
        )
        assert rc_run == 0, capsys.readouterr()
        run_out = json.loads(capsys.readouterr().out)
        assert live_programs == [["[ap:PRGOPN]"]]
        m1_body = room.message(run_out["m1_message_id"])["data"]["body"]
        assert "Program: [ap:PRGOPN]" in m1_body
        assert "Bar: 1 · Grill Me: required" in m1_body

        draft_doc = _draft_payload(outcome="decided", program=None, root_message_id=ask_id)
        assert "program" not in draft_doc and "program_ap" not in draft_doc
        draft_path = _write_draft(tmp_path, "relayed-no-program.yaml", draft_doc)
        w_sid = run_out["desk_session"]
        rc_rule = oc_desk.cmd_rule(
            parser.parse_args(
                [
                    "rule",
                    "--run",
                    "DK-20261222-000101",
                    "--root",
                    f"M-{ask_id}",
                    "--file",
                    str(draft_path),
                    "--deliver",
                    "to-program",
                    "--json",
                ]
            ),
            cfg,
            caller=w_sid,
            ingest=lambda _c: {"ok": True},
            env=_env(w_sid),
            now=310.0,
            desk=desk,
        )
        assert rc_rule == 0, capsys.readouterr()
        rule_out = json.loads(capsys.readouterr().out)
        assert rule_out["created"] is True
        assert rule_out["deliver"] == "to-program"

        stored = room.desk_ruling(rule_out["ruling"])["data"]
        assert stored["bar"] == [1]
        assert stored["grill"]["mode"] == "required"
        assert stored["item"]["program"] == "[ap:PRGOPN]"
        row_prog = store.read(
            "SELECT program_ap FROM desk_rulings WHERE ruling_id = ?",
            (rule_out["ruling"],),
        )[0]["program_ap"]
        assert row_prog == "[ap:PRGOPN]"
        sent = room.message(rule_out["message_id"])["data"]
        assert sent["to"] == "program:[ap:PRGOPN]"
    finally:
        store.close()


def test_desk_program_ownership_unseated_stopped_program_session(tmp_path, capsys):
    """[ap:M1BO23] rev 2 test 2 ([ap:KXIBFV] lock correction): unseated stopped session still resolves its program."""
    store, _room, desk, cfg = _open_world(tmp_path)
    try:
        desk.set_mode("default", bar=[1, 2], grill_mode="auto", caller="ses_primary", env=_env("ses_primary"), now_ms=1000)
        desk.set_mode("[ap:PRGOPN]", bar=[1], grill_mode="required", caller="ses_primary", env=_env("ses_primary"), now_ms=1001)

        with store.write("state") as tx:
            tx.execute(
                """INSERT INTO sessions
                   (id, engine, role, program, program_kind, seat, holds_seat, live_state, close_on_done, covered_seq, started_at)
                   VALUES ('ses_prog_stopped', 'opencode', 'worker', '[ap:PRGOPN]', 'program', NULL, 0, 'stopped', 0, 0, 100.0)"""
            )

        mid = _insert_passed_message(
            store,
            key="ask:prog-own:stopped",
            kind="ask",
            sender="ses_prog_stopped",
            to="role:desk",
            passed_to="ses_desk",
            passed_seq=1,
        )
        parser = oc_desk.build_parser()
        seen_programs: list[list[str]] = []
        rc = oc_desk.cmd_run(
            parser.parse_args(["run", "--from-messages", f"M-{mid}", "--dry-run", "--json"]),
            cfg,
            caller="ses_desk",
            read_desk_page=lambda _h: "Desk standing instructions.",
            conversation=lambda _c, progs: (seen_programs.append(list(progs)), "")[1],
            env=_env("ses_desk"),
            desk=desk,
        )
        assert rc == 0, capsys.readouterr()
        dry = json.loads(capsys.readouterr().out)
        assert dry["items"][0]["program"] == "[ap:PRGOPN]"
        assert "Program: [ap:PRGOPN]" in dry["message"]
        assert "Bar: 1 · Grill Me: required" in dry["message"]
        assert seen_programs == [["[ap:PRGOPN]"]]
    finally:
        store.close()


def test_desk_program_ownership_freestanding_and_job_senders(tmp_path, capsys):
    """[ap:M1BO23] rev 2 test 3: freestanding session and job: sender resolve to None / default mode / empty feed."""
    store, _room, desk, cfg = _open_world(tmp_path)
    try:
        desk.set_mode("default", bar=[1, 2], grill_mode="auto", caller="ses_primary", env=_env("ses_primary"), now_ms=1000)
        desk.set_mode("[ap:PRGOPN]", bar=[1], grill_mode="required", caller="ses_primary", env=_env("ses_primary"), now_ms=1001)

        m_free = _insert_passed_message(
            store,
            key="ask:prog-own:free",
            kind="ask",
            sender="ses_primary",
            to="role:desk",
            passed_to="ses_desk",
            passed_seq=1,
        )
        m_job = _insert_passed_message(
            store,
            key="notice:prog-own:job",
            kind="notice",
            sender="job:oc-tripwire",
            to="role:desk",
            passed_to="ses_desk",
            passed_seq=2,
        )
        parser = oc_desk.build_parser()
        for mid in (m_free, m_job):
            seen_programs: list[list[str]] = []
            rc = oc_desk.cmd_run(
                parser.parse_args(["run", "--from-messages", f"M-{mid}", "--dry-run", "--json"]),
                cfg,
                caller="ses_desk",
                read_desk_page=lambda _h: "Desk standing instructions.",
                conversation=lambda _c, progs: (seen_programs.append(list(progs)), "")[1],
                env=_env("ses_desk"),
                desk=desk,
            )
            assert rc == 0, capsys.readouterr()
            dry = json.loads(capsys.readouterr().out)
            assert dry["items"][0]["program"] is None
            assert "Program: none" in dry["message"]
            assert "Bar: 1,2 · Grill Me: auto" in dry["message"]
            assert seen_programs == [[]]
    finally:
        store.close()


def test_desk_program_ownership_multi_item_batch_dedupe(tmp_path, monkeypatch, capsys):
    """[ap:M1BO23] rev 2 test 4: two relayed asks from [ap:PRGOPN] pass ['[ap:PRGOPN]'] once in dry-run and live cmd_run."""
    store, _room, desk, cfg = _open_world(tmp_path)
    try:
        _patch_opencode_sessions(monkeypatch, "ses_prog_dedupe")
        desk.set_mode("default", bar=[1, 2], grill_mode="auto", caller="ses_primary", env=_env("ses_primary"), now_ms=1000)
        desk.set_mode("[ap:PRGOPN]", bar=[1], grill_mode="required", caller="ses_primary", env=_env("ses_primary"), now_ms=1001)

        a1 = _insert_passed_message(
            store, key="ask:prog-own:d1", kind="ask", sender="ses_prog_open", to="role:inbox", passed_to="ses_inbox", passed_seq=1
        )
        a2 = _insert_passed_message(
            store, key="ask:prog-own:d2", kind="ask", sender="ses_prog_open", to="role:inbox", passed_to="ses_inbox", passed_seq=2
        )
        rel = desk.record_inbox_relay(
            "role:desk",
            [a1, a2],
            key="k-prog-own-dedupe",
            caller="ses_inbox",
            env=_env("ses_inbox"),
            now=200.0,
        )
        rel_mid = rel["relay_message_id"]
        with store.write("state") as tx:
            tx.execute(
                "UPDATE messages SET state='passed', passed_to='ses_desk', passed_seq=1, passed_at=205.0 WHERE id=?",
                (rel_mid,),
            )

        parser = oc_desk.build_parser()

        dry_programs: list[list[str]] = []
        rc_dry = oc_desk.cmd_run(
            parser.parse_args(["run", "--from-messages", f"M-{rel_mid}", "--dry-run", "--json"]),
            cfg,
            caller="ses_desk",
            read_desk_page=lambda _h: "Desk standing instructions.",
            conversation=lambda _c, progs: (dry_programs.append(list(progs)), "")[1],
            env=_env("ses_desk"),
            desk=desk,
        )
        assert rc_dry == 0, capsys.readouterr()
        dry = json.loads(capsys.readouterr().out)
        assert [it["program"] for it in dry["items"]] == ["[ap:PRGOPN]", "[ap:PRGOPN]"]
        assert dry_programs == [["[ap:PRGOPN]"]]

        live_programs: list[list[str]] = []
        rc_run = oc_desk.cmd_run(
            parser.parse_args(
                ["run", "--from-messages", f"M-{rel_mid}", "--run-id", "DK-20261222-000102", "--json"]
            ),
            cfg,
            caller="ses_desk",
            read_desk_page=lambda _h: "Desk standing instructions.",
            conversation=lambda _c, progs: (live_programs.append(list(progs)), "")[1],
            engine="opencode",
            catalog=_CATALOG,
            env=_env("ses_desk"),
            now=300.0,
            desk=desk,
        )
        assert rc_run == 0, capsys.readouterr()
        capsys.readouterr()
        assert live_programs == [["[ap:PRGOPN]"]]
    finally:
        store.close()


def test_desk_program_ownership_explicit_draft_program_override(tmp_path, monkeypatch, capsys):
    """[ap:M1BO23] rev 2 test 5: explicit draft program: still overrides freestanding sender in cmd_rule."""
    store, room, desk, cfg = _open_world(tmp_path)
    try:
        _patch_opencode_sessions(monkeypatch, "ses_prog_override")
        desk.set_mode("default", bar=[1, 2], grill_mode="auto", caller="ses_primary", env=_env("ses_primary"), now_ms=1000)
        desk.set_mode("[ap:PRGOPN]", bar=[1], grill_mode="required", caller="ses_primary", env=_env("ses_primary"), now_ms=1001)

        mid = _insert_passed_message(
            store,
            key="ask:prog-own:override",
            kind="ask",
            sender="ses_asker",
            to="role:desk",
            passed_to="ses_desk",
            passed_seq=1,
        )
        run = desk.start_run(
            "ses_desk",
            [mid],
            run_id="DK-20261222-000103",
            engine="opencode",
            requested_model="openai/gpt-6-sol",
            env=_env("ses_desk"),
            catalog=_CATALOG,
            now=300.0,
        )
        w_sid = run["desk_session"]
        draft_path = _write_draft(
            tmp_path,
            "override-program.yaml",
            _draft_payload(outcome="decided", program="[ap:PRGOPN]", root_message_id=mid),
        )
        parser = oc_desk.build_parser()
        rc = oc_desk.cmd_rule(
            parser.parse_args(
                [
                    "rule",
                    "--run",
                    "DK-20261222-000103",
                    "--root",
                    f"M-{mid}",
                    "--file",
                    str(draft_path),
                    "--deliver",
                    "to-program",
                    "--json",
                ]
            ),
            cfg,
            caller=w_sid,
            ingest=lambda _c: {"ok": True},
            env=_env(w_sid),
            now=310.0,
            desk=desk,
        )
        assert rc == 0, capsys.readouterr()
        out = json.loads(capsys.readouterr().out)
        assert out["created"] is True
        assert out["deliver"] == "to-program"
        stored = room.desk_ruling(out["ruling"])["data"]
        assert stored["bar"] == [1]
        assert stored["grill"]["mode"] == "required"
        assert stored["item"]["program"] == "[ap:PRGOPN]"
        row_prog = store.read(
            "SELECT program_ap FROM desk_rulings WHERE ruling_id = ?",
            (out["ruling"],),
        )[0]["program_ap"]
        assert row_prog == "[ap:PRGOPN]"
        sent = room.message(out["message_id"])["data"]
        assert sent["to"] == "program:[ap:PRGOPN]"
    finally:
        store.close()
