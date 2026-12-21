"""Unit 6 6i (R12, R14, R15): owning-act queue/hold atomicity, pre-write validation, unset fields, and R14 ladder uniqueness."""
from __future__ import annotations

import argparse
from pathlib import Path
import sys

import pytest

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

from engine.alloc.store import Allocator  # noqa: E402
from engine.room import Room  # noqa: E402
from engine.state import StateRefused, schema as state_schema  # noqa: E402
from engine.store import Store  # noqa: E402
import oc_allocator_queue as queue  # noqa: E402


def _setup_store() -> Store:
    store = Store.memory()
    state_schema.ensure(store)
    # [ap:40QKKD] rev 5 §2.2: Room.session/Room.program reads purges by PK.
    from engine.purge import schema as purge_schema
    purge_schema.ensure(store)
    Allocator(store)
    with store.write("state") as tx:
        for pid in ("[ap:QACT01]", "[ap:QACT02]"):
            tx.execute(
                """
                INSERT INTO programs (id, kind, title, lifecycle, excluded_families)
                VALUES (?, 'full', ?, 'open', '[]')
                """,
                (pid, f"Program {pid}"),
            )
        for sid, prog, role, seat in (
            ("ses_primary", None, "manager", "role:primary"),
            ("ses_cond_1", "[ap:QACT01]", "conductor", "program:[ap:QACT01]"),
            ("ses_cond_2", "[ap:QACT02]", "conductor", "program:[ap:QACT02]"),
        ):
            tx.execute(
                """
                INSERT INTO sessions
                    (id, engine, program, role, seat, holds_seat, generation, covered_seq, close_on_done)
                VALUES (?, 'opencode', ?, ?, ?, 1, 1, 0, 0)
                """,
                (sid, prog, role, seat),
            )
    return store


def test_queue_effect_commits_with_its_act_or_not_at_all():
    """R12: an owning resume act and Allocator.release_on_resume commit atomically or roll back together."""
    store = _setup_store()
    try:
        alloc = Allocator(store)
        env = {"OPENCODE_SESSION_ID": "ses_primary"}
        alloc.create_queue_entry(
            row={"queue_key": "[ap:QACT01]", "program": "[ap:QACT01]", "class": "important", "care": "strict"},
            env=env,
        )
        alloc.create_hold(
            row={
                "hold_id": "h-res-atom",
                "queue_key": "[ap:QACT01]",
                "program": "[ap:QACT01]",
                "release_kind": "resume",
                "reason_text": "paused until resume",
            },
            env=env,
        )

        # Single-module write refuses missing_store_module with zero changes.
        with pytest.raises(StateRefused) as err:
            with store.write("alloc") as tx:
                Allocator.release_on_resume(tx, "[ap:QACT01]", "ses_primary", now=1000.0)
        assert err.value.code == "missing_store_module"
        assert store.read("SELECT state FROM alloc_holds WHERE hold_id='h-res-atom'")[0]["state"] == "active"

        # Failure inside the owning ('alloc', 'state') transaction rolls back BOTH state and alloc writes.
        with pytest.raises(RuntimeError, match="boom"):
            with store.write(("alloc", "state")) as tx:
                tx.execute("UPDATE sessions SET generation = generation + 1 WHERE id = 'ses_cond_1'")
                res = Allocator.release_on_resume(tx, "[ap:QACT01]", "ses_primary", now=1000.0)
                assert res == {"program": "[ap:QACT01]", "released_holds": ["h-res-atom"], "changed": True}
                raise RuntimeError("boom")
        assert store.read("SELECT generation FROM sessions WHERE id='ses_cond_1'")[0]["generation"] == 1
        assert dict(store.read("SELECT state, released_at FROM alloc_holds WHERE hold_id='h-res-atom'")[0]) == {
            "state": "active",
            "released_at": None,
        }

        # Succeeding ('alloc', 'state') transaction commits BOTH state and alloc writes atomically.
        with store.write(("alloc", "state")) as tx:
            tx.execute("UPDATE sessions SET generation = generation + 1 WHERE id = 'ses_cond_1'")
            committed = Allocator.release_on_resume(tx, "[ap:QACT01]", "ses_primary", now=2000.0)
        assert committed == {"program": "[ap:QACT01]", "released_holds": ["h-res-atom"], "changed": True}
        assert store.read("SELECT generation FROM sessions WHERE id='ses_cond_1'")[0]["generation"] == 2
        hold_row = dict(store.read(
            "SELECT state, released_at, released_by, version, updated_at, updated_by FROM alloc_holds WHERE hold_id='h-res-atom'"
        )[0])
        assert hold_row == {
            "state": "released",
            "released_at": 2000.0,
            "released_by": "ses_primary",
            "version": 2,
            "updated_at": 2000.0,
            "updated_by": "ses_primary",
        }
    finally:
        store.close()


def test_invalid_queue_argument_refused_before_first_write():
    """R12: invalid --queue-* arguments refuse loudly in validate_queue_args before any store write runs."""
    store = _setup_store()
    try:
        ap = argparse.ArgumentParser()
        queue.queue_flags(ap, keep=True)

        wrote = False

        def guarded_owning_act(argv: list[str]) -> dict:
            nonlocal wrote
            args = ap.parse_args(argv)
            validated = queue.validate_queue_args(args)
            with store.write(("alloc", "state")) as tx:
                wrote = True
                tx.execute("UPDATE programs SET title = 'changed' WHERE id = '[ap:QACT01]'")
            return validated

        for bad_argv, expected_flag in (
            (["--queue-class", "ordinary"], "--queue-class"),
            (["--queue-class", "urgent"], "--queue-class"),
            (["--queue-care", "high"], "--queue-care"),
            (["--queue-note", "  "], "--queue-note"),
            (["--queue-hold", ""], "--queue-hold"),
        ):
            with pytest.raises(ValueError, match=expected_flag):
                guarded_owning_act(bad_argv)
            assert wrote is False
            assert store.read("SELECT title FROM programs WHERE id='[ap:QACT01]'")[0]["title"] == "Program [ap:QACT01]"
            assert store.read("SELECT * FROM alloc_queue") == []

        # Non-boolean keep_hold also refuses before first write.
        with pytest.raises(ValueError, match="--keep-hold"):
            queue.validate_queue_args(argparse.Namespace(keep_hold="yes"))
        assert wrote is False
    finally:
        store.close()


def test_demand_share_lines_fixed_unset_read_not_recorded():
    """R15: omitted demand_lines, share, and lines_fixed remain NULL in SQLite and None in Room (zero defaults)."""
    store = _setup_store()
    try:
        alloc = Allocator(store)
        env = {"OPENCODE_SESSION_ID": "ses_primary"}
        alloc.create_queue_entry(
            row={"queue_key": "[ap:QACT01]", "program": "[ap:QACT01]", "class": "important", "care": "flexible"},
            env=env,
        )
        raw = dict(store.read(
            "SELECT demand_lines, share, lines_fixed FROM alloc_queue WHERE queue_key='[ap:QACT01]'"
        )[0])
        assert raw == {"demand_lines": None, "share": None, "lines_fixed": None}

        room = Room.over(store)
        ans = room.allocator_queue(program="[ap:QACT01]")
        assert ans["ok"] is True and len(ans["items"]) == 1
        item = ans["items"][0]
        assert item["demand_lines"] is None
        assert item["share"] is None
        assert item["lines_fixed"] is None
    finally:
        store.close()


def test_second_program_ladder_for_same_role_refused():
    """R14: a second scope_kind='program' ladder for the same program and role refuses ladder_role_taken."""
    store = _setup_store()
    try:
        alloc = Allocator(store)
        env = {"OPENCODE_SESSION_ID": "ses_primary"}
        alloc.create_ladder(
            row={
                "ladder_id": "prog-qact1-helpers",
                "scope_kind": "program",
                "scope_key": "[ap:QACT01]",
                "ladder_name": "helpers",
                "roles_json": ["helper", "worker"],
                "enabled": 1,
                "pinned": 0,
            },
            rungs=[{"tier": "preferred", "ordinal": 0, "agent": "quick-haiku55-high"}],
            env=env,
        )

        # Same program + overlapping role (even with different case/punctuation) refuses ladder_role_taken.
        with pytest.raises(StateRefused) as err:
            alloc.create_ladder(
                row={
                    "ladder_id": "prog-qact1-helpers-2",
                    "scope_kind": "program",
                    "scope_key": "[ap:QACT01]",
                    "ladder_name": "helpers_alt",
                    "roles_json": ["Helper"],
                    "enabled": 1,
                    "pinned": 0,
                },
                rungs=[{"tier": "preferred", "ordinal": 0, "agent": "quick-opus55-high"}],
                env=env,
            )
        assert err.value.code == "ladder_role_taken"
        assert store.read("SELECT ladder_id FROM alloc_ladders WHERE ladder_id='prog-qact1-helpers-2'") == []

        # Different role on the same program succeeds, and same role on a different program succeeds.
        alloc.create_ladder(
            row={
                "ladder_id": "prog-qact1-prose",
                "scope_kind": "program",
                "scope_key": "[ap:QACT01]",
                "ladder_name": "prose",
                "roles_json": ["prose_writer"],
                "enabled": 1,
                "pinned": 0,
            },
            env=env,
        )
        alloc.create_ladder(
            row={
                "ladder_id": "prog-qact2-helpers",
                "scope_kind": "program",
                "scope_key": "[ap:QACT02]",
                "ladder_name": "helpers",
                "roles_json": ["helper"],
                "enabled": 1,
                "pinned": 0,
            },
            env=env,
        )
        assert len(store.read("SELECT ladder_id FROM alloc_ladders")) == 3
    finally:
        store.close()


def test_lines_fixed_refuses_lines_change_unless_primary():
    """R15 (c) / CQ-3: alloc_queue.lines_fixed refuses non-primary lines changes while allowing omitted/same lines and primary."""
    store = _setup_store()
    try:
        with store.write("state") as tx:
            tx.execute(
                """
                INSERT INTO sessions
                    (id, engine, program, role, seat, holds_seat, generation, covered_seq, close_on_done)
                VALUES ('ses_alloc', 'opencode', NULL, 'allocator', 'role:allocator', 1, 1, 0, 0)
                """
            )
        alloc = Allocator(store)
        primary_env = {"OPENCODE_SESSION_ID": "ses_primary"}
        alloc_env = {"OPENCODE_SESSION_ID": "ses_alloc"}

        alloc.create_queue_entry(
            row={
                "queue_key": "[ap:QACT01]",
                "program": "[ap:QACT01]",
                "class": "important",
                "care": "strict",
                "lines_fixed": 3,
            },
            env=primary_env,
            now=100.0,
        )
        alloc.commit_directive_and_notify(
            program="[ap:QACT01]",
            expected_version=0,
            verb="run",
            lines=3,
            env=primary_env,
            now=101.0,
        )

        # role:allocator changing lines to 1 -> refused lines_fixed, zero writes.
        with pytest.raises(StateRefused) as err:
            alloc.commit_directive_and_notify(
                program="[ap:QACT01]",
                expected_version=1,
                verb="run",
                lines=1,
                env=alloc_env,
                now=102.0,
            )
        assert err.value.code == "lines_fixed"
        assert len(store.read("SELECT * FROM alloc_directives WHERE program='[ap:QACT01]'")) == 1
        assert store.read("SELECT lines_cap, version FROM alloc_program_policy WHERE program='[ap:QACT01]'")[0]["lines_cap"] == 3

        # role:allocator omitting lines (has_lines=0) -> succeeds and carries forward lines_cap=3.
        p2, d2, _m2 = alloc.commit_directive_and_notify(
            program="[ap:QACT01]",
            expected_version=1,
            verb="pause",
            env=alloc_env,
            now=103.0,
        )
        assert d2["directive_version"] == 2 and d2["has_lines"] == 0
        assert p2["lines_cap"] == 3 and p2["state"] == "paused"

        # role:allocator restating the same effective lines (3) -> succeeds.
        p3, d3, _m3 = alloc.commit_directive_and_notify(
            program="[ap:QACT01]",
            expected_version=2,
            verb="run",
            lines=3,
            env=alloc_env,
            now=104.0,
        )
        assert d3["directive_version"] == 3 and p3["lines_cap"] == 3

        # role:allocator still refused on changing lines away from 3.
        with pytest.raises(StateRefused) as err:
            alloc.commit_directive_and_notify(
                program="[ap:QACT01]",
                expected_version=3,
                verb="run",
                lines=5,
                env=alloc_env,
                now=105.0,
            )
        assert err.value.code == "lines_fixed"

        # role:primary changing lines to 1 -> succeeds.
        p4, d4, _m4 = alloc.commit_directive_and_notify(
            program="[ap:QACT01]",
            expected_version=3,
            verb="run",
            lines=1,
            env=primary_env,
            now=106.0,
        )
        assert d4["directive_version"] == 4 and d4["created_by"] == "ses_primary"
        assert p4["lines_cap"] == 1

        # Fresh program with lines_fixed=2 and no prior directive: role:allocator setting lines refuses lines_fixed; primary succeeds.
        alloc.create_queue_entry(
            row={
                "queue_key": "[ap:QACT02]",
                "program": "[ap:QACT02]",
                "class": "important",
                "care": "flexible",
                "lines_fixed": 2,
            },
            env=primary_env,
            now=110.0,
        )
        with pytest.raises(StateRefused) as err:
            alloc.commit_directive_and_notify(
                program="[ap:QACT02]",
                expected_version=0,
                verb="run",
                lines=1,
                env=alloc_env,
                now=111.0,
            )
        assert err.value.code == "lines_fixed"
        assert store.read("SELECT * FROM alloc_directives WHERE program='[ap:QACT02]'") == []

        p_q2, d_q2, _ = alloc.commit_directive_and_notify(
            program="[ap:QACT02]",
            expected_version=0,
            verb="run",
            lines=2,
            env=primary_env,
            now=112.0,
        )
        assert d_q2["directive_version"] == 1 and p_q2["lines_cap"] == 2

        # Clearing lines_fixed back to NULL via set_queue_entry re-allows role:allocator to change lines.
        alloc.set_queue_entry(
            queue_key="[ap:QACT02]",
            row={"lines_fixed": None, "demand_lines": 5, "share": 0.4},
            expected_version=1,
            env=primary_env,
            now=113.0,
        )
        q2_row = dict(store.read(
            "SELECT lines_fixed, demand_lines, share FROM alloc_queue WHERE queue_key='[ap:QACT02]'"
        )[0])
        assert q2_row == {"lines_fixed": None, "demand_lines": 5, "share": 0.4}

        p_q2_v2, d_q2_v2, _ = alloc.commit_directive_and_notify(
            program="[ap:QACT02]",
            expected_version=1,
            verb="run",
            lines=4,
            env=alloc_env,
            now=114.0,
        )
        assert d_q2_v2["directive_version"] == 2 and p_q2_v2["lines_cap"] == 4
    finally:
        store.close()


def test_apply_queue_edit_atomic_cas_rollback_and_r15_validation():
    """WO-8 & WO-10: apply_queue_edit rolls back completely on CAS conflict and validates R15/nullable domains."""
    from engine.alloc.store import ConflictError

    store = _setup_store()
    try:
        alloc = Allocator(store)
        env = {"OPENCODE_SESSION_ID": "ses_primary"}
        alloc.create_queue_entry(
            row={"queue_key": "[ap:QACT01]", "program": "[ap:QACT01]", "class": "important", "care": "strict", "sort_order": 0},
            env=env,
            now=100.0,
        )
        alloc.create_queue_entry(
            row={"queue_key": "[ap:QACT02]", "program": "[ap:QACT02]", "class": "important", "care": "flexible", "sort_order": 1},
            env=env,
            now=101.0,
        )

        # Stale expected_version on peer reorder rolls back target's note and sort_order update completely.
        with pytest.raises(ConflictError):
            alloc.apply_queue_edit(
                queue_update={
                    "queue_key": "[ap:QACT01]",
                    "row": {"note": "should rollback", "sort_order": 1},
                    "expected_version": 1,
                },
                reorder_updates=[
                    {"queue_key": "[ap:QACT02]", "sort_order": 0, "expected_version": 99},
                ],
                env=env,
                now=102.0,
            )
        rows_after = {
            r["queue_key"]: dict(r)
            for r in store.read("SELECT queue_key, note, sort_order, version FROM alloc_queue")
        }
        assert rows_after["[ap:QACT01]"] == {"queue_key": "[ap:QACT01]", "note": "", "sort_order": 0, "version": 1}
        assert rows_after["[ap:QACT02]"] == {"queue_key": "[ap:QACT02]", "note": "", "sort_order": 1, "version": 1}

        # Direct Allocator rejects bool, negative, out-of-range, and non-finite R15 / nullable flag values.
        for bad_fields in (
            {"lines_fixed": True},
            {"lines_fixed": -1},
            {"demand_lines": False},
            {"demand_lines": -2},
            {"share": True},
            {"share": 0.0},
            {"share": 1.1},
            {"share": float("nan")},
            {"share": float("inf")},
            {"unlined": True},
            {"unlined": 2},
            {"audit_final": False},
            {"audit_final": -1},
        ):
            with pytest.raises(ValueError):
                alloc.set_queue_entry(queue_key="[ap:QACT01]", row=bad_fields, expected_version=1, env=env)
    finally:
        store.close()
