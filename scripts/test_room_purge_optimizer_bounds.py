"""A06 and A07: selected purge and optimizer populations, not discarded projections."""
import pytest

from test_room_session_selection_bounds import session_world
from engine.optimizer.schema import ensure as ensure_optimizer
import engine.room as room_module


def test_neon_capture_selects_engine_and_rowed_purges_before_projection(session_world, monkeypatch):
    import oc_history
    room, populations = session_world
    with room.store.write("purge") as tx:
        for number in range(5000):
            target = f"foreign:neon-{number}" if number % 2 else f"other-{number}"
            engine = "antigravity" if number % 2 else "claude"
            tx.execute("INSERT INTO purges(target, engine, state) VALUES (?, ?, 'withdrawn')", (target, engine))
        for target in populations["antigravity"]:
            tx.execute("INSERT INTO purges(target, engine, state) VALUES (?, 'antigravity', 'withdrawn')",
                       (target,))
    projected, plans = [], []
    project, sql_read = room._project_purge, room._sql_read

    def projection(row):
        projected.append(row["target"])
        return project(row)

    def sql(sql, args=(), **kwargs):
        if sql.startswith("SELECT * FROM purges INDEXED BY purges_active_idx"):
            plans.extend(row["detail"] for row in sql_read("EXPLAIN QUERY PLAN " + sql, args, **kwargs))
        return sql_read(sql, args, **kwargs)

    monkeypatch.setattr(room, "_project_purge", projection)
    monkeypatch.setattr(room, "_sql_read", sql)
    result = oc_history._neon_inventory_from_room(room)
    assert {sid for sid, _ in result} == populations["antigravity"]
    assert set(projected) == populations["antigravity"] and len(projected) == 205
    assert plans and all("purges_active_idx" in plan for plan in plans)
    with room.store.read_snapshot() as tx:
        page = room.purges_active(engine="antigravity", rowed_only=True, limit=3, tx=tx)
        assert page["ok"] and len(page["items"]) == 3 and page["has_more"]
        next_page = room.purges_active(engine="antigravity", rowed_only=True,
                                      limit=3, cursor=page["next_cursor"], tx=tx)
        assert page["items"][-1]["target"] < next_page["items"][0]["target"]
        assert len(room.purges_active(limit=500, tx=tx)["items"]) == 500


def test_optimizer_selects_exact_codebook_rows_before_session_projection(session_world, monkeypatch):
    import oc_optimizer
    room, _ = session_world
    ensure_optimizer(room.store)
    program = "[ap:OPT001]"
    with room.store.write("state") as tx:
        tx.execute("INSERT INTO programs(id, kind, lifecycle, title) VALUES (?, 'full', 'open', 'Optimizer')",
                   (program,))
        for number in range(5000):
            tx.execute("INSERT INTO sessions(id, engine, role, program, live_state, started_at, last_activity_at, "
                       "holds_seat, covered_seq, close_on_done, row) "
                       "VALUES (?, 'opencode', 'worker', ?, 'running', 1, 1, 0, 0, 0, 'OTHER')",
                       (f"running-noise-{number:05}", program))
        for sid, row in [("clock", oc_optimizer.ROW), ("tower", oc_optimizer.TOWER_ROW),
                         ("veto", oc_optimizer.VETO_ROW)]:
            tx.execute("INSERT INTO sessions(id, engine, role, program, live_state, started_at, last_activity_at, "
                       "holds_seat, covered_seq, close_on_done, row) "
                       "VALUES (?, 'opencode', 'worker', ?, 'running', 1, 1, 0, 0, 0, ?)", (sid, program, row))
    projected, plans = [], []
    project, sql_read = room._project_session_view, room._sql_read

    def projection(row, **kwargs):
        projected.append(row["id"])
        return project(row, **kwargs)

    def sql(sql, args=(), **kwargs):
        if sql.startswith("SELECT * FROM sessions WHERE"):
            plans.extend(row["detail"] for row in sql_read("EXPLAIN QUERY PLAN " + sql, args, **kwargs))
        return sql_read(sql, args, **kwargs)

    monkeypatch.setattr(room, "_project_session_view", projection)
    monkeypatch.setattr(room, "_sql_read", sql)
    result = oc_optimizer.program_status(program, 2, room=room)
    assert [row["id"] for row in result["open_clock_passes"]] == ["clock"]
    assert [row["id"] for row in result["open_towers"]] == ["tower"]
    assert [row["id"] for row in result["open_vetoes"]] == ["veto"]
    assert projected == ["clock", "tower", "veto"]
    assert any("idx_sessions_program" in plan for plan in plans)
    assert room.running_sessions(program=program, rows=[], live=False)["items"] == []
    assert room.running_sessions(program=program, rows=["' OR 1=1 --"], live=False)["items"] == []
    assert len(room.running_sessions(program=program, live=False)["items"]) == 5003
