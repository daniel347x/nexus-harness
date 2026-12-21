"""Focused failing-first proofs for A17, A18 and the memory A24 Room selection.

Each proof uses a real private Store, the real Room owner selectors and real projection
instrumentation.  The separate V1 HistoryReader._source proof lives in transcription-pane.
"""
from __future__ import annotations

import asyncio
import importlib
import pkgutil
from types import SimpleNamespace

import pytest

from engine.room import Room
from engine.store import Store


def _private_store() -> Store:
    store = Store.memory()
    import engine

    modules = []
    for info in pkgutil.iter_modules(engine.__path__):
        try:
            module = importlib.import_module(f"engine.{info.name}.schema")
        except ImportError:
            continue
        if hasattr(module, "ensure"):
            modules.append(module)
    pending = modules
    for _ in range(len(pending) + 1):
        failed = []
        for module in pending:
            try:
                module.ensure(store)
            except Exception:  # noqa: BLE001 - retry dependency ordering
                failed.append(module)
        if not failed or len(failed) == len(pending):
            break
        pending = failed
    assert not failed, failed
    from engine import prog as prog_package

    prog_package.ensure(store)
    return store


@pytest.fixture(autouse=True)
def _offline_native(monkeypatch):
    import engine.room as room_mod

    monkeypatch.setattr(room_mod, "_read_opencode_active", lambda: set())
    monkeypatch.setattr(
        room_mod,
        "_read_opencode_live_state",
        lambda *_a, **_k: {
            "idle_since": None,
            "tokens": None,
            "live_context": None,
            "last_turn_outcome": None,
        },
    )
    monkeypatch.setattr(room_mod, "_read_claude_turn", lambda _row, _process: "running")


def _seed_stopped_sessions(store: Store, count: int = 5000) -> None:
    with store.write("state") as tx:
        tx.executemany(
            "INSERT INTO sessions(id, engine, role, program_kind, holds_seat, covered_seq, "
            "close_on_done, live_state, started_at, last_activity_at) "
            "VALUES (?, 'opencode', 'worker', 'freestanding', 0, 0, 0, 'stopped', 1, -1)",
            [(f"unrelated-{number:05}",) for number in range(count)],
        )


def _seed_programs(store: Store, programs) -> None:
    with store.write("state") as tx:
        tx.executemany(
            "INSERT INTO programs(id, kind, title, lifecycle, sealed_at, started_at) "
            "VALUES (?, ?, ?, ?, ?, 10)",
            list(programs),
        )


def _instrument_program_projection(room, monkeypatch):
    programs_calls = []
    projected = []
    original_programs = room.programs
    original_project = room._project_program_row

    def record_programs(*args, **kwargs):
        programs_calls.append(kwargs)
        return original_programs(*args, **kwargs)

    def record_project(row, *args, **kwargs):
        projected.append(row["id"])
        return original_project(row, *args, **kwargs)

    monkeypatch.setattr(room, "programs", record_programs)
    monkeypatch.setattr(room, "_project_program_row", record_project)
    return programs_calls, projected


def _simulate_program_sql(store: Store, sql_calls) -> None:
    plans = [
        " ".join(str(row["detail"]) for row in store.read("EXPLAIN QUERY PLAN " + sql, args))
        for sql, args in sql_calls
        if "FROM programs" in sql
    ]
    assert plans
    for plan in plans:
        assert "SEARCH programs" in plan or "USING INDEX" in plan
        assert "SCAN programs" not in plan


def test_load_programs_explicit_only_omits_inventory_and_projects_only_requested(monkeypatch):
    """A17: explicit only_programs defines the population; no general program inventory is read."""
    import oc_sessions as sessions_mod

    with _private_store() as store:
        _seed_stopped_sessions(store)
        programs = [("[ap:SEL001]", "full", "Selected program", "open", None)]
        programs += [(f"[ap:O{number:05}]", "full", f"Open {number}", "open", None) for number in range(150)]
        programs += [(f"[ap:S{number:05}]", "full", f"Sealed {number}", "sealed", 100.0) for number in range(5000)]
        _seed_programs(store, programs)
        room = Room.over(store)
        programs_calls, projected = _instrument_program_projection(room, monkeypatch)
        exact_calls = []
        for name in ("program", "seat", "running_sessions", "reports"):
            original = getattr(room, name)

            def wrapped(*args, _original=original, _name=name, **kwargs):
                exact_calls.append((_name, args, kwargs))
                return _original(*args, **kwargs)

            monkeypatch.setattr(room, name, wrapped)
        sql_calls = []
        original_sql_read = room._sql_read

        def capture_sql(sql, args=(), *, tx=None):
            sql_calls.append((sql, tuple(args)))
            return original_sql_read(sql, args, tx=tx)

        monkeypatch.setattr(room, "_sql_read", capture_sql)

        result, rest, _states, _rows = sessions_mod.load_programs_from_room(
            room, [], ["[ap:SEL001]"], live=False
        )

        assert len(projected) == 1 and projected[0] == "[ap:SEL001]"
        assert programs_calls == []
        assert [p.core for p in result] == ["SEL001"]
        assert result[0].name == "Selected program"
        assert rest == []
        exact_names = {name for name, _args, _kwargs in exact_calls}
        assert {"program", "seat", "running_sessions", "reports"} <= exact_names
        _simulate_program_sql(store, sql_calls)


def test_load_programs_inventory_pages_open_only_and_keeps_grouped_native(monkeypatch):
    """A17: the open inventory is paged by lifecycle=open and still unions a native grouped program."""
    import oc_sessions as sessions_mod

    with _private_store() as store:
        _seed_stopped_sessions(store)
        open_ids = [f"[ap:O{number:05}]" for number in range(150)]
        sealed_ids = [f"[ap:S{number:05}]" for number in range(5000)]
        programs = [("[ap:GRP001]", "full", "Grouped sealed", "sealed", 100.0)]
        programs += [(pid, "full", f"Open {pid}", "open", None) for pid in open_ids]
        programs += [(pid, "full", f"Sealed {pid}", "sealed", 100.0) for pid in sealed_ids]
        _seed_programs(store, programs)
        with store.write("state") as tx:
            tx.execute(
                "INSERT INTO sessions(id, engine, role, program, program_kind, holds_seat, covered_seq, "
                "close_on_done, live_state, started_at, last_activity_at) "
                "VALUES ('ses_grouped', 'opencode', 'worker', '[ap:GRP001]', 'program', 0, 0, 0, "
                "'stopped', 10, 10)"
            )
        room = Room.over(store)
        programs_calls, projected = _instrument_program_projection(room, monkeypatch)
        sql_calls = []
        original_sql_read = room._sql_read

        def capture_sql(sql, args=(), *, tx=None):
            sql_calls.append((sql, tuple(args)))
            return original_sql_read(sql, args, tx=tx)

        monkeypatch.setattr(room, "_sql_read", capture_sql)
        native = [{"id": "ses_grouped", "title": "Grouped worker", "time": {"created": 1000, "updated": 2000}, "cost": 0}]

        result, rest, _states, _rows = sessions_mod.load_programs_from_room(room, native, live=False)

        cores = {p.core for p in result}
        assert set(projected) == set(open_ids) | {"[ap:GRP001]"}
        assert not any(pid in projected for pid in sealed_ids)
        assert cores == {"GRP001"}
        assert rest == []
        assert len(programs_calls) >= 2
        assert all(call.get("lifecycle") == "open" for call in programs_calls)
        assert all(call.get("include_sealed") is not True for call in programs_calls)
        _simulate_program_sql(store, sql_calls)


def test_history_sources_reads_labelled_history_without_program_inventory(monkeypatch):
    """A18: history_sources performs no program inventory read and projects no program row."""
    import oc_view_find
    import oc_view_now

    fake_history = {"HIST01": {"title": "Historical", "first": 1, "last": 2, "conversations": 1, "trimmed": 1}}
    monkeypatch.setattr(oc_view_find, "read_history", lambda: (fake_history, None))
    with _private_store() as store:
        _seed_stopped_sessions(store)
        programs = [("[ap:SEL001]", "full", "Selected", "open", None)]
        programs += [(f"[ap:S{number:05}]", "full", f"Sealed {number}", "sealed", 100.0) for number in range(5000)]
        _seed_programs(store, programs)
        room = Room.over(store)
        programs_calls, projected = _instrument_program_projection(room, monkeypatch)

        history, roots, problem = oc_view_now.history_sources(room=room)

        assert history == fake_history and problem is None
        assert roots == {}
        assert programs_calls == []
        assert projected == []


def test_history_rows_resolves_exact_room_programs_for_listed_and_added(monkeypatch):
    """A18: listed rows and the actually selected History additions get exact Room.program metadata only."""
    import oc_view_find
    import oc_view_now

    now = 1_800_000_000.0
    cut_ms = (now - 500) * 1000
    last_ms = (now - 100) * 1000
    listed1 = "[ap:LIST01]"
    listed2 = "[ap:LIST02]"
    added1 = "[ap:HIST01]"
    added2 = "[ap:HIST02]"
    fake_history = {
        "LIST01": {"title": "History fallback", "first": 10, "last": last_ms,
                   "conversations": 2, "trimmed": 2},
        "HIST01": {"title": "History added", "first": 10, "last": last_ms,
                   "conversations": 2, "trimmed": 2},
        "HIST02": {"title": "History sealed", "first": 20, "last": last_ms,
                   "conversations": 1, "trimmed": 1},
    }
    for number in range(1000):
        fake_history[f"[ap:X{number:05}]"] = {
            "title": f"Old {number}", "first": 1, "last": (now - 10_000) * 1000,
            "conversations": 1, "trimmed": 1,
        }
    monkeypatch.setattr(oc_view_find, "read_history", lambda: (fake_history, None))
    with _private_store() as store:
        _seed_stopped_sessions(store)
        programs = [
            (listed1, "full", "Listed exact title", "open", None),
            (listed2, "quick", "Listed sealed title", "sealed", 100.0),
            (added1, "full", "History added title", "open", None),
            (added2, "quick", "History sealed title", "sealed", 100.0),
        ]
        programs += [(f"[ap:O{number:05}]", "full", f"Open {number}", "open", None) for number in range(250)]
        programs += [(f"[ap:S{number:05}]", "full", f"Sealed {number}", "sealed", 100.0) for number in range(5000)]
        _seed_programs(store, programs)
        room = Room.over(store)
        programs_calls, projected = _instrument_program_projection(room, monkeypatch)
        rows = [
            oc_view_now.Row(("program", listed1), "program", listed1, "name unavailable", "finished",
                            "done", 0, [], None, None, None, None, [], False),
            oc_view_now.Row(("program", listed2), "program", listed2, "name unavailable", "finished",
                            "done", 0, [], None, None, None, None, [], False),
        ]
        window = oc_view_now.Window(sessions=[], status={}, status_ok=True,
                                    room={"room": room, "active": set()})

        result = oc_view_now.history_rows(rows, cut_ms, window, room=room)

        by_handle = {row.handle: row for row in result}
        allowed = {listed1, listed2, added1, added2}
        assert set(by_handle) == allowed
        assert by_handle[listed1].title == "Listed exact title"
        assert by_handle[listed2].title == "Listed sealed title"
        assert by_handle[added1].title == "History added title"
        assert by_handle[added2].title == "History sealed title"
        assert by_handle[added1].sealed is False
        assert by_handle[added2].sealed is True
        assert by_handle[added1].program_kind == "full"
        assert by_handle[added2].program_kind == "quick"
        assert by_handle[listed1].trimmed is True
        assert window.history == fake_history
        assert programs_calls == []
        assert set(projected) == allowed


def test_view_history_map_call_reads_zero_program_inventory(monkeypatch, capsys):
    """A18: the History-map-only oc_view caller never calls Room.programs or projects unrelated programs."""
    import oc_view
    import oc_view_find
    import oc_view_now

    program = "[ap:VIEW01]"
    fake_history = {
        "VIEW01": {"title": "View history", "first": 1_700_000_000_000,
                   "last": 1_799_999_900_000, "conversations": 1, "trimmed": 1},
        "OTHER1": {"title": "Other history", "first": 1_700_000_000_000,
                   "last": 1_799_999_900_000, "conversations": 1, "trimmed": 1},
    }
    monkeypatch.setattr(oc_view_find, "read_history", lambda: (fake_history, None))
    with _private_store() as store:
        _seed_stopped_sessions(store)
        programs = [(program, "full", "View selected", "open", None)]
        programs += [(f"[ap:O{number:05}]", "full", f"Open {number}", "open", None) for number in range(250)]
        programs += [(f"[ap:S{number:05}]", "full", f"Sealed {number}", "sealed", 100.0) for number in range(5000)]
        _seed_programs(store, programs)
        room = Room.over(store)
        programs_calls, projected = _instrument_program_projection(room, monkeypatch)
        args = SimpleNamespace(
            program=[program], full=False, no_modal=True, tags=[], tab=None, modal=None,
            recent=None, sid=[], title=[], lines=5, bytes=2000, workers=None,
            show_tools=False, no_workflowy=True, detail=False, conductors=3,
            finished=5, records=False,
        )

        rc = asyncio.run(oc_view.run_selected(args, room=room))

        assert rc == 0
        assert programs_calls == []
        assert set(projected) == {program}
        out = capsys.readouterr().out
        assert program in out and "kind full" in out


def _seed_message_rows(store: Store):
    sid = "cc-selected"
    other = "cc-other"
    expected_ids: dict[str, int] = {}
    expected_ids["u-root"] = 1
    rows = []
    next_id = 1

    def add(*, state, passed_to, native_id, carry_of=None, sender="job:fixture"):
        nonlocal next_id
        mid = next_id
        next_id += 1
        rows.append((
            mid, f"k-{mid}", "steer", sender, passed_to, "body", "now", "steer",
            1800000000.0, state, passed_to, native_id, 1, 1, 1800000001.0, mid, carry_of,
        ))
        return mid

    add(state="passed", passed_to=sid, native_id="u-root")
    for number in range(5000):
        add(state="passed", passed_to=sid, native_id=None)
    for number in range(5000):
        add(state="passed", passed_to=other, native_id=f"other-{number}")
    for number in range(450):
        native = f"u-{number:03d}"
        mid = add(state="passed", passed_to=sid, native_id=native)
        expected_ids[native] = mid
    add(state="passed", passed_to=sid, native_id="")
    for number in range(25):
        add(state="passed", passed_to=sid, native_id=f"u-carry-{number}", carry_of=1)
    for state, count in (("not known", 7), ("returned", 12), ("waiting", 3), ("passing", 1)):
        for number in range(count):
            native = f"u-{state.replace(' ', '-')}-{number}"
            mid = add(state=state, passed_to=sid, native_id=native)
            expected_ids[native] = mid
    with store.write("state") as tx:
        tx.executemany(
            'INSERT INTO messages(id, key, kind, sender, "to", body, wake, delivery, created_at, '
            "state, passed_to, native_id, generation, claims, passed_at, passed_seq, carry_of) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            rows,
        )
    return sid, expected_ids


def test_session_messages_by_native_id_selects_nonempty_noncarry_at_room(monkeypatch):
    """A24 memory: Room selects non-empty native ids with carry_of IS NULL before paging and projection."""
    import engine.room as room_mod
    from memory import manager_turns as mt

    with _private_store() as store:
        _seed_stopped_sessions(store)
        sid, expected_ids = _seed_message_rows(store)
        room = Room.over(store)
        observed = []
        original_project = room_mod._project_message

        def project(row):
            observed.append(row["id"])
            return original_project(row)

        monkeypatch.setattr(room_mod, "_project_message", project)
        message_calls = []
        original_messages = room.messages

        def capture_messages(*args, **kwargs):
            message_calls.append((args, kwargs))
            return original_messages(*args, **kwargs)

        monkeypatch.setattr(room, "messages", capture_messages)
        sql_calls = []
        original_sql_read = room._sql_read

        def capture_sql(sql, args=(), *, tx=None):
            sql_calls.append((sql, tuple(args)))
            return original_sql_read(sql, args, tx=tx)

        monkeypatch.setattr(room, "_sql_read", capture_sql)

        actual = mt.session_messages_by_native_id(room, sid)

        assert set(actual) == set(expected_ids)
        assert len(observed) == len(expected_ids)
        assert set(observed) == set(expected_ids.values())
        assert all(msg["native_id"] and msg["carry_of"] is None for msg in actual.values())
        assert actual["u-root"]["id"] == expected_ids["u-root"]
        assert len([call for call in message_calls if call[1].get("state") == "passed"]) >= 2
        assert all(
            call[1].get("native_id_required") == "nonempty" and call[1].get("is_carry") is False
            for call in message_calls
        )
        passed_sqls = [(sql, args) for sql, args in sql_calls if "FROM messages" in sql and "passed_to" in sql]
        assert passed_sqls
        for sql, args in passed_sqls:
            assert "native_id IS NOT NULL" in sql and "native_id != ''" in sql
            assert "carry_of IS NULL" in sql
            plan = " ".join(str(row["detail"]) for row in store.read("EXPLAIN QUERY PLAN " + sql, args))
            if "INDEXED BY idx_messages_passing_passed_to" in sql:
                assert "idx_messages_passing_passed_to" in plan
            else:
                assert "idx_messages_passed_to_state" in plan
            assert "SCAN messages" not in plan
