"""W5-B.9a: one central hold reader, truthful history, and immediate real-lift visibility.

All writes use private SQLite fixtures. The six production consumers retain their
real Room reads; only unrelated program notes, band observations and running counts
are replaced. No live service, Workflowy transport or allocator policy is exercised.
"""
from __future__ import annotations

import asyncio
import inspect
import json
import sqlite3
from types import SimpleNamespace

import pytest

from engine.alloc import Allocator, CoverageError
from engine.room import Room
from engine.store import Store
import oc_room

P, Q, R = "[ap:PROG01]", "[ap:PROG02]", "[ap:PROG03]"
NOW = 1800000000.0


@pytest.fixture
def authority(tmp_path, monkeypatch):
    """The real writer and a resident read-only Room on one private WAL database."""
    folder = tmp_path / "engine"
    monkeypatch.setenv("OC_ENGINE_DIR", str(folder))
    monkeypatch.setenv("OC_TEST_ISOLATION", "1")
    monkeypatch.setenv("OC_ENGINE_SENDS", "off")
    path = folder / "engine.sqlite3"
    with Store.open(path, create=True) as store:
        writer = Allocator(store)
        for program in (P, Q):
            writer.create_queue_entry(queue_key=program, program=program, words="Private program",
                                      now=NOW)
        with Store.reader(path) as reader:
            yield SimpleNamespace(store=store, writer=writer, path=path,
                                  room=Room.over(reader, clock=lambda: NOW))


def create_hold(case, hold_id, program=P, *, held_at=NOW, **extra):
    return case.writer.create_hold(
        hold_id=hold_id, queue_key=program, program=program, owner_kind="dan",
        held_at=held_at, release_kind="manual", reason_text="Wait for the named blocker",
        blockers=[R], now=NOW, **extra)


def holds_cli(room, *argv):
    args = oc_room.parser().parse_args(["allocator", "holds", *argv, "--json"])
    return oc_room.dispatch(room, args)


@pytest.fixture
def mixed_holds(authority):
    """Both programs have active, manually lifted and automatically released history."""
    case = authority
    expected = {}
    for program, suffix in ((P, "p"), (Q, "q")):
        lifted = f"lifted-{suffix}"
        create_hold(case, lifted, program, held_at=NOW + 3)
        case.writer.lift_hold(hold_id=lifted, now=NOW + 4, updated_by="manager")
        released = f"released-{suffix}"
        create_hold(case, released, program, held_at=NOW + 2, state="released",
                    released_at=NOW + 4, released_by="allocator")
        active = f"active-{suffix}"
        create_hold(case, active, program, held_at=NOW + 1)
        expected.update({lifted: ("lifted", program), released: ("released", program),
                         active: ("active", program)})
    return case, expected


@pytest.mark.parametrize("kwargs", [{}, {"active_only": True}, {"active_only": False}],
                         ids=["default", "active only", "all holds"])
@pytest.mark.parametrize("program", [None, P, Q, "PROG01", R])
def test_both_polarities_scope_order_blockers_and_exact_envelope(mixed_holds, kwargs, program):
    case, expected = mixed_holds
    scoped = P if program == "PROG01" else program
    selected = [hold_id for hold_id, (state, owner) in expected.items()
                if (scoped is None or owner == scoped) and
                (not kwargs.get("active_only", True) or state == "active")]
    # Different timestamps prove descending time; paired program rows prove the ID tie-break.
    selected.sort(key=lambda hold_id: (
        -({"lifted": 3, "released": 2, "active": 1}[expected[hold_id][0]]), hold_id))
    trace = []
    case.room.store.db.set_trace_callback(trace.append)
    answer = case.room.allocator_holds(program=program, **kwargs)
    rows = answer["items"]
    assert [row["hold_id"] for row in rows] == selected
    assert [(row["state"], row["program"], row["blockers"]) for row in rows] == [
        (*expected[hold_id], [R]) for hold_id in selected]
    assert answer == {
        "ok": True, "as_of": NOW, "coverage": {"store": "ok", "allocator": "ok"},
        "stale": [], "data": {"count": len(rows), "items": rows}, "items": rows,
        "has_more": False, "next_cursor": None, "error": None,
    }
    sql = [statement.strip().upper() for statement in trace]
    assert sql.count("BEGIN DEFERRED") == sql.count("COMMIT") == 1
    assert not any(statement.startswith(("INSERT", "UPDATE", "DELETE", "CREATE", "ALTER",
                                         "DROP", "REPLACE", "BEGIN IMMEDIATE")) for statement in sql)
    signature = inspect.signature(Room.allocator_holds)
    assert list(signature.parameters) == ["self", "program", "active_only"]
    assert signature.parameters["active_only"].default is True
    assert signature.parameters["program"].kind == inspect.Parameter.KEYWORD_ONLY


def test_hold_rows_and_blockers_use_the_same_snapshot(authority, monkeypatch):
    case = authority
    create_hold(case, "snapshot")
    original = case.room.store.read
    changed = []

    def interleave(sql, args=()):
        rows = original(sql, args)
        if "SELECT * FROM alloc_holds" in sql and not changed:
            with case.store.write("alloc") as tx:
                tx.execute("DELETE FROM alloc_hold_blockers WHERE hold_id='snapshot'")
                tx.execute("INSERT INTO alloc_hold_blockers VALUES ('snapshot', ?)", (Q,))
            changed.append(True)
        return rows

    monkeypatch.setattr(case.room.store, "read", interleave)
    assert case.room.allocator_holds()["items"][0]["blockers"] == [R]
    assert changed == [True]
    assert case.room.allocator_holds()["items"][0]["blockers"] == [Q]


@pytest.mark.parametrize("consumer", [
    "switchboard", "compile", "statements", "posture", "queue", "room CLI",
])
def test_real_lift_clears_every_production_consumer(authority, monkeypatch, tmp_path, consumer):
    import oc_allocator_compile as compiler
    import oc_allocator_queue as queue
    import oc_allocator_statements as statements
    import oc_posture
    import oc_seat_posture as posture
    import oc_view_research
    from engine.switchboard import admission

    case = authority
    create_hold(case, "real-lift")
    create_hold(case, "other-program", Q)
    case.writer.set_policy(P, lines_cap=2, source="seed", updated_by="fixture")
    monkeypatch.setattr(posture, "neon_validation_closed", lambda: None)
    monkeypatch.setattr(posture, "seat_model", lambda agent: "openai/gpt-6.1-sol#xhigh")
    monkeypatch.setattr(posture, "call_families", lambda: {"openai": "chatgpt"})
    monkeypatch.setattr(posture, "read_bands", lambda: ({"chatgpt": "cold"}, "fixture", None))
    monkeypatch.setattr(oc_view_research, "company_facing", lambda program: False)
    monkeypatch.setattr(admission, "_lines", lambda *args: (2, ["implementer"]))
    monkeypatch.setattr(admission, "_running", lambda *args: 0)

    async def program_notes(*args):
        return {"policy": {}, "cast": []}

    monkeypatch.setattr(statements, "_program", program_notes)
    agents = tmp_path / "agents"
    agents.mkdir()

    def held():
        if consumer == "switchboard":
            allowed, why = admission.read({"program": P, "agent": "quick-sol61-xhigh"})
            if not allowed:
                assert "the allocator holds" in why, why
            return not allowed
        if consumer == "compile":
            answer = compiler.compile_from_room(agents_dir=agents)
            return next(row["hold"] for row in answer["programs"] if row["program"] == P)
        if consumer == "statements":
            answer = asyncio.run(statements.read(None, {}, now=NOW))
            return next(row["hold"] for row in answer["queue"]["entries"] if row["program"] == P)
        if consumer == "posture":
            answer, source, error = oc_posture.read_queue_from_room()
            assert source == "engine.sqlite3" and error is None
            return next(row["held"] for row in answer["entries"] if row["program"] == P)
        if consumer == "queue":
            entry, hold = queue._read_entry(P)
            assert entry["program"] == P
            return hold is not None
        return holds_cli(case.room, "check", P)["data"]["held"]

    assert held() is True
    if consumer == "room CLI":
        lifted = holds_cli(case.room, "lift", "real-lift")["data"]
    else:
        lifted = case.writer.lift_hold(hold_id="real-lift", now=NOW + 1, updated_by="manager")
    assert lifted["state"] == "lifted" and lifted["released_at"] is not None
    assert held() is False
    assert case.room.allocator_holds(program=P)["items"] == []
    assert [row["hold_id"] for row in case.room.allocator_holds()["items"]] == ["other-program"]
    assert holds_cli(case.room, "list", P)["items"] == []
    assert holds_cli(case.room, "list", P, "--all")["items"][0]["state"] == "lifted"


@pytest.mark.parametrize("action", ["list", "get"])
@pytest.mark.parametrize("all_holds", [False, True])
def test_cli_list_and_get_preserve_both_polarities(mixed_holds, action, all_holds):
    case, expected = mixed_holds
    answer = holds_cli(case.room, action, P, *(["--all"] if all_holds else []))
    wanted = {hold_id for hold_id, (state, program) in expected.items()
              if program == P and (all_holds or state == "active")}
    assert {row["hold_id"] for row in answer["items"]} == wanted


def test_check_refuses_all_before_reading_and_forces_active_only(authority, monkeypatch):
    calls = []
    room = authority.room

    def holds(**kwargs):
        calls.append(kwargs)
        return room._answer(items=[], coverage={"allocator": "ok"})

    monkeypatch.setattr(room, "allocator_holds", holds)
    assert holds_cli(room, "check", P)["data"]["held"] is False
    assert calls == [{"program": P, "active_only": True}]
    calls.clear()
    with pytest.raises(ValueError, match="--all is not valid with allocator holds check"):
        holds_cli(room, "check", P, "--all")
    assert calls == []


@pytest.mark.parametrize("json_mode", [False, True], ids=["text", "JSON"])
def test_cli_main_refuses_check_all_cleanly(authority, capsys, json_mode):
    rc = oc_room.main(["allocator", "holds", "check", P, "--all",
                       "--db", str(authority.path), *(["--json"] if json_mode else [])])
    output = capsys.readouterr()
    assert rc == 2 and output.err == ""
    assert "--all is not valid with allocator holds check" in output.out
    if json_mode:
        assert json.loads(output.out)["error"]["code"] == "invalid_argument"


@pytest.mark.parametrize("active_only", [True, False])
@pytest.mark.parametrize("admitted", ["absent", "unimported", "empty"])
def test_empty_admitted_is_distinct_from_missing_coverage(tmp_path, admitted, active_only):
    path = tmp_path / "coverage.sqlite3"
    with Store.open(path, create=True) as store:
        if admitted != "absent":
            Allocator(store)
        if admitted == "unimported":
            with store.write("alloc") as tx:
                tx.execute("UPDATE alloc_look_state SET imported_w6_at=NULL WHERE scope='*'")
    with Store.reader(path) as reader:
        room = Room.over(reader, clock=lambda: NOW)
        if admitted == "empty":
            answer = room.allocator_holds(active_only=active_only)
            assert answer["items"] == [] and answer["data"] == {"count": 0, "items": []}
            assert answer["coverage"] == {"store": "ok", "allocator": "ok"}
            assert answer["error"] is None
        else:
            with pytest.raises(CoverageError, match=(
                    "extended tables" if admitted == "absent" else "w6_cutover_import_required")):
                room.allocator_holds(active_only=active_only)


@pytest.mark.parametrize("active_only", [True, False])
@pytest.mark.parametrize("resident", [False, True], ids=["fresh reader", "resident reader"])
def test_reader_floor_preserves_unknown_envelope_before_domain_sql(authority, resident, active_only):
    case = authority
    create_hold(case, "fenced")
    with case.store.write("engine") as tx:
        tx.execute("UPDATE engine_schema SET min_reader_version=999 WHERE name='alloc'")
    with Store.reader(case.path) as fresh:
        room = case.room if resident else Room.over(fresh, clock=lambda: NOW)
        domain_reads = []

        def authorize(action, table, column, database, source):
            if action == sqlite3.SQLITE_READ and table not in ("engine_schema", "sqlite_master"):
                domain_reads.append((table, column))
                return sqlite3.SQLITE_DENY
            return sqlite3.SQLITE_OK

        room.store.db.set_authorizer(authorize)
        try:
            answer = room.allocator_holds(active_only=active_only)
            assert answer["data"] == {"state": "unknown"} and answer["items"] is None
            assert answer["coverage"] == {"store": "stale_build"}
            assert answer["error"]["code"] == "unknown_coverage" and answer["stale"]
            assert oc_room.exit_code(answer, "allocator") == 75
            assert holds_cli(room, "check", P) == answer
            assert domain_reads == []
        finally:
            room.store.db.set_authorizer(None)
