"""A28: request-candidate selection asks Room for the actual winner, not a run history."""
from types import SimpleNamespace

import pytest

from test_room_session_selection_bounds import session_world
from engine.prog.boom import Boom
import engine.room as room_module
import oc_view_run

PROGRAM_UUID = "12345678-1234-1234-1234-123456789abc"
CONFIG = {"model": "fixture-model", "effort": "high", "policy": "fixture-policy"}


@pytest.mark.parametrize("active,refresh", [(True, False), (True, True), (False, False), (False, True)])
def test_boom_request_projects_only_active_or_recoverable_winner(session_world, monkeypatch, active, refresh):
    room, _ = session_world
    Boom.ensure(room.store)
    Boom(room.store).register_program(PROGRAM_UUID, "[ap:BOOM01]", aliases=["[ap:BOOM01]"])
    with room.store.write("prog") as tx:
        def insert(sid, key, state, at, *, model=CONFIG["model"], writer="none", generation=None):
            tx.execute("INSERT INTO prog_boom_runs(run_id, program_uuid, program, account_key, is_standing, "
                       "request_sha256, mode, kind, state, config_model, config_effort, config_policy, "
                       "writer_state, generation_sha256, started_at, updated_at) "
                       "VALUES (?, ?, '[ap:BOOM01]', ?, 0, 'fixture-request', 'summary', 'full', ?, ?, ?, ?, ?, ?, ?, ?)",
                       (sid, PROGRAM_UUID, key, state, model, CONFIG["effort"], CONFIG["policy"],
                        writer, generation, at, at))
        for number in range(5000):
            insert(f"noise-{number:05}", "other" if number % 2 else "requested", "ready", 1000 + number,
                   model="other" if number % 2 == 0 else CONFIG["model"])
        insert("recovery-older", "requested", "failed", 10, writer="completed", generation="kept-hash")
        insert("recovery-newer", "requested", "failed", 20, writer="completed", generation="kept-hash")
        insert("failed-empty", "requested", "failed", 30, writer="completed", generation="")
        if active:
            insert("active", "requested", "queued", 1)
    projected, plans = [], []
    project, sql_read = room_module._project_boom_run, room._sql_read

    def projection(row, **kwargs):
        projected.append(row["run_id"])
        return project(row, **kwargs)

    def sql(statement, args=(), **kwargs):
        if statement.startswith("SELECT * FROM prog_boom_runs"):
            plans.extend(row["detail"] for row in sql_read("EXPLAIN QUERY PLAN " + statement, args, **kwargs))
        return sql_read(statement, args, **kwargs)

    monkeypatch.setattr(room_module, "_project_boom_run", projection)
    monkeypatch.setattr(room, "_sql_read", sql)
    answer = oc_view_run._eligible_run(SimpleNamespace(program_uuid=PROGRAM_UUID), "requested", CONFIG,
                                       refresh=refresh, room=room)
    expected = "active" if active else None if refresh else "recovery-newer"
    assert (answer["runId"] if answer else None) == expected
    assert projected == ([expected] if expected else [])
    assert any("prog_boom_runs_one_active" in plan for plan in plans)
    if not active and not refresh:
        assert any("prog_boom_runs_account_started" in plan for plan in plans)
