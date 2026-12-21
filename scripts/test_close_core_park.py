"""Current Core stop and resume contract; the replaced park path has no tests."""
from __future__ import annotations

import pytest

from engine.room import Room
from engine.state import StateRefused, messages, park_write_modules, resume_write_modules, sessions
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
            second = sessions.mark_stopped(tx, session="cc-worker", cause="act", by="ses-primary", env={}, now=30.0)
            assert first["changed"] is True
            assert second["changed"] is False
            assert tx.execute("SELECT total_changes()").fetchone()[0] == changed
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
