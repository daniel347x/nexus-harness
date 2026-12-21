"""Program-only mark readers must select their namespace at the Room owner."""
from __future__ import annotations

import pytest

from engine import prog as prog_schema
from engine.mark import schema as mark_schema
from engine.purge import schema as purge_schema
from engine.room import Room
from engine.state import schema as state_schema
from engine.store import Store


PROGRAM = "[ap:MARK01]"


@pytest.mark.parametrize("consumer", ["finder", "beyond", "daily", "carry"])
def test_program_mark_reader_projects_only_program_subjects(monkeypatch, consumer):
    """A12: retain real program marks without hydrating thousands of unrelated subjects."""
    with Store.memory() as store:
        state_schema.ensure(store)
        mark_schema.ensure(store)
        purge_schema.ensure(store)
        prog_schema.ensure(store)
        with store.write("state") as tx:
            tx.execute(
                "INSERT INTO programs(id, kind, lifecycle, stance) VALUES (?, 'full', 'open', 'halted')",
                (PROGRAM,),
            )
            for number in range(5000):
                tx.execute(
                    "INSERT INTO sessions(id, engine, role, holds_seat, covered_seq, close_on_done, "
                    "live_state, last_activity_at) VALUES (?, 'opencode', 'worker', 0, 0, 0, 'stopped', 1)",
                    (f"unrelated-{number}",),
                )
        with store.write("mark") as tx:
            for number in range(5000):
                for kind in ("star", "keep"):
                    tx.execute(
                        "INSERT INTO mark_marks(subject, kind, set_at) VALUES (?, ?, 1)",
                        (f"turn:unrelated@{number}", kind),
                    )
            for kind in ("star", "keep"):
                tx.execute(
                    "INSERT INTO mark_marks(subject, kind, set_at) VALUES (?, ?, 1)",
                    (f"program:{PROGRAM}", kind),
                )
        room = Room.over(store)
        original = room._mark_item
        observed = []

        def project(row):
            observed.append(row["subject"])
            return original(row)

        monkeypatch.setattr(room, "_mark_item", project)
        if consumer == "finder":
            import oc_view_find

            programs, _cards, stars = oc_view_find.room_programs(room=room)
            assert set(programs) == {"MARK01"}
            assert stars == {"MARK01"}
        elif consumer == "beyond":
            import oc_view_now

            result = oc_view_now.starred_beyond([], room=room)
            assert result in ([], [PROGRAM])
        elif consumer == "daily":
            import oc_archive_daily

            assert oc_archive_daily._room_program_keeps(room) == {PROGRAM}
        else:
            import oc_carry_forward

            assert oc_carry_forward._room_marks(room=room) == {PROGRAM}
        assert observed == [f"program:{PROGRAM}"]
