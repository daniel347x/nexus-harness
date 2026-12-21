"""A19–A21: exact and stored-text questions stay inside their existing Room readers."""
from contextlib import contextmanager

import pytest

from test_room_session_selection_bounds import session_world
import engine.room as room_module


@pytest.fixture
def program_world(session_world):
    room, _ = session_world
    with room.store.write("state") as tx:
        for number in range(5000):
            tx.execute("INSERT INTO programs(id, kind, lifecycle, title) VALUES (?, 'full', 'open', 'Other')",
                       (f"[ap:O{number:05}]",))
        for number in range(205):
            tx.execute("INSERT INTO programs(id, kind, lifecycle, title) VALUES (?, 'full', 'open', 'Straße')",
                       (f"[ap:G{number:05}]",))
            tx.execute("INSERT INTO programs(id, kind, lifecycle) VALUES (?, 'full', 'open')",
                       (f"[ap:N{number:05}]",))
    return room


@pytest.mark.parametrize("consumer", ["human", "null_all", "null_limit"])
def test_program_lookup_selects_before_full_projection(program_world, monkeypatch, consumer):
    room = program_world
    projected, plans = [], []
    project, sql_read = room._project_program_row, room._sql_read

    def projection(row, *args, **kwargs):
        projected.append(row["id"])
        return project(row, *args, **kwargs)

    def sql(sql, args=(), **kwargs):
        if sql.startswith("SELECT * FROM programs WHERE"):
            plans.extend(row["detail"] for row in sql_read("EXPLAIN QUERY PLAN " + sql, args, **kwargs))
        return sql_read(sql, args, **kwargs)

    monkeypatch.setattr(room, "_project_program_row", projection)
    monkeypatch.setattr(room, "_sql_read", sql)
    if consumer == "human":
        import oc_human
        result = oc_human.lookup_programs(room, " STRASSE ")
        wanted = {f"[ap:G{n:05}]" for n in range(205)}
        assert {row.handle for row in result} == wanted
        bound = 207  # two real pagination lookaheads, not unrelated rows
    else:
        import oc_program_titles
        limit = 17 if consumer == "null_limit" else None
        result, error = oc_program_titles._drain_null_title_programs(room, program=None, limit=limit)
        assert error is None
        count = limit or 205
        wanted = {f"[ap:N{n:05}]" for n in range(count)}
        assert set(result) == wanted
        bound = count + 1
    assert set(projected) <= wanted | ({f"[ap:N{17:05}]"} if consumer == "null_limit" else set())
    assert len(projected) <= bound
    assert plans and all("sqlite_autoindex_programs_1" in plan for plan in plans)


@pytest.mark.parametrize("identity", ["number", "record"])
def test_wait_steer_reads_only_exact_message_identity(session_world, monkeypatch, identity):
    import oc_peek
    room, _ = session_world
    with room.store.write("state") as tx:
        for number in range(5000):
            tx.execute('INSERT INTO messages(key, kind, sender, "to", wake, delivery, created_at, state, claims) '
                       "VALUES (?, 'steer', 'job:fixture', 'role:primary', 'now', 'steer', 1, 'waiting', 0)",
                       (f"noise-message-{number}",))
        tx.execute('INSERT INTO messages(key, kind, sender, "to", wake, delivery, created_at, state, record, '
                   "returned_why, claims) VALUES ('target-message', 'steer', 'job:fixture', 'role:primary', 'now', "
                   "'steer', 1, 'returned', '[ap:STEER1]', 'dropped', 0)")
    target = room._sql_read("SELECT id FROM messages WHERE key = 'target-message'")[0]["id"]
    projected, plans = [], []
    project, sql_read = room_module._project_message, room._sql_read

    def sql(sql, args=(), **kwargs):
        if sql.startswith("SELECT * FROM messages WHERE"):
            plans.extend(row["detail"] for row in sql_read("EXPLAIN QUERY PLAN " + sql, args, **kwargs))
        return sql_read(sql, args, **kwargs)

    def projection(row):
        projected.append(row["id"])
        return project(row)

    @contextmanager
    def watch():
        class Watch:
            def wait(self):
                pytest.fail("an already returned steer must not wait")
        yield Watch()

    monkeypatch.setattr(room_module, "_project_message", projection)
    monkeypatch.setattr(room, "_sql_read", sql)
    monkeypatch.setattr(room, "open_state_watch", watch)
    output = []
    assert oc_peek.wait_steer("[ap:PROG01]", str(target) if identity == "number" else "[ap:STEER1]",
                              room=room, out=output.append) == 1
    assert output and "returned" in output[-1]
    assert projected == [target, target]
    assert any("INTEGER PRIMARY KEY" in plan for plan in plans)
    assert not any("TEMP B-TREE" in plan for plan in plans)
