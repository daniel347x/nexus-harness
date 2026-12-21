"""Part B: the real Manager payload consumes one selected Room population, not history."""
from __future__ import annotations

import pytest

from test_manager_v2 import _engine_path, _ensure_store, _room, private_engine, reader
from engine.store import Store
import engine.room as room_module
import seat_roles


@pytest.fixture
def pills_world():
    _ensure_store()
    rows = []
    for number in range(5000):
        rows.append((f"worker-{number:05}", "worker", "stopped", 9000 + number, 10000, None, None))
    for number in range(1000):
        rows.append((f"old-{number:04}", "manager", "stopped", number, 50000 - number, None, None))
    for number, activity in enumerate((2100, 2200, 2300, 2400, 2500, 2500)):
        rows.append((f"top-{number}", "manager", "stopped", activity, 6000 - number, None, None))
    rows.extend([
        ("unknown-primary", "manager", "stopped", None, 100000, None, None),
        ("purged-primary", "manager", "stopped", 999999, 1, None, None),
        ("primary-running", "manager", "running", 1, 1, None, "800"),
        ("old-running", "manager", "running", 2, 2, None, "799"),
        ("running-sub", "manager_sub", "running", 3, 3, "primary-running", "800-b"),
        ("purged-sub", "manager_sub", "stopped", 4, 4, "primary-running", "800-z"),
    ])
    for number in range(205):
        rows.append((f"sub-{number:03}", "manager_sub", "stopped", None if number == 0 else 5,
                     5, "primary-running", f"800-{number}"))
    with Store.open(_engine_path()) as store:
        with store.write("state") as tx:
            for sid, role, state, activity, started, parent, label in rows:
                tx.execute(
                    "INSERT INTO sessions(id, engine, role, live_state, last_activity_at, started_at, "
                    "parent, label, holds_seat, covered_seq, close_on_done, generation) "
                    "VALUES (?, 'opencode', ?, ?, ?, ?, ?, ?, 0, 0, 0, 1)",
                    (sid, role, state, activity, started, parent, label),
                )
            tx.execute("UPDATE sessions SET seat = 'role:primary', seat_number = 800, holds_seat = 1 "
                       "WHERE id = 'primary-running'")
        with store.write("purge") as tx:
            for sid in ("purged-primary", "purged-sub"):
                tx.execute("INSERT INTO purges(target, engine, state, members_json) "
                           "VALUES (?, 'opencode', 'purged', '[]')", (sid,))
            tx.execute("INSERT INTO purges(target, engine, state, plan_notice_key) "
                       "VALUES ('top-1', 'opencode', 'planned', 'purge-plan:top-1')")
        with store.write("mark") as tx:
            tx.execute("INSERT INTO mark_marks(subject, kind, value, set_at) "
                       "VALUES ('session:top-5', 'name', 'Marked Manager', 1)")
    return {"primary-running", "old-running", "running-sub",
            *(f"top-{n}" for n in range(1, 6)), *(f"sub-{n:03}" for n in range(205))}


def test_manager_payload_selects_r_t_u_before_projection(pills_world, monkeypatch):
    """R + five stopped primaries + every non-purged sub, without a creation-time stand-in."""
    active_calls = []
    monkeypatch.setattr(room_module, "_read_opencode_active",
                        lambda: active_calls.append(True) or {"old-running"})
    with _room() as room:
        projected, questions, plans = [], [], []
        project = room._project_session_view
        sql_read = room._sql_read

        def projection(row, **kwargs):
            projected.append(row["id"])
            return project(row, **kwargs)

        def sql(sql, args=(), **kwargs):
            if sql.lstrip().startswith("WITH"):
                plans.extend(row["detail"] for row in sql_read("EXPLAIN QUERY PLAN " + sql, args, **kwargs))
            return sql_read(sql, args, **kwargs)

        monkeypatch.setattr(room, "_project_session_view", projection)
        monkeypatch.setattr(room, "_sql_read", sql)
        if hasattr(room, "manager_pills"):
            population = room.manager_pills

            def question(**kwargs):
                questions.append(kwargs)
                return population(**kwargs)

            monkeypatch.setattr(room, "manager_pills", question)
        payload = reader.managers_payload(room)
    actual = [row["id"] for row in payload["managers"]]
    assert set(actual) == pills_world
    assert len(actual) == len(set(actual)) == len(projected)
    assert set(projected) == pills_world
    assert len(questions) == 1
    assert active_calls == [True]
    assert actual[:7] == ["primary-running", "top-5", "top-4", "top-3", "top-2", "top-1", "sub-204"]
    by_id = {row["id"]: row for row in payload["managers"]}
    assert by_id["top-5"]["display_name"] == "Marked Manager"
    assert by_id["top-1"]["purge_state"] == "planned"
    assert by_id["sub-000"]["recency"] is None
    assert by_id["top-5"]["recency"] == 2500
    assert by_id["top-5"]["started_at"] == 5995
    assert by_id["primary-running"]["is_primary"] is True
    assert by_id["old-running"]["turn_live"] is True
    assert payload["primary_seat_number"] == 800
    assert "800-z" in payload["sub_session_labels"], "omitted siblings still supply label-only naming metadata"
    assert "idx_sessions_open_engine_role" in " ".join(plans)
    assert "idx_sessions_stopped_activity" in " ".join(plans)
    assert "SEARCH s USING INDEX sqlite_autoindex_sessions_1 (id=?)" in plans


@pytest.mark.parametrize("held", [True, False])
def test_manager_pills_snapshot_null_order_and_primary_metadata(held, monkeypatch):
    """Known activity outranks null, id breaks ties, and latest-seat metadata does not invent a held primary."""
    _ensure_store()
    with Store.open(_engine_path()) as store:
        with store.write("state") as tx:
            for sid, activity in [("z", None), ("y", None), ("a", 2), ("b", 2), ("c", 1), ("d", None)]:
                tx.execute("INSERT INTO sessions(id, engine, role, live_state, last_activity_at, started_at, "
                           "holds_seat, covered_seq, close_on_done) "
                           "VALUES (?, 'opencode', 'manager', 'stopped', ?, 1, 0, 0, 0)", (sid, activity))
            tx.execute("UPDATE sessions SET seat = 'role:primary', seat_number = 801, holds_seat = ? "
                       "WHERE id = 'b'", (int(held),))
            tx.execute("INSERT INTO sessions(id, engine, role, parent, label, live_state, holds_seat, "
                       "covered_seq, close_on_done) "
                       "VALUES ('child', 'opencode', 'manager_sub', 'b', '801-d', 'stopped', 0, 0, 0)")
        with store.read_snapshot() as tx:
            room = room_module.Room.over(store)
            answer = room.manager_pills(roles=seat_roles.manager_conversation_roles(), tx=tx)
            assert answer["ok"], answer
            assert [row["id"] for row in answer["items"]] == (["b", "a", "c", "z", "y", "child"] if held
                                                              else ["b", "a", "c", "z", "y", "child"])
            assert answer["data"]["primary_id"] == ("b" if held else None)
            assert answer["data"]["primary_seat_number"] == 801
            assert answer["data"]["sub_session_labels"] == ["801-d"]
            assert all(row["turn"] is None for row in answer["items"])
