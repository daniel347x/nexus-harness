"""Current Core stop and resume contract; the replaced park path has no tests."""
from __future__ import annotations

import pytest

from engine.room import Room
from engine.state import StateRefused, messages, park_write_modules, resume_write_modules, seat_write_modules, sessions, start_write_modules
from test_lifecycle_core import _primary, _seed, _store


def test_replaced_park_and_close_writers_are_absent():
    # Locked §1.1: delete the split, rather than retaining compatibility paths.
    for symbol in ("park", "unpark", "park_stop_owed", "row_is_closed", "request_close"):
        assert not hasattr(sessions, symbol)
    for symbol in ("open_sessions", "active_sessions", "parked_sessions", "session_is_closed", "idle_park_reader"):
        assert not hasattr(Room, symbol)


def test_act_stop_is_idempotent_and_reconciliation_preserves_the_cause():
    with _store() as store:
        with store.write("state") as tx:
            _primary(tx)
            _seed(tx, "cc-worker", drained_generation=None)
        with store.write(park_write_modules()) as tx:
            first = sessions.mark_stopped(tx, session="cc-worker", cause="act", by="ses-primary", env={}, now=20.0)
            changed = tx.execute("SELECT total_changes()").fetchone()[0]
            first_row = dict(tx.execute("SELECT * FROM sessions WHERE id = 'cc-worker'").fetchone())
            second = sessions.mark_stopped(tx, session="cc-worker", cause="act", by="ses-primary", env={}, now=30.0)
            assert first["changed"] is True
            assert second["changed"] is False
            assert tx.execute("SELECT total_changes()").fetchone()[0] == changed + 1
            assert dict(tx.execute("SELECT * FROM sessions WHERE id = 'cc-worker'").fetchone()) == first_row
            history = Room.over(store).stop_receipts("cc-worker", tx=tx)["items"]
            assert [r["stop_id"] for r in history] == [first["stop_id"], second["stop_id"]]
            assert [r["recorded_at"] for r in history] == [20.0, 30.0]
        with store.write("state") as tx:
            sessions.mark_running(tx, session="cc-worker", actor="job:oc-lifecycle", reconcile=True, now=40.0)
            row = tx.execute("SELECT * FROM sessions WHERE id = 'cc-worker'").fetchone()
            assert row["live_state"] == "running"
            assert sessions.ended_by_act(row) is True  # §3.2: a slow stop is not a crash.
            sessions.mark_stopped(tx, session="cc-worker", cause="gone", actor="job:oc-lifecycle", now=50.0)
            assert sessions.ended_by_act(tx.execute("SELECT * FROM sessions WHERE id = 'cc-worker'").fetchone())


def test_running_and_stopped_reads_and_activity_keyset():
    with _store() as store:
        with store.write("state") as tx:
            _seed(tx, "cc-running")
            for sid, stamp in (("cc-unknown", None), ("cc-first", 20.0), ("cc-second", 20.0), ("cc-last", 30.0)):
                _seed(tx, sid, live_state="stopped", last_activity_at=stamp)
        room = Room.over(store)
        assert {row["id"] for row in room.running_sessions(live=False)["items"]} == {"cc-running"}
        ids = []
        cursor = None
        while True:
            page = room.stopped_sessions(limit=1, cursor=cursor, live=False)
            assert page["ok"], page
            ids.extend(row["id"] for row in page["items"])
            if not page["has_more"]:
                break
            cursor = page["next_cursor"]
        assert ids == ["cc-unknown", "cc-first", "cc-second", "cc-last"]
        assert {row["id"] for row in room.stopped_sessions(inactive_before=20.0, live=False)["items"]} == {
            "cc-first", "cc-second",
        }


def test_stopped_role_and_program_filters_compose_before_keyset_projection():
    """A01: exact equality filters retain unknown activity, ties, defaults, and keysets."""
    with _store() as store:
        with store.write("state") as tx:
            for program in ("[ap:FILT01]", "[ap:FILT02]"):
                tx.execute("INSERT INTO programs(id, kind, lifecycle) VALUES (?, 'full', 'open')", (program,))
            for number in range(5000):
                _seed(tx, f"unrelated-{number:05}", role="worker", program="[ap:FILT02]",
                      engine="opencode", live_state="stopped", last_activity_at=0.0)
            for sid, role, program, engine, stamp, live_state in (
                ("cc-null", "manager", "[ap:FILT01]", "claude", None, "stopped"),
                ("cc-first", "manager", "[ap:FILT01]", "claude", 10.0, "stopped"),
                ("cc-last", "manager", "[ap:FILT01]", "claude", 10.0, "stopped"),
                ("cc-worker", "worker", "[ap:FILT01]", "claude", 0.0, "stopped"),
                ("cc-other", "manager", "[ap:FILT02]", "claude", 0.0, "stopped"),
                ("ses_other", "manager", "[ap:FILT01]", "opencode", 0.0, "stopped"),
                ("cc-running", "manager", "[ap:FILT01]", "claude", 0.0, "running"),
            ):
                _seed(tx, sid, role=role, program=program, engine=engine,
                      live_state=live_state, last_activity_at=stamp)
        room = Room.over(store)
        ids, cursor = [], None
        while True:
            page = room.stopped_sessions(
                role="manager", program="[ap:FILT01]", engine="claude",
                limit=1, cursor=cursor, live=False,
            )
            assert page["ok"], page
            ids.extend(row["id"] for row in page["items"])
            if not page["has_more"]:
                break
            assert page["next_cursor"] and page["next_cursor"] != cursor
            cursor = page["next_cursor"]
        assert ids == ["cc-null", "cc-first", "cc-last"]
        aged = room.stopped_sessions(
            role="manager", program="[ap:FILT01]", engine="claude",
            inactive_before=10.0, live=False,
        )
        assert [row["id"] for row in aged["items"]] == ["cc-first", "cc-last"]
        assert {row["id"] for row in room.stopped_sessions(role="manager", live=False)["items"]} == {
            "cc-null", "cc-first", "cc-last", "cc-other", "ses_other",
        }
        assert {row["id"] for row in room.stopped_sessions(program="[ap:FILT01]", live=False)["items"]} == {
            "cc-null", "cc-first", "cc-last", "cc-worker", "ses_other",
        }
        assert len(room.stopped_sessions(limit=500, live=False)["items"]) == 500
        assert room.stopped_sessions(role="not-a-recorded-role", live=False)["items"] == []


def test_touch_activity_is_monotonic_and_stopped_opencode_resumes():
    with _store() as store:
        with store.write("state") as tx:
            _seed(tx, "ses-target", engine="opencode", live_state="stopped", last_activity_at=50.0)
            sessions.touch_activity(tx, "ses-target", 40.0)
            assert tx.execute("SELECT last_activity_at FROM sessions WHERE id = 'ses-target'").fetchone()[0] == 50.0
        with store.write(resume_write_modules()) as tx:
            assert sessions.mark_running(tx, session="ses-target", actor="engine", now=60.0)["changed"]
        row = Room.over(store).session("ses-target", live=False)["data"]
        assert (row["live_state"], row["last_activity_at"], row["ended_by_act"]) == ("running", 60.0, False)


def test_expect_seat_is_a_real_holder_cas():
    with _store() as store:
        with store.write("state") as tx:
            _primary(tx)
            _seed(tx, "cc-old", seat="role:inbox", seat_number=1, holds_seat=0)
        with pytest.raises(StateRefused) as caught:
            with store.write(park_write_modules()) as tx:
                sessions.mark_stopped(tx, session="cc-old", cause="act", by="ses-primary",
                                      expect_seat="role:inbox", env={})
        assert caught.value.code == "holder_changed"


def test_resume_preserves_the_running_label_constraint():
    with _store() as store:
        with store.write("state") as tx:
            _seed(tx, "ses-old", engine="opencode", live_state="stopped", label="shared")
            _seed(tx, "ses-new", engine="opencode", label="shared")
        with pytest.raises(StateRefused) as caught:
            with store.write(resume_write_modules()) as tx:
                sessions.mark_running(tx, session="ses-old", actor="engine", now=60.0)
        assert caught.value.code == "label_in_use"  # Locked §7, existing label uniqueness.
        assert Room.over(store).session("ses-old", live=False)["data"]["live_state"] == "stopped"


def test_record_output_activity_is_monotonic_and_fence_checked():
    with _store() as store:
        with store.write("state") as tx:
            _seed(tx, "cc-output", pid=123, pid_start=1, spool="/tmp/proof-spool", drained_generation=None)
            args = dict(session="cc-output", spool_generation=1, spool_path="/tmp/proof-spool")
            assert sessions.record_output(tx, **args, read_offset=20, activity_at=80.0)["updated"]
            assert sessions.record_output(tx, **args, read_offset=30, activity_at=70.0)["updated"]
            assert not sessions.record_output(
                tx, session="cc-output", spool_generation=0, spool_path="/tmp/proof-spool",
                read_offset=40, activity_at=100.0,
            )["updated"]
            assert tx.execute("SELECT last_activity_at FROM sessions WHERE id = 'cc-output'").fetchone()[0] == 80.0


@pytest.mark.parametrize("program", [None, "[ap:NT001]"])
def test_notice_target_keeps_stopped_parent_and_reroutes_only_purged_parent(program):
    with _store() as store:
        with store.write("state") as tx:
            if program is not None:
                tx.execute("INSERT INTO programs(id, kind, lifecycle, stance) VALUES (?, 'full', 'open', 'done')", (program,))
            _seed(tx, "cc-parent", live_state="stopped", stop_act_generation=1, program=program)
            assert messages.resolve_sender_notice_target(tx, "cc-parent") == "cc-parent"  # Locked §5.3.
        with store.write("purge") as tx:
            tx.execute(
                "INSERT INTO purges(target, engine, state, members_json) VALUES ('cc-parent', 'claude', 'purged', '[]')"
            )
        with store.write("state") as tx:
            expected = f"program:{program}" if program is not None else "role:primary"
            assert messages.resolve_sender_notice_target(tx, "cc-parent") == expected  # Kept deletion fallback, §5.3.


@pytest.mark.parametrize("caller_kind", ["conductor", "desk"])
def test_veto_stop_preserves_non_primary_i3_admission(caller_kind):
    with _store() as store:
        with store.write("state") as tx:
            caller_facts = {"role": "conductor"}
            if caller_kind == "desk":
                caller_facts = {"role": "standing", "seat": "role:desk", "seat_number": 1, "holds_seat": 1}
            _seed(tx, "ses-caller", engine="opencode", **caller_facts)
            _seed(tx, "cc-child", role="desk-run" if caller_kind == "desk" else "worker", parent="ses-caller")
        with store.write(park_write_modules()) as tx:
            result = sessions.mark_stopped(
                tx, session="cc-child", cause="act", by="ses-caller",
                env={"OPENCODE_SESSION_ID": "ses-caller"}, now=30.0,
            )
            assert result["changed"] is True  # Veto [ap:4171SG]: preserve today's I-3 admission.
            child = tx.execute("SELECT * FROM sessions WHERE id = 'cc-child'").fetchone()
            assert child["live_state"] == "stopped" and sessions.ended_by_act(child)


@pytest.mark.parametrize("gap", ["missing_table", "reader_floor"])
def test_veto_unknown_purge_coverage_refuses(gap):
    from engine.purge import schema as purge_schema
    from engine.state import schema as state_schema
    from engine.store import Store
    from engine.supervision import schema as supervision_schema

    with Store.memory() as store:
        state_schema.ensure(store)
        supervision_schema.ensure(store)
        if gap == "reader_floor":
            purge_schema.ensure(store)
            store.schema("purge", purge_schema.PURGE_SCHEMA, min_writer_version=1, min_reader_version=2)
        with store.write("state") as tx:
            _primary(tx)
            _seed(tx, "cc-subject")
        with store.write(park_write_modules()) as tx:
            with pytest.raises(StateRefused) as caught:
                sessions.mark_stopped(tx, session="cc-subject", cause="act", by="ses-primary", env={})
            assert caught.value.code == "unknown_coverage"  # Veto [ap:4171SG]: Room owns the refusal.
            row = tx.execute("SELECT live_state, stop_act_generation FROM sessions WHERE id = 'cc-subject'").fetchone()
            assert tuple(row) == ("running", None)


def test_veto_desk_close_opens_its_derived_composition():
    from engine.desk import schema as desk_schema
    from engine.desk.store import Desk, desk_close_write_modules

    with _store() as store:
        desk_schema.ensure(store)
        with store.write("state") as tx:
            _seed(tx, "ses-desk", engine="opencode", role="standing",
                  seat="role:desk", seat_number=1, holds_seat=1)
        modules = desk_close_write_modules()
        assert modules == ("desk", "state", "supervision")  # Conductor M-26445.
        with store.write(modules) as tx:
            assert tx.modules == frozenset(modules)
        with pytest.raises(StateRefused) as caught:
            Desk(store).close_run(
                "missing-proof-run", reason="composition proof", caller="ses-desk",
                env={"OPENCODE_SESSION_ID": "ses-desk"}, now=30.0,
            )
        assert caught.value.code == "run_not_found"  # The real writer opened and reached its run lookup.


@pytest.mark.parametrize("due", [False, True])
@pytest.mark.parametrize("birth_route", ["unit", "peer"])
def test_remediation_lifecycle_replacement_requires_due_holder(tmp_path, monkeypatch, due, birth_route):
    from test_engine_state_writers import _setup_cgroup
    from test_lifecycle_core import _message

    _setup_cgroup(tmp_path, monkeypatch, "oc-lifecycle")
    with _store() as store:
        with store.write("state") as tx:
            _seed(tx, "ses-old", engine="opencode", role="standing",
                  seat="role:inbox", seat_number=1, holds_seat=1)
            _message(tx, "proof:stuck-input", "role:inbox", state="passed",
                     passed_to="ses-old", passed_seq=1, passed_at=1000.0)
        now = 6000.0 if due else 1200.0
        birth = {"attested_peer": "job:oc-lifecycle"} if birth_route == "peer" else {
            "attested_job_start": True, "env": {},
        }
        with store.write(start_write_modules()) as tx:
            result = sessions.start(
                tx, core_row={"id": "ses-new", "engine": "opencode", "role": "standing",
                              "holds_seat": 0, "covered_seq": 0, "close_on_done": 0,
                              "program_kind": "freestanding", "excluded_families": []},
                now=now, **birth,
            )
            assert result["session"] == "ses-new"  # Conductor M-26460: the same declared act starts the replacement.
        args = dict(
            seat="role:inbox", session="ses-new", expect_holder="ses-old",
            first_input={"key": "proof:replacement", "kind": "steer", "sender": "job:oc-lifecycle",
                         "body": "Replacement work", "delivery": "steer"},
            env={}, attested_recovery=True, handoff_close_outgoing=True,
            now=now,
        )
        if due:
            with store.write(seat_write_modules()) as tx:
                result = sessions.seat(tx, **args)
                assert result["previous"] == "ses-old"  # Locked §3.3 A, Conductor M-26453.
                assert sessions.holds(tx, "ses-new", "role:inbox")
                old = tx.execute("SELECT * FROM sessions WHERE id = 'ses-old'").fetchone()
                assert old["live_state"] == "stopped" and sessions.ended_by_act(old)
        else:
            with pytest.raises(StateRefused):
                with store.write(seat_write_modules()) as tx:
                    sessions.seat(tx, **args)
            with store.write("state") as tx:
                assert sessions.holds(tx, "ses-old", "role:inbox")
                assert not sessions.holds(tx, "ses-new", "role:inbox")
