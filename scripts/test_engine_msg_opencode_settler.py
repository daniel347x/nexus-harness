"""Targeted tests for Unit 4 4b U4-P4 OpenCode settler (`engine.msg.worker.settle_one`)."""
from __future__ import annotations

from pathlib import Path
from typing import Any

from engine.msg.worker import settle_one
from engine.state import messages as state_messages
from engine.state import schema as state_schema
from engine.store import Store


def _setup_marked_opencode_claim(tmp_path: Path) -> tuple[Store, int, str]:
    store = Store.open(tmp_path / "engine.sqlite3", create=True)
    state_schema.ensure(store)
    native_id = "msg_000000000100ExactMatch1234"
    with store.write("state") as tx:
        tx.execute(
            """INSERT INTO sessions (
                id, engine, program, socket, parent, role,
                model, requested_model, requested_ladder, requested_rung,
                generation, pid, pid_start, boot_id, binding_sha256, spool, read_offset,
                seat, seat_number, holds_seat, seat_input,
                covered_seq, stop_kind, stopped_at,
                context_tokens, context_window, context_at,
                started_at, started_by_job, close_requested_at, close_requested_by,
                engine_session_id, program_kind, transcript_path, run_dir, run_scope,
                drained_generation, close_on_done, label, excluded_families, prompt_source
            ) VALUES (
                'ses_oc_settle', 'opencode', NULL, NULL, NULL, 'worker',
                NULL, 'openai/gpt-6-sol', NULL, NULL,
                NULL, NULL, NULL, NULL, NULL, NULL, NULL,
                NULL, NULL, 0, NULL,
                0, NULL, NULL,
                NULL, NULL, NULL,
                1000.0, NULL, NULL, NULL,
                NULL, 'freestanding', NULL, NULL, NULL,
                NULL, 0, NULL, NULL, NULL
            )"""
        )
        msg, _ = state_messages.insert_message(
            tx,
            key="k-settle-1",
            kind="steer",
            sender="engine",
            to="ses_oc_settle",
            body="check inbox",
            delivery="steer",
            wake="now",
            now=1000.0,
        )
        mid = int(msg["id"])
        tx.execute(
            """UPDATE messages
                  SET state = 'passing',
                      passed_to = 'ses_oc_settle',
                      native_id = ?,
                      claims = 1,
                      claim_pid = 8888,
                      claim_start = 123456,
                      claim_boot = 'boot-dead-1',
                      marked_at = 1005.0
                WHERE id = ?""",
            (native_id, mid),
        )
    return store, mid, native_id


def test_exact_inbox_match_passed(tmp_path: Path) -> None:
    store, mid, native_id = _setup_marked_opencode_claim(tmp_path)
    try:
        # Must NOT settle while claim witness reads alive or not known.
        for pstate in ("alive", "not known"):
            skipped = settle_one(
                store,
                mid,
                opencode_inbox=lambda _sid: [{"id": native_id}],
                read_proc=lambda *_, s=pstate: s,
            )
            assert skipped["settled"] is False
            assert skipped["outcome"] == "claim_not_gone"

        res = settle_one(
            store,
            mid,
            opencode_inbox=lambda _sid: [{"id": "msg_other"}, {"id": native_id, "text": "check inbox"}],
            read_proc=lambda *_: "gone",
            clock=lambda: 1020.0,
        )
        assert res["settled"] is True
        assert res["outcome"] == "passed"
        assert res["passed_seq"] == 1
        row = store.read("SELECT state, passed_at, passed_seq FROM messages WHERE id = ?", (mid,))[0]
        assert row["state"] == "passed"
        assert row["passed_at"] == 1020.0
        assert row["passed_seq"] == 1
    finally:
        store.close()


def test_no_match_not_known(tmp_path: Path) -> None:
    store, mid, _native_id = _setup_marked_opencode_claim(tmp_path)
    try:
        # Even matching body text without exact native_id MUST become 'not known' (zero heuristic match).
        res = settle_one(
            store,
            mid,
            opencode_inbox=lambda _sid: [{"id": "msg_different_id", "text": "check inbox"}],
            read_proc=lambda *_: "gone",
            clock=lambda: 1030.0,
        )
        assert res["settled"] is True
        assert res["outcome"] == "not known"
        row = store.read("SELECT state FROM messages WHERE id = ?", (mid,))[0]
        assert row["state"] == "not known"
        notices = store.read(
            "SELECT kind, sender, \"to\", key FROM messages WHERE kind = 'notice' AND key = ?",
            (f"not-known:{mid}:1",),
        )
        assert len(notices) == 1
        assert notices[0]["sender"] == "engine"
        assert notices[0]["to"] == "role:primary"
    finally:
        store.close()


def test_two_settlers_one_record(tmp_path: Path) -> None:
    store, mid, native_id = _setup_marked_opencode_claim(tmp_path)
    try:
        # Simulate settler 1 completing while settler 2 is reading the inbox.
        settler1_result: list[dict[str, Any]] = []

        def _racy_inbox(_sid: str) -> list[dict[str, Any]]:
            if not settler1_result:
                settler1_result.append(
                    settle_one(
                        store,
                        mid,
                        opencode_inbox=lambda _s: [{"id": native_id}],
                        read_proc=lambda *_: "gone",
                        clock=lambda: 1040.0,
                    )
                )
            return []  # Settler 2 sees no match after settler 1 already settled passed!

        res2 = settle_one(
            store,
            mid,
            opencode_inbox=_racy_inbox,
            read_proc=lambda *_: "gone",
            clock=lambda: 1041.0,
        )
        assert settler1_result[0]["settled"] is True
        assert settler1_result[0]["outcome"] == "passed"
        assert res2["settled"] is False
        assert res2["outcome"] == "already_settled"

        row = store.read("SELECT state, passed_seq FROM messages WHERE id = ?", (mid,))[0]
        assert row["state"] == "passed"
        assert row["passed_seq"] == 1
        # Zero spurious not-known notices written by the losing second settler.
        notices = store.read("SELECT id FROM messages WHERE kind = 'notice'")
        assert notices == []
    finally:
        store.close()
