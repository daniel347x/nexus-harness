"""Immutable W4-E guard acceptance, [ap:HO3JKL] rev 2, §6.5 and §9.1."""
from __future__ import annotations

import inspect
import json
from pathlib import Path

import pytest

from engine.meta import index
from engine.room import Room
from engine.store import FILE_NAME


def _invoke_guard_test(function, tmp_path, monkeypatch):
    """Run the contract-named test entry point using its ordinary pytest fixture arguments."""
    tmp_path.mkdir(parents=True, exist_ok=True)
    supplied = {"tmp_path": tmp_path, "monkeypatch": monkeypatch}
    signature = inspect.signature(function)
    required = {name for name, parameter in signature.parameters.items()
                if parameter.default is inspect.Parameter.empty}
    assert required <= supplied.keys(), f"The SQL guard needs unsupported fixtures: {sorted(required - supplied.keys())}"
    return function(**{name: supplied[name] for name in signature.parameters if name in supplied})


def _bulk_world(tmp_path, monkeypatch, count):
    from test_engine_program_summaries import W4EWorld

    world = W4EWorld(tmp_path, monkeypatch, programs=count, members=2)
    handle, socket = world.handles[0], world.sockets[0]
    # Exactly N members on the selected program/socket, while the overall inventory
    # still spans N programs and 2N sessions (both batches stay below 500).
    with world.store.write("meta") as tx:
        for sid in world.ids[:count]:
            row = index.session(world.store, sid)
            card = {**row["facts"]["card1"]}
            card["identity"] = {**card["identity"], "program": handle, "socket": socket}
            index.put_sessions(tx, [{**row, "program": handle, "socket": socket,
                                      "facts": {**row["facts"], "card1": card}}])
        for number, sid in enumerate(world.ids[:count]):
            tx.execute(
                "INSERT INTO meta_session_closes(session_id,generation,close_id,mode,decider,admitted_at,state) "
                "VALUES (?,0,?,'operator',?,?,'released')",
                (sid, f"close-{number}", json.dumps({"kind": "dan", "ref": None, "attested": True}),
                 world.clock() - number))
    with world.store.write("seats") as tx:
        tx.execute("DELETE FROM seats_tenures WHERE scope=?", (f"program:{handle}",))
        tx.executemany(
            "INSERT INTO seats_tenures(scope,role,number,sub_ordinal,title,session,backend,state,"
            "started_at,ended_at,ending,source) VALUES (?,'conductor',?,'',?,?,'opencode',?,?,?,?, 'backfill')",
            [(f"program:{handle}", number + 1, f"Conductor {number + 1}",
              f"ses_pruned_trace{number}", "ended", world.clock() - 1000,
              world.clock() - 900, "ended") for number in range(count - 1)] +
            [(f"program:{handle}", count, f"Conductor {count}", world.ids[0], "open",
              world.clock() - 800, None, None)])
    assert len(index.sessions(world.store, program=handle)) == count
    assert len(index.sessions(world.store, socket=socket)) == count
    assert world.step()["errors"] == []
    return world


def _queries(world):
    handle, socket = world.handles[0], world.sockets[0]
    return {
        "programs": lambda: world.room.programs(limit=200, include_sealed=True),
        "program, index only": lambda: world.room.program(handle, sessions=True, index_only=True, limit=200),
        "program, ordinary": lambda: world.room.program(handle, sessions=True, index_only=False, limit=200),
        "program, history": lambda: world.room.program(handle, sessions=True, index_only=False,
                                                     include_history=True, limit=200),
        "sessions": lambda: world.room.sessions(limit=200),
        "sessions by ID": lambda: world.room.sessions_by_id(world.ids),
        "socket": lambda: world.room.socket(socket, limit=200),
        "tenures": lambda: world.room.tenures(handle, limit=200),
        "closes": lambda: world.room.closes(limit=200),
    }


def _assert_constant(small, large, label):
    assert len(large) - len(small) == 0, (label, len(small), len(large), small, large)
    small_schema = sum("sqlite_master" in sql.lower() for sql in small)
    large_schema = sum("sqlite_master" in sql.lower() for sql in large)
    assert large_schema <= 2 and large_schema <= small_schema, (label, small_schema, large_schema)


def test_sql_trace_o1_query_guard_all_seven_bulk_room_methods(tmp_path, monkeypatch):
    """The real trace helper and production guard must detect per-row SQL, not merely count API calls."""
    import test_engine_guards as guards
    from test_engine_program_summaries import assert_read_only, require_core

    guard = getattr(guards, "test_w4e_bulk_room_listings_are_o1_sql", None)
    assert callable(guard), "The contract's seven-method SQLite trace guard is unbuilt"
    trace = getattr(guards, "trace_sql_count", None)
    assert callable(trace), "W4-E requires a real set_trace_callback trace helper"
    require_core()
    small = _bulk_world(tmp_path / "small", monkeypatch, 5)
    large = _bulk_world(tmp_path / "large", monkeypatch, 100)
    try:
        assert small.room.store.read_only and large.room.store.read_only
        _, probe = trace(small.room, lambda: small.room.store.read("SELECT 407 AS trace_probe"))
        assert any("407" in statement for statement in probe)
        methods_small, methods_large = _queries(small), _queries(large)
        assert set(methods_small) == set(methods_large)
        for label in methods_small:
            result5, sql5 = trace(small.room, methods_small[label])
            result100, sql100 = trace(large.room, methods_large[label])
            if label != "sessions by ID":
                assert result5["ok"] and result100["ok"], (label, result5, result100)
            else:
                assert len(result5) == 10 and len(result100) == 200
            assert_read_only(sql5)
            assert_read_only(sql100)
            _assert_constant(sql5, sql100, label)
        # The unmaterialized branch is a bulk Room method too.
        for world in (small, large):
            with world.store.write("meta") as tx:
                tx.execute("DELETE FROM meta_program_summaries")
                tx.execute("DELETE FROM meta_cursors WHERE feed=?", (index.PROGRAM_SUMMARIES_CURSOR,))
        result5, sql5 = trace(small.room, methods_small["programs"])
        result100, sql100 = trace(large.room, methods_large["programs"])
        assert result5["ok"] and result100["ok"]
        _assert_constant(sql5, sql100, "unmaterialized programs")
        assert_read_only(sql5)
        assert_read_only(sql100)
        # A planted per-row query must create an actual SQL slope on these same fixtures.
        original = Room.sessions
        def per_row_sessions(self, **kwargs):
            answer = original(self, **kwargs)
            for row in answer.get("items") or ():
                self.store.read("SELECT id FROM meta_sessions WHERE id=?", (row["id"],))
            return answer
        with monkeypatch.context() as patch:
            patch.setattr(Room, "sessions", per_row_sessions)
            _, planted5 = trace(small.room, methods_small["sessions"])
            _, planted100 = trace(large.room, methods_large["sessions"])
        with pytest.raises(AssertionError):
            _assert_constant(planted5, planted100, "planted per-row sessions")
    finally:
        small.close()
        large.close()

    # The permanent guard in test_engine_guards must itself bite, rather than leaving
    # the immutable file as the only owner of this protection.
    _invoke_guard_test(guard, tmp_path / "production_guard_clean", monkeypatch)
    original = Room.sessions
    def planted_sessions(self, **kwargs):
        answer = original(self, **kwargs)
        for row in answer.get("items") or ():
            self.store.read("SELECT id FROM meta_sessions WHERE id=?", (row["id"],))
        return answer
    with monkeypatch.context() as patch:
        patch.setattr(Room, "sessions", planted_sessions)
        with pytest.raises((AssertionError, pytest.fail.Exception)):
            _invoke_guard_test(guard, tmp_path / "production_guard_planted", patch)


def _plant(root, relative, source):
    path = root / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(source, encoding="utf-8")
    return path


def test_w4e_four_static_guards_live_and_planted_violations(tmp_path):
    """All four real scanners pass the live tree and reject each retired or request-thread path."""
    import test_engine_guards as guards

    names = (
        "app_direct_meta_index_imports", "retired_w4e_symbols",
        "app_engine_pragma_data_version", "app_drain_calls_outside_followers",
    )
    scanners = {name: getattr(guards, name, None) for name in names}
    assert all(callable(scanner) for scanner in scanners.values()), "All four W4-E static scanners are required"
    repo = Path(__file__).resolve().parents[1]
    for name, scanner in scanners.items():
        assert scanner(repo) == [], (name, scanner(repo))

    cases = {
        "app_direct_meta_index_imports": [
            ("transcription-pane/server.py", "from engine.meta import index as meta_index\n"),
            ("transcription-pane/pane_program_cards.py", "import engine.meta.index as index\n"),
            ("transcription-pane/server.py", "import engine\nengine.meta.index.session(store, sid)\n"),
        ],
        "retired_w4e_symbols": [
            ("transcription-pane/pane_program_cards.py", "class _EnginePauseCache:\n    pass\n"),
            ("transcription-pane/pane_program_cards.py", "_engine_pause_cache = object()\n"),
            ("transcription-pane/pane_program_cards.py", "def _seals_ledger_stamp():\n    return None\n"),
            ("transcription-pane/claude_live.py", "pane_room.listing_revision(room)\n"),
            ("scripts/engine/room.py", "class Room:\n    def listing_revision(self):\n        return 0\n"),
            ("scripts/engine/meta/index.py", "LISTING_PROGRAMS = 'listing.programs'\nLISTING_SESSIONS = 'listing.sessions'\n"),
            ("scripts/engine/prog/store.py", "class ProgRecords:\n    def change_witness(self):\n        return ()\n"),
            ("transcription-pane/pane_program_cards.py", "ProgRecords.change_witness(store)\n"),
        ],
        "app_engine_pragma_data_version": [
            ("transcription-pane/pane_program_cards.py", "room.store.read('PRAGMA data_version')\n"),
            ("transcription-pane/server.py", "sql = 'pragma DATA_VERSION'\n"),
            ("transcription-pane/pane_tokens.py", "room.store.read('PRAGMA data_version')\n"),
            ("transcription-pane/pane_tokens.py", f"database = {FILE_NAME!r}\nsql = 'PRAGMA data_version'\n"),
        ],
        "app_drain_calls_outside_followers": [
            ("transcription-pane/view_writer.py", "pane_room.drain_sessions(room)\n"),
            ("transcription-pane/server.py", "pane_room.drain_programs(room)\n"),
            ("transcription-pane/opencode_programs.py",
             "class OpenCodePrograms:\n    def programs(self):\n        return pane_room.drain_sessions(room)\n"),
            ("transcription-pane/opencode_programs.py",
             "class OpenCodePrograms:\n    def activity(self):\n        return pane_room.drain_programs(room)\n"),
            ("transcription-pane/pane_program_cards.py",
             "def request_cards():\n    return pane_room.drain_programs(room)\n"),
            ("transcription-pane/claude_live.py",
             "def request_sessions():\n    return pane_room.drain_sessions(room)\n"),
        ],
    }
    for name, violations in cases.items():
        for number, (relative, source) in enumerate(violations):
            root = tmp_path / name / str(number)
            _plant(root, relative, source)
            found = scanners[name](root)
            assert found, (name, relative, source)
            assert any(Path(relative).name in str(item) for item in found), found

    allowed = tmp_path / "allowed"
    _plant(allowed, "transcription-pane/pane_tokens.py",
           "database = 'usage.sqlite'\ndef unchanged(conn):\n    return conn.execute('PRAGMA data_version')\n")
    _plant(allowed, "transcription-pane/pane_room.py",
           "def drain_sessions(room):\n    return room.sessions()\n"
           "def drain_programs(room):\n    return room.programs()\n")
    _plant(allowed, "transcription-pane/opencode_programs.py",
           "class OpenCodePrograms:\n    def _read_snapshot(self):\n"
           "        return pane_room.drain_sessions(room), pane_room.drain_programs(room)\n")
    _plant(allowed, "transcription-pane/pane_program_cards.py",
           "class SnapshotBuilder:\n    def _programs(self):\n        return pane_room.drain_programs(room)\n"
           "def room_programs():\n    return pane_room.drain_programs(room)\n")
    _plant(allowed, "transcription-pane/claude_live.py",
           "class ClaudeList:\n    def _fill(self):\n        return pane_room.drain_sessions(room)\n"
           "    def follow(self):\n        return pane_room.drain_programs(room)\n")
    for name, scanner in scanners.items():
        assert scanner(allowed) == [], (name, scanner(allowed))
