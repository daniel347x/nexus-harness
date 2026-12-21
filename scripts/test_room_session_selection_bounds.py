"""A02–A05: real consumers select role and engine before Room projects birth/window rows."""
from datetime import datetime, timezone
from types import SimpleNamespace
import sys
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parent
for directory in (SCRIPTS, SCRIPTS.parent / "transcription-pane"):
    if str(directory) not in sys.path:
        sys.path.insert(0, str(directory))

import engine.room as room_module
from engine.state import schema
from engine.purge.schema import ensure as ensure_purge
from engine.prog.reports import ensure as ensure_reports
from engine.store import Store


@pytest.fixture
def session_world(tmp_path, monkeypatch):
    store = Store.memory()
    schema.ensure(store)
    ensure_purge(store)
    ensure_reports(store)
    populations = {"fork": set(), "claude": set(), "antigravity": set()}
    with store.write("state") as tx:
        rows = [(f"noise-{n:05}", "opencode", "worker", None) for n in range(5000)]
        for n in range(203):
            sid = f"fork-{n:03}"
            populations["fork"].add(sid)
            rows.append((sid, "opencode", "manager_fork", f"[ap:F{n:05}]"))
        for engine in ("claude", "antigravity", "opencode"):
            for n in range(205):
                sid = f"{engine}-{n:03}"
                if engine in populations:
                    populations[engine].add(sid)
                rows.append((sid, engine, "manager", None))
        for sid, engine, role, socket in rows:
            tx.execute("INSERT INTO sessions(id, engine, role, socket, live_state, started_at, last_activity_at, "
                       "holds_seat, covered_seq, close_on_done) "
                       "VALUES (?, ?, ?, ?, 'stopped', 1, 1, 0, 0, 0)", (sid, engine, role, socket))
    import history_archive
    import oc_history_settings
    monkeypatch.setattr(history_archive, "DEFAULT_DB", tmp_path / "absent-history.sqlite3", raising=False)
    monkeypatch.setattr(oc_history_settings, "load",
                        lambda: SimpleNamespace(archive_path=tmp_path / "absent-history.sqlite3"))
    yield room_module.Room.over(store), populations
    store.close()


@pytest.mark.parametrize("consumer", ["view", "find", "human", "memory_born", "memory_overlap", "neon", "claude_birth"])
def test_consumer_selects_session_population_before_projection(session_world, monkeypatch, consumer):
    room, populations = session_world
    projected, plans = [], []
    core = room_module._project_session_core
    sql_read = room._sql_read

    def project(row):
        projected.append(row["id"])
        return core(row)

    def sql(sql, args=(), **kwargs):
        if sql.startswith("SELECT * FROM sessions") and "started_at" in sql:
            plans.extend(row["detail"] for row in sql_read("EXPLAIN QUERY PLAN " + sql, args, **kwargs))
        return sql_read(sql, args, **kwargs)

    monkeypatch.setattr(room_module, "_project_session_core", project)
    monkeypatch.setattr(room, "_sql_read", sql)
    if consumer == "view":
        import oc_view
        result = oc_view._fork_sockets_from_room_and_history(room=room)
        assert result == {f"[ap:F{n:05}]" for n in range(203)}
        wanted = populations["fork"]
    elif consumer == "find":
        import oc_view_find
        result = oc_view_find.room_fork_results(room=room)
        assert set(result) == {f"F{n:05}" for n in range(203)}
        wanted = populations["fork"]
    elif consumer == "human":
        import oc_human
        result = oc_human._room_fork_pages(room)
        assert {row.session_id for row in result} == populations["fork"]
        wanted = populations["fork"]
    elif consumer.startswith("memory_"):
        from memory.manager_turns import _discover_room_managers
        result = _discover_room_managers(room, since_ms=0, until_ms=2000,
                                         use_born=consumer == "memory_born", limit=17)
        wanted = populations["claude"] | populations["antigravity"]
        assert {row["id"] for row in result} == wanted
    elif consumer == "neon":
        import oc_view_now
        result = oc_view_now.agy_inventory(cut_ms=0, room=room)
        wanted = populations["antigravity"]
        assert set(result["status_map"]) == wanted
    else:
        import oc_claude_usage

        class BirthOnly:
            """Expose the retained birth arm while delegating every read to the real Room."""
            def __getattr__(self, name):
                if name == "sessions_overlapping":
                    raise AttributeError(name)
                return getattr(room, name)

        result = oc_claude_usage._collect_room_claude_sessions(
            BirthOnly(), datetime.fromtimestamp(0, timezone.utc), datetime.fromtimestamp(2, timezone.utc))
        wanted = populations["claude"]
        assert {row["id"] for row in result} == wanted
    assert set(projected) == wanted
    assert len(projected) == len(wanted)
    assert any("idx_sessions_started_at" in plan or "idx_sessions_stopped_activity" in plan for plan in plans)


def test_birth_role_engine_filters_compose_with_keyset_and_snapshot(session_world):
    room, populations = session_world
    with room.store.read_snapshot() as tx:
        ids, cursor = [], None
        while True:
            answer = room.sessions_born(0, 2, role="manager", engine="claude", limit=7, cursor=cursor, tx=tx)
            assert answer["ok"], answer
            ids.extend(row["id"] for row in answer["items"])
            if not answer["has_more"]:
                break
            cursor = answer["next_cursor"]
        assert set(ids) == populations["claude"] and len(ids) == 205
        assert len(room.sessions_born(0, 2, tx=tx, limit=10000)["items"]) == 5818
        assert room.sessions_born(0, 2, role="' OR 1=1 --", tx=tx)["items"] == []


def test_exact_history_program_join_preserves_valid_non_six_character_handles(session_world, monkeypatch):
    import oc_view_find
    import oc_view_now
    room, _ = session_world
    with room.store.write("state") as tx:
        tx.execute("INSERT INTO programs(id, kind, lifecycle, title) "
                   "VALUES ('[ap:LONGCORE7]', 'full', 'open', 'An exact stored identity')")
    monkeypatch.setattr(oc_view_find, "read_history", lambda: ({}, None))
    _, roots, _ = oc_view_now.history_sources(room=room, cores=["[ap:LONGCORE7]"])
    assert roots["LONGCORE7"]["title"] == "An exact stored identity"
