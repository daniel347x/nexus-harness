"""A37–A38: derived ask selection and narrow global starter facts stay Room-owned."""
from types import SimpleNamespace

import pytest

from test_room_session_selection_bounds import session_world
from engine.desk.schema import ensure as ensure_desk


def test_unanswered_ask_page_uses_one_owner_snapshot_and_advances_past_filtered_items(session_world, monkeypatch):
    import oc_room
    room, _ = session_world
    ensure_desk(room.store)
    selected = []
    with room.store.write("state") as tx:
        for number in range(5000):
            tx.execute('INSERT INTO messages(key, kind, sender, "to", wake, delivery, created_at, state, claims) '
                       "VALUES (?, 'ask', 'job:fixture', 'role:inbox', 'now', 'steer', 1, 'waiting', 0)",
                       (f"other-ask-{number}",))
        for number in range(205):
            cur = tx.execute('INSERT INTO messages(key, kind, sender, "to", wake, delivery, created_at, state, claims) '
                             "VALUES (?, 'ask', 'job:fixture', 'role:desk', 'now', 'steer', 1, 'waiting', 0)",
                             (f"selected-ask-{number}",))
            selected.append(int(cur.lastrowid))
        for number, mid in enumerate(selected[:8]):
            tx.execute('INSERT INTO messages(key, kind, sender, "to", reply_to, wake, delivery, created_at, '
                       "state, claims, returned_why) VALUES (?, 'answer', 'job:fixture', 'job:fixture', ?, "
                       "'now', 'steer', 1, ?, 0, ?)",
                       (f"answer-{number}", mid, "returned" if number == 7 else "waiting",
                        "dropped" if number == 7 else None))
    tx_seen, plans = [], []
    obligation, sql_read = room.ask_obligation, room._sql_read

    def ask(mid, **kwargs):
        tx_seen.append(kwargs.get("tx"))
        return obligation(mid, **kwargs)

    def sql(statement, args=(), **kwargs):
        if statement.startswith("SELECT * FROM messages WHERE"):
            plans.extend(row["detail"] for row in sql_read("EXPLAIN QUERY PLAN " + statement, args, **kwargs))
        return sql_read(statement, args, **kwargs)

    monkeypatch.setattr(room, "ask_obligation", ask)
    monkeypatch.setattr(room, "_sql_read", sql)
    first = oc_room._mail_asks_unanswered(room, {"to": "role:desk"}, {"limit": 7, "cursor": None})
    assert first["ok"], first
    assert first["items"] == [] and first["has_more"] and first["next_cursor"]
    assert len(tx_seen) == 7 and all(tx is not None for tx in tx_seen)
    assert len({id(tx) for tx in tx_seen}) == 1
    found, cursor = [], first["next_cursor"]
    while cursor:
        page = oc_room._mail_asks_unanswered(room, {"to": "role:desk"}, {"limit": 7, "cursor": cursor})
        assert page["ok"], page
        found.extend(row["id"] for row in page["items"])
        cursor = page["next_cursor"] if page["has_more"] else None
    assert found == selected[7:]
    assert any("idx_messages_to_state_id" in plan for plan in plans)


@pytest.mark.parametrize("consumer", ["execution", "program_rows"])
def test_boom_metadata_is_keyed_but_global_starter_membership_is_not_cut(session_world, monkeypatch, consumer):
    import oc_view_now
    room, _ = session_world
    with room.store.write("state") as tx:
        for number in range(5000):
            tx.execute("INSERT INTO programs(id, kind, lifecycle, title, started_by) "
                       "VALUES (?, 'full', 'open', 'Unrelated program', ?)",
                       (f"[ap:P{number:05}]", "launcher" if number == 4999 else None))
    projected, plans = [], []
    project, sql_read = room._project_program_row, room._sql_read

    def sql(statement, args=(), **kwargs):
        if statement.startswith("SELECT DISTINCT started_by") or statement.startswith("SELECT * FROM programs WHERE"):
            plans.extend(row["detail"] for row in sql_read("EXPLAIN QUERY PLAN " + statement, args, **kwargs))
        return sql_read(statement, args, **kwargs)

    def projection(row, *args, **kwargs):
        projected.append(row["id"])
        return project(row, *args, **kwargs)

    monkeypatch.setattr(room, "_project_program_row", projection)
    monkeypatch.setattr(room, "_sql_read", sql)
    if consumer == "execution":
        answer = oc_view_now._program_execution(["[ap:P00000]"], room=room)
        assert set(answer) == {"[ap:P00000]"}
        assert projected == ["[ap:P00000]"]
        assert any("sqlite_autoindex_programs_1" in plan for plan in plans)
    else:
        window = SimpleNamespace(sessions=[{"id": "launcher", "role": "worker", "engine": "opencode",
                                           "time": {"updated": 1000}, "title": "A recorded starter"}],
                                 room={"active": []})
        rows = oc_view_now.program_rows(window, now_ms=2000, room=room)
        assert len(rows) == 1 and rows[0].program_kind == "forklift"
        assert projected == []
        assert any("SCAN programs" in plan for plan in plans), "the global starter column remains a complete inventory"
