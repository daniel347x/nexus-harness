"""Unit 6 checkpoint 6f (U6-P12, R9/A16, U6-P16): atomic directive act, I-3 fences, version CAS, and allocator powers."""
from __future__ import annotations

import json
from pathlib import Path
import sys

import pytest

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

import allocator_actuation  # noqa: E402
import engine.alloc as alloc_pkg  # noqa: E402
from engine.alloc import (  # noqa: E402
    Allocator,
    ConflictError,
    DirectiveRecord,
    DirectiveSeat,
    render as alloc_render,
    store as alloc_store,
)
from engine.alloc.store import PRUNE_DIRECTIVE_SECONDS  # noqa: E402
from engine.purge import schema as purge_schema  # noqa: E402
from engine.room import Room  # noqa: E402
from engine.state import StateRefused, schema as state_schema, sessions as state_sessions  # noqa: E402
from engine.store import Store  # noqa: E402
from engine.supervision import schema as supervision_schema  # noqa: E402

PROG1 = "[ap:DIR001]"
PROG2 = "[ap:DIR002]"
UNSEEDED = "[ap:NOPE01]"


def _setup_store(*, with_seat_extensions: bool = False) -> Store:
    store = Store.memory()
    state_schema.ensure(store)
    purge_schema.ensure(store)  # [ap:40QKKD] rev 5 §2.2: Room.program/Room.session reads purges
    if with_seat_extensions:
        supervision_schema.ensure(store)
    Allocator(store)
    with store.write("state") as tx:
        for pid in (PROG1, PROG2):
            tx.execute(
                """
                INSERT INTO programs (id, kind, title, lifecycle, excluded_families)
                VALUES (?, 'full', ?, 'open', '[]')
                """,
                (pid, f"Program {pid}"),
            )
        for sid, prog, role, seat, holds_seat, live_state in (
            ("ses_alloc", None, "allocator", "role:allocator", 1, "running"),
            ("ses_primary", None, "manager", "role:primary", 1, "running"),
            ("ses_cond_1", PROG1, "conductor", f"program:{PROG1}", 1, "running"),
            ("ses_unseated", PROG1, "worker", None, 0, "running"),
            ("ses_closed_alloc", None, "allocator", None, 0, "stopped"),
        ):
            # [ap:40QKKD] rev 5 §2.1: live_state replaces retired close_requested_at.
            tx.execute(
                """
                INSERT INTO sessions
                    (id, engine, program, role, seat, holds_seat, generation, covered_seq,
                     close_on_done, live_state, seat_number)
                VALUES (?, 'opencode', ?, ?, ?, ?, 1, 0, 0, ?, ?)
                """,
                (sid, prog, role, seat, holds_seat, live_state, 1 if holds_seat else None),
            )
    return store


def test_directive_and_steer_one_transaction():
    """Directive, policy, seats, and core Mail steer commit in one ('alloc', 'state') tx or roll back together."""
    store = _setup_store()
    try:
        alloc = Allocator(store)
        env = {"OPENCODE_SESSION_ID": "ses_alloc"}
        seats = (DirectiveSeat(role_or_ladder="implementers", rank_order=0, agent="quick-sol61-high", slot_count=2),)
        policy, directive, msg = alloc.commit_directive_and_notify(
            program=PROG1,
            expected_version=0,
            directive=DirectiveRecord(verb="run", why="Start two lines."),
            lines=2,
            seats=seats,
            env=env,
            now=1000.0,
        )
        assert policy["version"] == 1
        assert policy["state"] == "active"
        assert policy["lines_cap"] == 2
        assert policy["role_seats"] == {"implementers": "quick-sol61-high"}
        assert directive["directive_id"] == f"directive:{PROG1}:1"
        assert directive["directive_version"] == 1
        assert directive["disposition"] == "effective"
        assert directive["message_id"] == str(msg["id"])
        assert msg["key"] == f"directive:{PROG1}:1"
        assert msg["kind"] == "steer"
        assert msg["delivery"] == "steer"
        assert msg["to"] == f"program:{PROG1}"
        assert len(store.read("SELECT * FROM alloc_directive_seats WHERE directive_id=?", (directive["directive_id"],))) == 1

        # Rollback atomicity: missing programs row makes core insert_message refuse no_program, rolling back alloc_*.
        with pytest.raises(StateRefused) as err:
            alloc.commit_directive_and_notify(
                program=UNSEEDED,
                expected_version=0,
                directive=DirectiveRecord(verb="pause", why="Program row absent."),
                lines=1,
                seats=seats,
                env=env,
                now=1100.0,
            )
        assert err.value.code == "no_program"
        assert store.read("SELECT * FROM alloc_program_policy WHERE program=?", (UNSEEDED,)) == []
        assert store.read("SELECT * FROM alloc_directives WHERE program=?", (UNSEEDED,)) == []
        assert store.read("SELECT * FROM alloc_directive_seats WHERE directive_id LIKE ?", (f"directive:{UNSEEDED}:%",)) == []
        assert store.read('SELECT * FROM messages WHERE "to"=?', (f"program:{UNSEEDED}",)) == []
    finally:
        store.close()


def test_caller_without_allocator_seat_refused():
    """Only attested role:allocator or role:primary (R9/A16) may commit; others refuse not_holder or I-3 codes."""
    store = _setup_store()
    try:
        alloc = Allocator(store)

        # Attested Conductor holding program:P -> not_holder, zero writes.
        with pytest.raises(StateRefused) as err:
            alloc.commit_directive_and_notify(
                program=PROG1,
                expected_version=0,
                verb="pause",
                env={"OPENCODE_SESSION_ID": "ses_cond_1"},
                now=100.0,
            )
        assert err.value.code == "not_holder"

        # Attested unseated worker -> not_holder, zero writes.
        with pytest.raises(StateRefused) as err:
            alloc.commit_directive_and_notify(
                program=PROG1,
                expected_version=0,
                verb="pause",
                env={"OPENCODE_SESSION_ID": "ses_unseated"},
                now=101.0,
            )
        assert err.value.code == "not_holder"

        # Missing identity -> no_identity.
        with pytest.raises(StateRefused) as err:
            alloc.commit_directive_and_notify(
                program=PROG1,
                expected_version=0,
                verb="pause",
                env={},
                now=102.0,
            )
        assert err.value.code == "no_identity"

        # Ambiguous multiple session env vars -> several_identities.
        with pytest.raises(StateRefused) as err:
            alloc.commit_directive_and_notify(
                program=PROG1,
                expected_version=0,
                verb="pause",
                env={"OPENCODE_SESSION_ID": "ses_alloc", "CC_CONTEXT_EXECUTION_ID": "ses_primary"},
                now=103.0,
            )
        assert err.value.code == "several_identities"

        # Stopped unseated session -> check_caller no longer refuses close_requested; seat hold refuses not_holder ([ap:40QKKD] rev 5 §2.1/§5.1).
        with pytest.raises(StateRefused) as err:
            alloc.commit_directive_and_notify(
                program=PROG1,
                expected_version=0,
                verb="pause",
                caller="ses_closed_alloc",
                env={},
                now=104.0,
            )
        assert err.value.code == "not_holder"  # [ap:40QKKD] rev 5 §2.1/§5.1

        # Unknown session -> no_session_row.
        with pytest.raises(StateRefused) as err:
            alloc.commit_directive_and_notify(
                program=PROG1,
                expected_version=0,
                verb="pause",
                caller="ses_ghost",
                env={},
                now=105.0,
            )
        assert err.value.code == "no_session_row"

        assert store.read("SELECT * FROM alloc_program_policy") == []
        assert store.read("SELECT * FROM alloc_directives") == []
        assert store.read("SELECT * FROM messages") == []

        # Locked F1+F3 R9/A16: attested role:primary is admitted alongside role:allocator.
        policy, directive, msg = alloc.commit_directive_and_notify(
            program=PROG1,
            expected_version=0,
            verb="pause",
            env={"OPENCODE_SESSION_ID": "ses_primary"},
            now=110.0,
        )
        assert policy["state"] == "paused"
        assert policy["updated_by"] == "ses_primary"
        assert directive["created_by"] == "ses_primary"
        assert msg["sender"] == "ses_primary"
    finally:
        store.close()


def test_sender_is_the_caller_session():
    """messages.sender, alloc_directives.created_by, and alloc_program_policy.updated_by are strictly the caller sid."""
    store = _setup_store()
    try:
        alloc = Allocator(store)
        policy1, dir1, msg1 = alloc.commit_directive_and_notify(
            program=PROG1,
            expected_version=0,
            directive=DirectiveRecord(verb="run", why="Allocator act.", created_by="spoofed_actor"),
            caller="ses_alloc",
            env={},
            now=200.0,
        )
        assert msg1["sender"] == "ses_alloc"
        assert dir1["created_by"] == "ses_alloc"
        assert policy1["updated_by"] == "ses_alloc"
        assert msg1["sender"] not in ("role:allocator", "allocator_seat")
        assert not str(msg1["sender"]).startswith("job:")

        policy2, dir2, msg2 = alloc.commit_directive_and_notify(
            program=PROG1,
            expected_version=1,
            directive=DirectiveRecord(verb="pause", why="Primary override.", created_by="manager"),
            env={"OPENCODE_SESSION_ID": "ses_primary"},
            now=210.0,
        )
        assert msg2["sender"] == "ses_primary"
        assert dir2["created_by"] == "ses_primary"
        assert policy2["updated_by"] == "ses_primary"
    finally:
        store.close()


def test_supersedes_previous_directive_message():
    """Later directives supersede both the prior effective alloc_directives row and its core messages row."""
    store = _setup_store()
    try:
        alloc = Allocator(store)
        env = {"OPENCODE_SESSION_ID": "ses_alloc"}

        p1, d1, m1 = alloc.commit_directive_and_notify(
            program=PROG1, expected_version=0, verb="run", lines=2, env=env, now=300.0
        )
        assert d1["directive_version"] == 1
        assert d1["disposition"] == "effective"
        assert d1["supersedes_directive_id"] is None
        assert m1["supersedes"] is None

        p2, d2, m2 = alloc.commit_directive_and_notify(
            program=PROG1, expected_version=1, verb="pause", env=env, now=310.0
        )
        assert p1["version"] == 1 and p2["version"] == 2
        assert d2["directive_version"] == 2
        assert d2["disposition"] == "effective"
        assert d2["supersedes_directive_id"] == f"directive:{PROG1}:1"
        assert d2["message_id"] == str(m2["id"])
        assert m2["supersedes"] == m1["id"]

        old_d1 = store.read("SELECT disposition FROM alloc_directives WHERE directive_id=?", (d1["directive_id"],))[0]
        assert old_d1["disposition"] == "superseded"

        room_msg = Room.over(store).message(int(d2["message_id"]))
        assert room_msg["ok"] is True
        assert room_msg["data"]["supersedes"] == m1["id"]
        assert room_msg["data"]["key"] == f"directive:{PROG1}:2"
        assert room_msg["data"]["delivery"] == "steer"
        assert room_msg["data"]["kind"] == "steer"
        assert room_msg["data"]["to"] == f"program:{PROG1}"
    finally:
        store.close()


def test_no_application_state_copy():
    """Zero alloc_actuations table, zero application_state column, zero delivery_state copy; delivery lives in Room.message."""
    store = _setup_store()
    try:
        tables = {row["name"] for row in store.read("SELECT name FROM sqlite_master WHERE type='table'")}
        assert "alloc_actuations" not in tables

        dir_cols = {row["name"] for row in store.read("PRAGMA table_info(alloc_directives)")}
        pol_cols = {row["name"] for row in store.read("PRAGMA table_info(alloc_program_policy)")}
        assert "application_state" not in dir_cols
        assert "application_state" not in pol_cols
        assert "delivery_state" not in dir_cols
        assert "payload_sha256" not in dir_cols

        receipt = allocator_actuation.send_steer(
            PROG1,
            {"action": "pause", "why": "Hold for quota."},
            expected_version=0,
            store=store,
            env={"OPENCODE_SESSION_ID": "ses_alloc"},
            now=400.0,
        )
        assert "delivery_state" not in receipt
        assert "application_state" not in receipt
        assert "policy_state" not in receipt
        assert "test" not in receipt
        assert "record" not in receipt

        msg_ans = Room.over(store).message(int(receipt["directive"]["message_id"]))
        assert msg_ans["ok"] is True
        assert msg_ans["data"]["state"] == "waiting"
    finally:
        store.close()


def test_stale_version_refused():
    """Wrong expected_version (behind or ahead) refuses stale_directive naming current_version and writes nothing."""
    store = _setup_store()
    try:
        alloc = Allocator(store)
        env = {"OPENCODE_SESSION_ID": "ses_alloc"}

        # Invalid expected_version refuses invalid_argument before opening write tx.
        for bad_version in (None, True, -1, "0"):
            with pytest.raises(StateRefused) as err:
                alloc.commit_directive_and_notify(
                    program=PROG1,
                    expected_version=bad_version,  # type: ignore[arg-type]
                    verb="run",
                    env=env,
                    now=500.0,
                )
            assert err.value.code == "invalid_argument"

        # Ahead when current_version == 0.
        with pytest.raises(ConflictError) as err:
            alloc.commit_directive_and_notify(
                program=PROG1, expected_version=2, verb="run", env=env, now=501.0
            )
        assert "stale_directive" in str(err.value)
        assert "current_version=0" in str(err.value)
        assert store.read("SELECT * FROM alloc_directives") == []
        assert store.read("SELECT * FROM messages") == []

        # Commit v1, then test behind (0) and ahead (5).
        alloc.commit_directive_and_notify(
            program=PROG1, expected_version=0, verb="run", lines=2, env=env, now=502.0
        )
        for stale in (0, 5):
            with pytest.raises(ConflictError) as err:
                alloc.commit_directive_and_notify(
                    program=PROG1, expected_version=stale, verb="pause", env=env, now=503.0
                )
            assert "stale_directive" in str(err.value)
            assert "current_version=1" in str(err.value)

        assert len(store.read("SELECT * FROM alloc_directives")) == 1
        assert len(store.read("SELECT * FROM messages")) == 1
        assert store.read("SELECT state, version FROM alloc_program_policy WHERE program=?", (PROG1,))[0]["state"] == "active"
    finally:
        store.close()


def test_different_request_on_same_version_refused_stale():
    """Desk D-379 & [ap:95BZJ7]: both different requests and identical repeats on a stale version refuse stale_directive."""
    store = _setup_store()
    try:
        alloc = Allocator(store)
        env = {"OPENCODE_SESSION_ID": "ses_alloc"}

        alloc.commit_directive_and_notify(
            program=PROG1,
            expected_version=0,
            directive=DirectiveRecord(verb="pause", why="Quota tight."),
            env=env,
            now=600.0,
        )

        # Different request (halt) on same expected_version=0 -> stale_directive.
        with pytest.raises(ConflictError) as err:
            alloc.commit_directive_and_notify(
                program=PROG1,
                expected_version=0,
                directive=DirectiveRecord(verb="halt", why="Emergency halt."),
                env=env,
                now=601.0,
            )
        assert "stale_directive" in str(err.value)
        assert "current_version=1" in str(err.value)

        # Identical repeat (pause, same why) on same expected_version=0 -> ALSO stale_directive (zero retry hashing).
        with pytest.raises(ConflictError) as err:
            alloc.commit_directive_and_notify(
                program=PROG1,
                expected_version=0,
                directive=DirectiveRecord(verb="pause", why="Quota tight."),
                env=env,
                now=602.0,
            )
        assert "stale_directive" in str(err.value)
        assert "current_version=1" in str(err.value)

        assert len(store.read("SELECT * FROM alloc_directives")) == 1
        assert len(store.read("SELECT * FROM messages")) == 1
        assert store.read("SELECT state FROM alloc_program_policy WHERE program=?", (PROG1,))[0]["state"] == "paused"
    finally:
        store.close()


def test_retry_after_newer_directive_or_prune_refused_stale():
    """T1U6B-1: stale expected_version refuses stale_directive naming current_version both before and after 90d prune."""
    store = _setup_store()
    try:
        alloc = Allocator(store)
        env = {"OPENCODE_SESSION_ID": "ses_alloc"}

        alloc.commit_directive_and_notify(program=PROG1, expected_version=0, verb="run", env=env, now=100.0)
        alloc.commit_directive_and_notify(program=PROG1, expected_version=1, verb="pause", env=env, now=200.0)
        alloc.commit_directive_and_notify(program=PROG1, expected_version=2, verb="stop", env=env, now=300.0)

        # Retry version 1 after v3 committed.
        with pytest.raises(ConflictError) as err:
            alloc.commit_directive_and_notify(program=PROG1, expected_version=1, verb="pause", env=env, now=350.0)
        assert "stale_directive" in str(err.value)
        assert "current_version=3" in str(err.value)

        # Prune >90d later: superseded v1 & v2 deleted, effective v3 preserved.
        pruned = alloc.prune_step(now=300.0 + PRUNE_DIRECTIVE_SECONDS + 100.0)
        assert pruned.deleted == 2
        remaining = store.read("SELECT directive_id, directive_version, disposition FROM alloc_directives")
        assert [dict(r) for r in remaining] == [
            {"directive_id": f"directive:{PROG1}:3", "directive_version": 3, "disposition": "effective"}
        ]

        # Retrying pruned version 1 or 0 still deterministically refuses stale_directive naming current_version=3.
        for stale in (0, 1, 2):
            with pytest.raises(ConflictError) as err:
                alloc.commit_directive_and_notify(
                    program=PROG1, expected_version=stale, verb="run", env=env, now=300.0 + PRUNE_DIRECTIVE_SECONDS + 200.0
                )
            assert "stale_directive" in str(err.value)
            assert "current_version=3" in str(err.value)
    finally:
        store.close()


def test_directive_omitted_fields_null_not_empty_and_carried_forward():
    """T1U6C-1/T2U6C-2: omitted v1 fields stay SQL NULL (never []/{}/0), carry forward verbatim, stop!=halt, rank-0 seats."""
    store = _setup_store()
    try:
        alloc = Allocator(store)
        env = {"OPENCODE_SESSION_ID": "ses_alloc"}

        # v1 on PROG1: all optional fields omitted -> SQL NULL everywhere.
        p1, d1, _m1 = alloc.commit_directive_and_notify(
            program=PROG1, expected_version=0, verb="run", env=env, now=1000.0
        )
        raw1 = dict(store.read("SELECT * FROM alloc_program_policy WHERE program=?", (PROG1,))[0])
        assert raw1["state"] == "active"
        assert raw1["closed_families"] is None
        assert raw1["role_seats"] is None
        assert raw1["lines_cap"] is None
        assert raw1["line_summary"] is None
        assert (d1["has_lines"], d1["lines"]) == (0, None)
        assert (d1["has_closed_families"], d1["closed_families_json"]) == (0, None)
        assert (d1["has_seats"], d1["has_line_summary"], d1["line_summary"]) == (0, 0, None)

        room_p1 = Room.over(store).allocator(PROG1)
        assert room_p1["ok"] is True
        assert room_p1["data"]["closed_families"] is None
        assert room_p1["data"]["role_seats"] is None
        assert room_p1["data"]["lines_cap"] is None
        assert room_p1["data"]["line_summary"] is None

        # v2 on PROG1: still omitting optional fields carries forward NULL verbatim (never turning into [] or {}).
        p2, _d2, _m2 = alloc.commit_directive_and_notify(
            program=PROG1, expected_version=1, verb="pause", env=env, now=1010.0
        )
        assert p2["state"] == "paused"
        raw2 = dict(store.read("SELECT * FROM alloc_program_policy WHERE program=?", (PROG1,))[0])
        assert raw2["closed_families"] is None
        assert raw2["role_seats"] is None
        assert raw2["lines_cap"] is None
        assert raw2["line_summary"] is None

        # v3 on PROG1: explicit fields populate; role_seats uses _normalize_role_key & lowest rank_order per role.
        p3, d3, _m3 = alloc.commit_directive_and_notify(
            program=PROG1,
            expected_version=2,
            verb="run",
            lines=3,
            closed_families=["kimi"],
            line_summary="three lines active",
            seats=(
                DirectiveSeat(role_or_ladder="prose_writer", rank_order=2, agent="quick-sol61-high", slot_count=1),
                DirectiveSeat(role_or_ladder="Prose-Writer", rank_order=0, agent="quick-opus55-high", slot_count=1),
                DirectiveSeat(role_or_ladder="review-seat", rank_order=1, agent="quick-haiku55-high", slot_count=2),
            ),
            env=env,
            now=1020.0,
        )
        assert p3["closed_families"] == ["kimi"]
        assert p3["lines_cap"] == 3
        assert p3["line_summary"] == "three lines active"
        assert p3["role_seats"] == {"prose writer": "quick-opus55-high", "review seat": "quick-haiku55-high"}
        assert d3["has_closed_families"] == 1
        assert json.loads(d3["closed_families_json"]) == ["kimi"]

        # v4 on PROG1: verb='stop' -> state='stopped' (distinct from 'halted'); omitted fields carry forward!
        p4, _d4, _m4 = alloc.commit_directive_and_notify(
            program=PROG1, expected_version=3, verb="stop", env=env, now=1030.0
        )
        assert p4["state"] == "stopped"
        assert p4["closed_families"] == ["kimi"]
        assert p4["lines_cap"] == 3
        assert p4["line_summary"] == "three lines active"
        assert p4["role_seats"] == {"prose writer": "quick-opus55-high", "review seat": "quick-haiku55-high"}

        # v5 on PROG1: verb='halt' -> state='halted'; explicit empty closed_families=[] stores '[]' (not NULL).
        p5, d5, _m5 = alloc.commit_directive_and_notify(
            program=PROG1, expected_version=4, verb="halt", closed_families=[], env=env, now=1040.0
        )
        assert p5["state"] == "halted"
        assert p5["closed_families"] == []
        raw5 = dict(store.read("SELECT closed_families FROM alloc_program_policy WHERE program=?", (PROG1,))[0])
        assert raw5["closed_families"] == "[]"
        assert d5["has_closed_families"] == 1
        assert d5["closed_families_json"] == "[]"
        assert p5["lines_cap"] == 3
        assert p5["role_seats"] == {"prose writer": "quick-opus55-high", "review seat": "quick-haiku55-high"}

        # First directive on PROG2 with explicit closed_families=[] stores '[]' while omitted fields stay NULL.
        alloc.commit_directive_and_notify(
            program=PROG2, expected_version=0, verb="run", closed_families=[], env=env, now=1050.0
        )
        raw_p2 = dict(store.read("SELECT * FROM alloc_program_policy WHERE program=?", (PROG2,))[0])
        assert raw_p2["closed_families"] == "[]"
        assert raw_p2["role_seats"] is None
        assert raw_p2["lines_cap"] is None
        assert raw_p2["line_summary"] is None
    finally:
        store.close()


def test_explicit_message_body_sent():
    """T2U6C-3: explicit message_body stored and sent verbatim; blank refused invalid_argument; omitted stays NULL."""
    store = _setup_store()
    try:
        alloc = Allocator(store)
        env = {"OPENCODE_SESSION_ID": "ses_alloc"}

        # Blank/whitespace explicit message_body refuses invalid_argument with zero writes.
        for blank in ("", "   ", "\n\t "):
            with pytest.raises(StateRefused) as err:
                alloc.commit_directive_and_notify(
                    program=PROG1,
                    expected_version=0,
                    verb="pause",
                    message_body=blank,
                    env=env,
                    now=700.0,
                )
            assert err.value.code == "invalid_argument"
        assert store.read("SELECT * FROM alloc_directives") == []
        assert store.read("SELECT * FROM messages") == []

        # Explicit message_body sets has_message_body=1, stores exact body, never fabricates line_summary.
        custom = "First line\nSecond line for Conductor."
        p1, d1, m1 = alloc.commit_directive_and_notify(
            program=PROG1,
            expected_version=0,
            verb="pause",
            message_body=custom,
            env=env,
            now=701.0,
        )
        assert d1["has_message_body"] == 1
        assert d1["message_body"] == custom
        assert m1["body"] == custom
        assert d1["has_line_summary"] == 0
        assert d1["line_summary"] is None
        assert p1["line_summary"] is None

        # Omitted message_body keeps has_message_body=0, message_body=None, and sends compose_steer prose.
        _p2, d2, m2 = alloc.commit_directive_and_notify(
            program=PROG1,
            expected_version=1,
            directive=DirectiveRecord(verb="run", why="Resume work."),
            lines=2,
            env=env,
            now=702.0,
        )
        assert d2["has_message_body"] == 0
        assert d2["message_body"] is None
        assert m2["body"].startswith(f"🎛️ Allocator → {PROG1} · Run\n")
        assert "lines: 2" in m2["body"]
        assert "why: Resume work." in m2["body"]
    finally:
        store.close()


def test_no_set_policy_or_preview_policy():
    """Veto line 1 & [ap:95BZJ7]: retired policy writers, look readers, withdraw_directive, and retry hashing stay deleted."""
    for name in (
        "set_policy",
        "_apply_policy_in_tx",
        "preview_policy",
        "read_look",
        "_policy_extras",
        "_directive_payload",
        "payload_sha256",
        "withdraw_directive",
    ):
        assert not hasattr(Allocator, name), f"Allocator.{name} must be deleted"
        assert not hasattr(alloc_store, name), f"engine.alloc.store.{name} must be deleted"
        assert not hasattr(alloc_pkg, name), f"engine.alloc.{name} must be deleted"
    assert not hasattr(alloc_render, "withdraw_directive")
    assert not hasattr(alloc_render, "build_report")


def test_allocator_standing_powers_pause_resume_stop_halt_queue_and_ended_seat_bind():
    """U6-P16 (Dan [ap:R7XLC9]): role:allocator exercises pause/resume/stop/halt, queue/hold/spike, and ended-seat bind."""
    store = _setup_store(with_seat_extensions=True)
    try:
        alloc = Allocator(store)
        alloc_env = {"OPENCODE_SESSION_ID": "ses_alloc"}

        # 1. All four directive verbs via send_steer -> commit_directive_and_notify: pause, resume (run), stop, halt.
        expected_states = [
            ("pause", "paused"),
            ("resume", "active"),
            ("stop", "stopped"),
            ("halt", "halted"),
        ]
        prev_msg_id = None
        for idx, (action, pol_state) in enumerate(expected_states):
            receipt = allocator_actuation.send_steer(
                PROG1,
                {"action": action, "why": f"Allocator {action} act."},
                expected_version=idx,
                store=store,
                env=alloc_env,
                now=2000.0 + idx,
            )
            assert receipt["directive_version"] == idx + 1
            assert receipt["policy"]["state"] == pol_state
            msg = Room.over(store).message(receipt["message_id"])["data"]
            assert msg["sender"] == "ses_alloc"
            assert msg["supersedes"] == prev_msg_id
            prev_msg_id = msg["id"]

        # 2. Full queue, hold, and spike authority via Allocator under role:allocator.
        q = alloc.create_queue_entry(
            row={"queue_key": PROG1, "program": PROG1, "class": "important", "care": "strict"},
            env=alloc_env,
            now=2100.0,
        )
        assert q["updated_by"] == "ses_alloc"
        q2 = alloc.set_queue_entry(
            queue_key=PROG1,
            expected_version=q["version"],
            demand_lines=3,
            share=0.5,
            env=alloc_env,
            now=2101.0,
        )
        assert q2["demand_lines"] == 3 and q2["share"] == 0.5

        h = alloc.create_hold(
            row={
                "hold_id": "h-alloc-power",
                "queue_key": PROG1,
                "program": PROG1,
                "release_kind": "manual",
                "reason_text": "Allocator hold",
            },
            env=alloc_env,
            now=2102.0,
        )
        assert h["owner_seat"] == "role:allocator" and h["created_by"] == "ses_alloc"
        h2 = alloc.lift_hold(hold_id="h-alloc-power", expected_version=h["version"], env=alloc_env, now=2103.0)
        assert h2["state"] == "lifted" and h2["released_by"] == "ses_alloc"

        sp = alloc.create_spike(
            row={
                "spike_id": "sp-alloc-power",
                "label": "wave burst",
                "starts_at": 2200.0,
                "release_by": 2500.0,
                "pace": 0.5,
                "state": "pending",
                "note": "",
            },
            env=alloc_env,
            now=2104.0,
        )
        assert sp["updated_by"] == "ses_alloc"
        sp2 = alloc.set_spike(
            spike_id="sp-alloc-power",
            expected_version=sp["version"],
            note="updated by allocator",
            env=alloc_env,
            now=2105.0,
        )
        assert sp2["note"] == "updated by allocator"

        removed = alloc.remove_queue_entry(queue_key=PROG1, expected_version=q["version"] + 1, env=alloc_env, now=2106.0)
        assert removed == 1
        assert store.read("SELECT * FROM alloc_queue WHERE queue_key=?", (PROG1,)) == []

        # 3. Core sessions.seat case 2 ([ap:40QKKD] rev 5 §4.1/§5.4): role:allocator cannot replace a running
        #    OR merely stopped-by-act OpenCode program holder (mail wakes it), but CAN bind a successor once
        #    the outgoing holder is purged (_holder_cannot_act).
        with store.write(("purge", "state", "supervision")) as tx:
            tx.execute(
                """
                INSERT INTO sessions
                    (id, engine, program, role, seat, holds_seat, generation, covered_seq, close_on_done, live_state)
                VALUES ('ses_cond_next', 'opencode', ?, 'conductor', NULL, 0, 1, 0, 0, 'running')
                """,
                (PROG1,),
            )
            first_in = {
                "key": f"seat-bind:{PROG1}:2",
                "kind": "steer",
                "sender": "ses_alloc",
                "body": "Resume program.",
                "delivery": "steer",
            }
            # Living running OpenCode holder -> refused no_authority.
            with pytest.raises(StateRefused) as err:
                state_sessions.seat(
                    tx,
                    seat=f"program:{PROG1}",
                    session="ses_cond_next",
                    expect_holder="ses_cond_1",
                    expect_holder_generation=1,
                    first_input=first_in,
                    caller="ses_alloc",
                    env={},
                    now=2200.0,
                )
            assert err.value.code == "no_authority"

            # Stop outgoing holder by act -> still wakes on mail, so role:allocator still refused no_authority ([ap:40QKKD] rev 5 §4.1/§5.4).
            state_sessions.mark_stopped(tx, session="ses_cond_1", cause="act", by="ses_cond_1", env={}, now=2201.0)
            with pytest.raises(StateRefused) as err_stopped:
                state_sessions.seat(
                    tx,
                    seat=f"program:{PROG1}",
                    session="ses_cond_next",
                    expect_holder="ses_cond_1",
                    expect_holder_generation=1,
                    first_input=first_in,
                    caller="ses_alloc",
                    env={},
                    now=2201.5,
                )
            assert err_stopped.value.code == "no_authority"

            # Purge outgoing holder -> cannot act, so role:allocator binds successor cleanly (seat_number=2; [ap:40QKKD] rev 5 §5.4).
            tx.execute(
                "INSERT INTO purges (target, engine, state, members_json) "
                "VALUES ('ses_cond_1', 'opencode', 'purged', '[\"ses_cond_1\"]')"
            )
            bound = state_sessions.seat(
                tx,
                seat=f"program:{PROG1}",
                session="ses_cond_next",
                expect_holder="ses_cond_1",
                expect_holder_generation=1,
                first_input=first_in,
                caller="ses_alloc",
                env={},
                now=2202.0,
            )
            assert bound["seat_number"] == 2
            assert state_sessions.holds(tx, "ses_cond_next", f"program:{PROG1}") is True
            assert state_sessions.holds(tx, "ses_cond_1", f"program:{PROG1}") is False
    finally:
        store.close()


def test_commit_directive_and_notify_admits_active_desk_run_and_preserves_sender_and_cas(tmp_path: Path, capsys):
    """Test #20 ([ap:5PS34L] Piece 6 · Option 5A): active open non-legacy desk-run commits directive via store, allocator_actuation, and oc.sh room with honest sender and strict CAS."""
    import oc_room
    from engine.desk import schema as desk_schema

    db_path = tmp_path / "alloc-dir-dr.sqlite3"
    store = Store.open(db_path, create=True)
    try:
        state_schema.ensure(store)
        desk_schema.ensure(store)
        alloc = Allocator(store)
        with store.write("state") as tx:
            tx.execute(
                "INSERT INTO programs (id, kind, title, lifecycle, excluded_families) VALUES (?, 'full', 'Dir Prog', 'open', '[]')",
                (PROG1,),
            )
            for sid, role, seat, holds in (
                ("ses_primary", "manager", "role:primary", 1),
                ("ses_desk_disp", "desk", "role:desk", 1),
                ("ses_dr_open", "desk-run", None, 0),
            ):
                # [ap:40QKKD] rev 5 §2.1/§2.2: active_desk_run requires live_state='running'.
                tx.execute(
                    "INSERT INTO sessions (id, engine, role, seat, seat_number, holds_seat, covered_seq, close_on_done, live_state) "
                    "VALUES (?, 'opencode', ?, ?, ?, ?, 0, 0, 'running')",
                    (sid, role, seat, 1 if holds else None, holds),
                )
        with store.write("desk") as dtx:
            dtx.execute(
                "INSERT INTO desk_runs (run_id, desk_label, desk_session, dispatcher, state, m1_message_id, started_at, legacy_imported) "
                "VALUES ('DK-A20-1', 'Desk-1', 'ses_dr_open', 'ses_desk_disp', 'open', 1, 100.0, 0)"
            )

        prim_env = {"OPENCODE_SESSION_ID": "ses_primary"}
        dr_env = {"OPENCODE_SESSION_ID": "ses_dr_open"}

        # Seed directive v1 (lines_cap=1, closed_families=['claude', 'openrouter']).
        p1, _, _ = alloc.commit_directive_and_notify(
            program=PROG1,
            expected_version=0,
            directive=DirectiveRecord(verb="run", why="Initial line"),
            lines=1,
            closed_families=["claude", "openrouter"],
            env=prim_env,
            now=1000.0,
        )
        assert p1["version"] == 1 and p1["lines_cap"] == 1 and p1["closed_families"] == ["claude", "openrouter"]

        # 1. Direct Allocator.commit_directive_and_notify by active desk-run commits v2 with honest sender.
        p2, d2, m2 = alloc.commit_directive_and_notify(
            program=PROG1,
            expected_version=1,
            directive=DirectiveRecord(verb="run", why="Desk raises cap to 2"),
            lines=2,
            env=dr_env,
            now=1100.0,
        )
        assert p2["version"] == 2 and p2["lines_cap"] == 2
        assert p2["closed_families"] == ["claude", "openrouter"]
        assert p2["updated_by"] == "ses_dr_open"
        assert d2["created_by"] == "ses_dr_open"
        assert m2["sender"] == "ses_dr_open"

        # 2. Stale expected_version=1 still refuses stale_directive.
        with pytest.raises(ConflictError, match="stale_directive"):
            alloc.commit_directive_and_notify(
                program=PROG1,
                expected_version=1,
                directive=DirectiveRecord(verb="run", why="stale"),
                lines=3,
                env=dr_env,
                now=1150.0,
            )

        # 3. allocator_actuation.send_steer by active desk-run commits v3.
        res3 = allocator_actuation.send_steer(
            PROG1,
            {"action": "run", "lines": 3, "why": "Actuation steer by Desk"},
            expected_version=2,
            store=store,
            env=dr_env,
        )
        assert res3["directive_version"] == 3 and res3["policy"]["lines_cap"] == 3

        # 4. oc.sh room allocator directive commit by active desk-run commits v4.
        rc4 = oc_room.main(
            [
                "allocator", "directive", "commit", PROG1,
                "--verb", "run", "--lines-cap", "4", "--expect-version", "3",
                "--why", "CLI commit by Desk", "--db", str(db_path), "--json",
            ],
            env=dr_env,
        )
        out4 = json.loads(capsys.readouterr().out)
        assert rc4 == 0 and out4["data"]["directive_version"] == 4
        pol4 = Room.over(store).allocator(PROG1)["data"]
        assert pol4["lines_cap"] == 4 and pol4["updated_by"] == "ses_dr_open"
    finally:
        store.close()


def test_commit_directive_and_notify_enforces_dan_limits_and_desk_run_fault_matrix():
    """Test #21 ([ap:5PS34L] Piece 6): lines_fixed, lines_held_by_dan, standing role:desk, program:P, non-open/legacy/closed desk-run, and missing desk_runs fail-closed."""
    from engine.desk import schema as desk_schema

    # (g) State+alloc-only store missing desk_runs: role:allocator & role:primary fast-path green; desk-run fails closed unknown_coverage.
    store_no_desk = _setup_store()
    try:
        alloc_nd = Allocator(store_no_desk)
        with store_no_desk.write("state") as tx:
            # [ap:40QKKD] rev 5 §2.1/§2.2: active_desk_run requires live_state='running' before reading desk_runs.
            tx.execute(
                "INSERT INTO sessions (id, engine, role, holds_seat, covered_seq, close_on_done, live_state) "
                "VALUES ('ses_dr_notbl', 'opencode', 'desk-run', 0, 0, 0, 'running')"
            )
        p_ok, _, _ = alloc_nd.commit_directive_and_notify(
            program=PROG1, expected_version=0, directive=DirectiveRecord(verb="run", why="alloc ok"),
            lines=1, env={"OPENCODE_SESSION_ID": "ses_alloc"}, now=1000.0,
        )
        assert p_ok["version"] == 1
        with pytest.raises(StateRefused) as err:
            alloc_nd.commit_directive_and_notify(
                program=PROG1, expected_version=1, directive=DirectiveRecord(verb="run", why="no desk tbl"),
                lines=2, env={"OPENCODE_SESSION_ID": "ses_dr_notbl"}, now=1001.0,
            )
        assert err.value.code == "unknown_coverage"
    finally:
        store_no_desk.close()

    # Full matrix with desk_runs present.
    store = _setup_store()
    try:
        desk_schema.ensure(store)
        alloc = Allocator(store)
        with store.write("state") as tx:
            for sid, role, seat, holds, live_state in (
                ("ses_desk_disp", "desk", "role:desk", 1, "running"),
                ("ses_dr_open", "desk-run", None, 0, "running"),
                ("ses_dr_norow", "desk-run", None, 0, "running"),
                ("ses_dr_fin", "desk-run", None, 0, "running"),
                ("ses_dr_sup", "desk-run", None, 0, "running"),
                ("ses_dr_leg", "desk-run", None, 0, "running"),
                ("ses_dr_closed", "desk-run", None, 0, "stopped"),
            ):
                # [ap:40QKKD] rev 5 §2.1: live_state replaces retired close_requested_at.
                tx.execute(
                    "INSERT INTO sessions (id, engine, role, seat, seat_number, holds_seat, covered_seq, close_on_done, live_state) "
                    "VALUES (?, 'opencode', ?, ?, ?, ?, 0, 0, ?)",
                    (sid, role, seat, 1 if holds else None, holds, live_state),
                )
        with store.write("desk") as dtx:
            for rid, dsid, st_val, leg in (
                ("DK-A21-OPEN", "ses_dr_open", "open", 0),
                ("DK-A21-FIN", "ses_dr_fin", "finished", 0),
                ("DK-A21-SUP", "ses_dr_sup", "superseded", 0),
                ("DK-A21-LEG", "ses_dr_leg", "open", 1),
                ("DK-A21-CLD", "ses_dr_closed", "open", 0),
            ):
                dtx.execute(
                    "INSERT INTO desk_runs (run_id, desk_label, desk_session, dispatcher, state, m1_message_id, started_at, legacy_imported) "
                    "VALUES (?, ?, ?, 'ses_desk_disp', ?, 1, 100.0, ?)",
                    (rid, rid, dsid, st_val, leg),
                )

        # Seed queue entry with lines_fixed=1 on PROG1 and directive v1 on PROG1.
        alloc.create_queue_entry(
            row={"queue_key": PROG1, "program": PROG1, "class": "important", "care": "strict", "lines_fixed": 1},
            env={"OPENCODE_SESSION_ID": "ses_primary"},
        )
        alloc.commit_directive_and_notify(
            program=PROG1, expected_version=0, directive=DirectiveRecord(verb="run", why="fixed 1"),
            lines=1, env={"OPENCODE_SESSION_ID": "ses_primary"}, now=1000.0,
        )

        # (a) lines_fixed=1 + active desk-run requesting lines=2 -> StateRefused("lines_fixed").
        with pytest.raises(StateRefused) as err:
            alloc.commit_directive_and_notify(
                program=PROG1, expected_version=1, directive=DirectiveRecord(verb="run", why="override fixed"),
                lines=2, env={"OPENCODE_SESSION_ID": "ses_dr_open"}, now=1010.0,
            )
        assert err.value.code == "lines_fixed"

        # (b) active desk-run setting lines_held_by_dan=1 -> StateRefused("no_authority").
        with pytest.raises(StateRefused) as err:
            alloc.commit_directive_and_notify(
                program=PROG2, expected_version=0,
                directive=DirectiveRecord(verb="run", why="pretend dan", lines_held_by_dan=1),
                lines=2, env={"OPENCODE_SESSION_ID": "ses_dr_open"}, now=1011.0,
            )
        assert err.value.code == "no_authority"

        # (c)-(f) role:desk, program:P, non-open/legacy/no-row/stopped desk-run -> not_holder ([ap:40QKKD] rev 5 §2.1/§5.1: close_requested retired; stopped fails active_desk_run).
        for bad_sid, expect_code in (
            ("ses_desk_disp", "not_holder"),
            ("ses_cond_1", "not_holder"),
            ("ses_dr_norow", "not_holder"),
            ("ses_dr_fin", "not_holder"),
            ("ses_dr_sup", "not_holder"),
            ("ses_dr_leg", "not_holder"),
            ("ses_dr_closed", "not_holder"),
        ):
            with pytest.raises(StateRefused) as err:
                alloc.commit_directive_and_notify(
                    program=PROG2, expected_version=0, directive=DirectiveRecord(verb="run", why="nope"),
                    lines=2, env={"OPENCODE_SESSION_ID": bad_sid}, now=1012.0,
                )
            assert err.value.code == expect_code, (bad_sid, err.value.code)
        assert store.read("SELECT * FROM alloc_directives WHERE program=?", (PROG2,)) == []
    finally:
        store.close()
