"""Unit 2 checkpoint 2n: the real I-15 relay roots CLI over private core and relay stores."""
from __future__ import annotations

from contextlib import contextmanager
import json
from pathlib import Path
import sqlite3
import subprocess
import sys
import textwrap

import pytest

import oc_room
from engine.relay.schema import ensure as ensure_relay
from engine.room import Room
from engine.state.schema import ensure as ensure_state
from engine.store import StaleBuildError, Store, StoreError


@contextmanager
def _private_store():
    store = Store.memory()
    try:
        ensure_state(store)
        ensure_relay(store)
        yield store
    finally:
        store.close()


def _session(store, sid, *, role="relay-leg", socket="[ap:SOCKET]"):
    with store.write("state") as tx:
        tx.execute(
            "INSERT INTO sessions(id, engine, role, socket, holds_seat, covered_seq, close_on_done) "
            "VALUES (?, 'opencode', ?, ?, 0, 0, 0)",
            (sid, role, socket),
        )


def _series(store, number, sid, *, scratch="/work/scratch"):
    series = f"[ap:SER{number:03d}]"
    with store.write("relay") as tx:
        tx.execute(
            "INSERT INTO relay_series(series_ap, program_ap, standing_prompt_ap, standing_prompt_sha256, "
            "worktree_path, scratch_path, state, started_at, updated_at) "
            "VALUES (?, '[ap:PROGRAM]', '[ap:PROMPT]', ?, ?, ?, 'running', 1, 1)",
            (series, "a" * 64, f"/work/wt-{number}", scratch),
        )
        tx.execute(
            "INSERT INTO relay_legs(series_ap, leg_num, phase, role, socket_ap, session_id, status, started_at) "
            "VALUES (?, 1, 'build', 'implementer', '[ap:LEGSOC]', ?, 'running', 1)",
            (series, sid),
        )


def _save(store, path):
    db = sqlite3.connect(path)
    try:
        store.db.backup(db)
    finally:
        db.close()
    return path


def _json_call(capsys, db, chain, *, expected=0):
    code = oc_room.main(["relay", "roots", "--chain", chain, "--db", str(db), "--json"])
    captured = capsys.readouterr()
    assert captured.err == ""
    # loads rejects trailing prose or a second JSON object.
    answer = json.loads(captured.out)
    assert isinstance(answer, dict)
    assert len(captured.out.splitlines()) == 1
    assert code == expected, answer
    return answer


def _assert_error(answer, code, message=None):
    assert answer["ok"] is False
    assert answer["code"] == code
    assert isinstance(answer["message"], str) and answer["message"]
    if message is not None:
        assert answer["message"] == message
    assert answer["error"] == {"code": code, "message": answer["message"]}
    assert answer["data"] is None
    assert answer["items"] is None
    assert answer["has_more"] is False and answer["next_cursor"] is None


def _unexpected(*args, **kwargs):
    pytest.fail("This boundary must not be called")


def test_chain_required_and_session_selector_removed(monkeypatch, capsys):
    with monkeypatch.context() as patch:
        patch.setattr(Room, "open", _unexpected)
        patch.setattr(Store, "reader", _unexpected)
        patch.setattr(sqlite3, "connect", _unexpected)
        cases = [
            [],
            ["--chain", ""],
            ["--chain", "   "],
            ["--chain", "a,,b"],
            ["--chain", ",a"],
            ["--chain", "a, ,b"],
            ["--session", "ses_1"],
            ["--chain", "a", "--session", "ses_1"],
        ]
        for options in cases:
            assert oc_room.main(["relay", "roots", *options, "--json"]) == 2
            output = capsys.readouterr()
            assert output.err == ""
            _assert_error(json.loads(output.out), "invalid_argument")
        # This is validation, not trimming, splitting on whitespace, or deduplication.
        assert oc_room._parse_chain(" a ,a,a b") == [" a ", "a", "a b"]
        for value in (None, 1, [], ""):
            with pytest.raises(ValueError):
                oc_room._parse_chain(value)
        assert oc_room.parser().parse_args(["relay", "roots", "--chain", "a,b"]).chain == "a,b"


def test_no_row_has_minimal_data(tmp_path, monkeypatch, capsys):
    with _private_store() as store:
        db = _save(store, tmp_path / "empty.sqlite3")
    monkeypatch.setattr(Room, "relay_roots", _unexpected)
    answer = _json_call(capsys, db, "s-a,s-b")
    assert answer["ok"] is True and answer["data"] == {"found": False}
    assert "items" not in answer


def test_first_rowed_non_leg_stops(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(Room, "relay_roots", _unexpected)
    for role in ("worker", "helper", "relay-auditor"):
        with _private_store() as store:
            _session(store, "near", role=role)
            _session(store, "far")
            _series(store, 1, "far")
            db = _save(store, tmp_path / f"{role}.sqlite3")
        answer = _json_call(capsys, db, "leaf,near,far")
        assert answer["ok"] is True and answer["data"] == {"found": False}
        assert "items" not in answer


def test_relay_leg_keeps_scope_when_roots_missing_or_ambiguous(tmp_path, capsys):
    cases = (
        ("unique", "[ap:SOCKET]", "/work/scratch", 1),
        ("nullable", None, None, 1),
        ("missing", "[ap:SOCKET]", None, 0),
        ("ambiguous", "[ap:SOCKET]", "/work/scratch", 2),
    )
    for name, socket, scratch, matches in cases:
        with _private_store() as store:
            _session(store, "leg-1", socket=socket)
            for number in range(1, matches + 1):
                _series(store, number, "leg-1", scratch=scratch)
            db = _save(store, tmp_path / f"{name}.sqlite3")
        for chain in ("leg-1", "leaf,leg-1"):
            answer = _json_call(capsys, db, chain)
            assert answer["ok"] is True
            assert answer["data"] == {
                "found": True,
                "leg": "leg-1",
                "socket": socket,
                "roots_found": matches == 1,
                "worktree": "/work/wt-1" if matches == 1 else None,
                "scratch": scratch if matches == 1 else None,
            }
            assert "items" not in answer
        # Direct dispatch callers may supply either the dict or Namespace form.
        with Room.open(db).store as reader:
            room = Room.over(reader)
            args = oc_room.parser().parse_args(["relay", "roots", "--chain", "leaf,leg-1"])
            assert oc_room._relay_roots(room, args)["data"] == answer["data"]


def test_room_errors_are_named_not_outside(tmp_path, monkeypatch, capsys):
    for table in ("sessions", "relay_legs", "relay_series"):
        with _private_store() as store:
            _session(store, "leg-1")
            db = _save(store, tmp_path / f"missing-{table}.sqlite3")
        with sqlite3.connect(db) as raw:
            raw.execute(f"DROP TABLE {table}")
        with monkeypatch.context() as patch:
            if table == "sessions":
                patch.setattr(Room, "relay_roots", _unexpected)
            answer = _json_call(capsys, db, "leg-1", expected=5)
        _assert_error(answer, "unknown_coverage")
        assert table in answer["message"]

    with _private_store() as store:
        _session(store, "leg-1")
        db = _save(store, tmp_path / "faults.sqlite3")
    for boundary in ("session_chain", "relay_roots"):
        for code, exit_status in (("not_known", 5), ("not_found", 4)):
            for nested_only in (False, True):
                message = f"Exact {boundary} refusal: {code}; stale build is only prose here."
                def fault(self, *args, **kwargs):
                    answer = self._answer(error=(code, message))
                    answer["as_of"] = 1234.0
                    if nested_only:
                        del answer["code"], answer["message"]
                    return answer
                with monkeypatch.context() as patch:
                    patch.setattr(Room, boundary, fault)
                    if boundary == "session_chain":
                        patch.setattr(Room, "relay_roots", _unexpected)
                    answer = _json_call(capsys, db, "leg-1", expected=exit_status)
                _assert_error(answer, code, message)
                assert answer["as_of"] == 1234.0

        for malformed in (
            {"ok": False, "message": "Missing code"},
            {"ok": False, "code": "not_known", "message": None},
        ):
            with monkeypatch.context() as patch:
                patch.setattr(Room, boundary, lambda *args: malformed)
                if boundary == "session_chain":
                    patch.setattr(Room, "relay_roots", _unexpected)
                answer = _json_call(capsys, db, "leg-1", expected=5)
            _assert_error(answer, "unknown_coverage")
            assert "malformed" in answer["message"]


def test_json_text_and_floor_exits(tmp_path, monkeypatch, capsys):
    def text_call(db, chain, expected=0):
        status = oc_room.main(["relay", "roots", "--chain", chain, "--db", str(db)])
        output = capsys.readouterr()
        assert status == expected and output.err == ""
        assert len(output.out.splitlines()) == 1
        return output.out.rstrip("\n")

    with _private_store() as store:
        _session(store, "leg-1")
        _session(store, "no-roots", socket=None)
        _session(store, "nullable", socket=None)
        _series(store, 1, "leg-1")
        _series(store, 2, "nullable", scratch=None)
        db = _save(store, tmp_path / "text.sqlite3")
    with monkeypatch.context() as patch:
        patch.setattr(oc_room, "_at", lambda value: "STAMP")
        assert text_call(db, "absent") == "relay roots · no row or not a relay leg · as of STAMP"
        assert text_call(db, "leg-1") == (
            "relay roots · leg-1 · socket [ap:SOCKET] · worktree /work/wt-1"
            " · scratch /work/scratch · as of STAMP"
        )
        assert text_call(db, "nullable") == (
            "relay roots · nullable · socket not recorded · worktree /work/wt-2 · scratch none · as of STAMP"
        )
        assert text_call(db, "no-roots") == (
            "relay roots · no-roots · socket not recorded · roots not found · as of STAMP"
        )
        assert text_call(db, "", 2).startswith("invalid_argument: ")
        for code, status in (("not_found", 4), ("not_known", 5), ("unknown_coverage", 5)):
            message = f"Exact refusal for {code}"
            patch.setattr(Room, "session_chain", lambda self, ids: self._answer(error=(code, message)))
            _assert_error(_json_call(capsys, db, "leg-1", expected=status), code, message)
            assert text_call(db, "leg-1", status) == f"{code}: {message}"

    with sqlite3.connect(db) as raw:
        raw.execute("UPDATE engine_schema SET min_reader_version = 99 WHERE name = 'state'")
    _assert_error(_json_call(capsys, db, "leg-1", expected=5), "unknown_coverage")
    assert text_call(db, "leg-1", 5).startswith("unknown_coverage: ")

    stale = StaleBuildError("state", 99, 1, floor_kind="reader")
    for failure, code, status in (
        (stale, "stale_build", 75),
        (StoreError("Exact store read failure"), "unknown_coverage", 5),
        (OSError("Exact OS read failure"), "unknown_coverage", 5),
        (sqlite3.OperationalError("Exact SQLite read failure"), "unknown_coverage", 5),
    ):
        def fail_open(*args, **kwargs):
            raise failure
        with monkeypatch.context() as patch:
            patch.setattr(Room, "open", fail_open)
            _assert_error(_json_call(capsys, db, "leg-1", expected=status), code, str(failure))
            assert text_call(db, "leg-1", status) == f"{code}: {failure}"

    for code, status in (("invalid_argument", 2), ("not_found", 4), ("not_known", 5),
                         ("unknown_coverage", 5), ("stale_build", 75)):
        assert oc_room.exit_code({"ok": False, "code": code}) == status


def test_cli_uses_only_the_two_room_reads(tmp_path):
    with _private_store() as store:
        _session(store, "leg-1")
        _session(store, "near", role="worker")
        _series(store, 1, "leg-1")
        db = _save(store, tmp_path / "trace.sqlite3")
    scripts = str(Path(__file__).resolve().parent)
    prefix = """
        import contextlib, io, json, sqlite3, sys
        sys.path.insert(0, sys.argv[1])
        def audit(event, args):
            if event in ('socket.connect', 'socket.getaddrinfo', 'subprocess.Popen', 'os.system', 'os.fork'):
                raise AssertionError('No external read or native process is allowed')
            if event == 'sqlite3.connect' and not allow_db:
                raise AssertionError('Pure import must not open a database')
        allow_db = False
        sys.addaudithook(audit)
    """
    baseline = subprocess.run(
        [sys.executable, "-B", "-I", "-c", textwrap.dedent(prefix) + "\nimport engine.room\n"
         "print(json.dumps(sorted(sys.modules)))\n", scripts],
        capture_output=True, text=True, check=True, timeout=30,
    )
    baseline_modules = set(json.loads(baseline.stdout))
    route = subprocess.run(
        [sys.executable, "-B", "-I", "-c", textwrap.dedent(prefix) + textwrap.dedent("""
            import oc_room
            from engine.room import Room
            from engine.store import Store
            imported = set(sys.modules)
            allow_db = True
            chain_read, roots_read, opener = Room.session_chain, Room.relay_roots, Room.open
            calls, sql, stores = [], [], []
            def chain(self, ids):
                calls.append(('chain', ids))
                return chain_read(self, ids)
            def roots(self, sid):
                assert type(sid) is str
                calls.append(('roots', sid))
                return roots_read(self, sid)
            def opened(cls, path=None):
                room = opener(path)
                assert room.store.read_only is True
                room.store.db.set_trace_callback(sql.append)
                stores.append(room.store)
                return room
            def forbidden(*args, **kwargs):
                raise AssertionError('CLI must not open a writer or issue extra SQL')
            Room.session_chain, Room.relay_roots = chain, roots
            Room.open = classmethod(opened)
            Store.open = forbidden
            for selector, expected in (
                ('leaf,leg-1', [('chain', ['leaf', 'leg-1']), ('roots', 'leg-1')]),
                ('missing', [('chain', ['missing'])]),
                ('near,leg-1', [('chain', ['near', 'leg-1'])]),
                ('a,,b', []),
            ):
                calls.clear()
                sql.clear()
                old_count = len(stores)
                with contextlib.redirect_stdout(io.StringIO()) as output:
                    status = oc_room.main(['relay', 'roots', '--chain', selector,
                                           '--db', sys.argv[2], '--json'])
                assert status == (2 if selector == 'a,,b' else 0), output.getvalue()
                assert calls == expected, calls
                assert len(stores) - old_count == (0 if not expected else 1)
                for statement in sql:
                    assert statement.lstrip().upper().startswith('SELECT'), statement
                    assert ('engine_schema' in statement or
                            'SELECT id, role, program, parent, socket FROM sessions WHERE id =' in statement or
                            'FROM relay_legs l JOIN relay_series s' in statement), statement
                session_queries = [s for s in sql if 'FROM sessions WHERE id =' in s]
                roots_queries = [s for s in sql if 'FROM relay_legs l JOIN relay_series s' in s]
                assert len(session_queries) == (2 if selector == 'leaf,leg-1' else 1 if expected else 0)
                assert len(roots_queries) == (1 if selector == 'leaf,leg-1' else 0)
                if expected:
                    try:
                        stores[-1].db.execute('SELECT 1')
                    except sqlite3.ProgrammingError:
                        pass
                    else:
                        raise AssertionError('Room reader was not closed')
            print(json.dumps({'imported': sorted(imported), 'after': sorted(sys.modules)}))
        """), scripts, str(db)],
        capture_output=True, text=True, check=True, timeout=30,
    )
    result = json.loads(route.stdout)
    legacy = {
        "engine.mark", "engine.alloc", "engine.meta", "engine.msg", "engine.prog",
        "engine.prog.cards", "engine.prog.cards_migrate", "engine.prog.bookkeeping",
        "engine.seats", "engine.seats.forks", "engine.seats.forks_migrate", "engine.seats.tenures",
        "engine.relay.store", "actors_vocab",
    }
    for modules in (set(result["imported"]), set(result["after"])):
        assert not ((modules - baseline_modules) & legacy)
        assert not (modules & {"engine.meta", "engine.msg", "engine.prog.cards_migrate", "engine.alloc"})
