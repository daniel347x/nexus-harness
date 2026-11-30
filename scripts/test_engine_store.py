"""The engine's one store (spec [ap:D0GOY0] §3): once-only acts across a crash, each module writing only its own tables,
the in-memory adapter, and two processes sharing one file."""
from __future__ import annotations

import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import textwrap
import time

import pytest

from engine.store import (FILE_NAME, OnceRefused, Store, StoreError, WriteRefused, default_path)

SCRIPTS = Path(__file__).resolve().parent


def child(code: str, *args: str, timeout: float = 60) -> subprocess.CompletedProcess:
    """Run ``code`` in a separate Python process that imports the engine as the scripts do."""
    env = dict(os.environ, PYTHONPATH=str(SCRIPTS), PYTHONDONTWRITEBYTECODE="1")
    return subprocess.run([sys.executable, "-c", textwrap.dedent(code), *args], env=env, capture_output=True,
                          text=True, timeout=timeout)


def test_a_once_key_survives_a_crash_between_intent_and_outcome(tmp_path):
    path = tmp_path / "engine" / FILE_NAME
    crashed = child("""
        import os, sys
        from engine.store import Store
        store = Store.open(sys.argv[1])
        with store.once("wake:inbox:1") as act:
            act.intend({"session": "cc-one", "message_id": "m-1"})
            os._exit(9)   # dies after the intent, before the act and its outcome
    """, str(path))
    assert crashed.returncode == 9, crashed.stderr

    store = Store.open(path)
    pending = store.intents_pending()
    assert [(p.key, p.intent) for p in pending] == [("wake:inbox:1", {"session": "cc-one", "message_id": "m-1"})]
    with store.once("wake:inbox:1") as act:
        assert act.intent == {"session": "cc-one", "message_id": "m-1"} and act.outcome is None
        with pytest.raises(OnceRefused, match="already holds an intent"):
            act.intend({"session": "cc-two", "message_id": "m-2"})   # reconciled, never replaced
        assert act.done("delivered", {"by": "reconciliation"}) == "delivered"
    assert store.intents_pending() == []
    with store.once("wake:inbox:1") as act:
        assert (act.outcome, act.evidence, act.intent["message_id"]) == ("delivered", {"by": "reconciliation"}, "m-1")
        with pytest.raises(OnceRefused, match="already acted on"):
            act.intend({"session": "cc-one", "message_id": "m-3"})
        with pytest.raises(OnceRefused, match="never released"):
            act.release()


def test_a_once_key_is_released_only_when_nothing_was_done_and_its_first_outcome_wins():
    store = Store.memory()
    with store.once("k") as act:
        with pytest.raises(StoreError, match="before intend"):
            act.done("delivered")
        act.intend({"n": 1})
        act.release()
        assert act.intent is None
    with store.once("k") as act:
        assert act.intent is None   # free again
        act.intend({"n": 2})
    with store.once("k") as first, store.once("k") as second:   # two holders of the same pending intent
        assert first.done("pending", {"seen": 1}) == "pending"
        assert second.done("delivered", {"seen": 2}) == "pending"   # the first outcome recorded wins
        assert second.evidence == {"seen": 1}
    with pytest.raises(StoreError, match="non-empty"):
        with store.once(" "):
            pass


def test_a_module_writing_another_modules_tables_is_refused():
    store = Store.memory()
    store.schema("seats.t", ["CREATE TABLE seats_t(id INTEGER PRIMARY KEY, v TEXT)"])
    store.schema("meta.t", ["CREATE TABLE meta_t(id INTEGER PRIMARY KEY, v TEXT)"])
    with store.write("seats") as tx:
        tx.execute("INSERT INTO seats_t(v) VALUES ('mine')")

    with pytest.raises(WriteRefused, match="module 'meta' may write only meta_\\* tables, not seats_t"):
        with store.write("meta") as tx:
            tx.execute("INSERT INTO meta_t(v) VALUES ('its own')")
            tx.execute("UPDATE seats_t SET v='taken'")
    assert [tuple(r) for r in store.read("SELECT v FROM seats_t")] == [("mine",)]
    assert store.read("SELECT v FROM meta_t") == []   # the whole transaction rolled back

    for sql in ("DELETE FROM seats_t", "INSERT INTO engine_once(key, intent, intent_at) VALUES ('x', '{}', 0)",
                "CREATE TABLE seats_new(a)", "CREATE INDEX meta_on_seats ON seats_t(v)"):
        with pytest.raises(WriteRefused):
            with store.write("meta") as tx:
                tx.execute(sql)
    with pytest.raises(WriteRefused, match="not seats_late"):
        store.schema("meta.late", ["CREATE TABLE seats_late(a)"])   # a module's DDL obeys the same rule
    with pytest.raises(WriteRefused, match="additive DDL"):
        with store.write("seats") as tx:
            tx.execute("DROP TABLE seats_t")   # not even its own: the schema is additive
    with pytest.raises(WriteRefused, match="read\\(\\) never writes"):
        store.read("UPDATE seats_t SET v='x'")
    with pytest.raises(StoreError, match="one module's transaction at a time"):
        with store.write("seats"):
            with store.write("meta"):
                pass
    with pytest.raises(StoreError, match="not an engine module"):
        with store.write("history"):
            pass
    assert [tuple(r) for r in store.read("SELECT v FROM seats_t")] == [("mine",)]


def test_the_memory_adapter_keeps_the_same_rules_and_backs_up_to_a_file(tmp_path):
    store = Store.memory()
    assert store.path is None
    assert store.schema("seats.t", ["CREATE TABLE seats_t(v TEXT)"]) == 1
    assert store.schema("seats.t", ["CREATE TABLE seats_t(v TEXT)", "ALTER TABLE seats_t ADD COLUMN w TEXT"]) == 2
    assert store.schema("seats.u", ["CREATE TABLE seats_u(v TEXT)"]) == 1   # one version per name: parts never collide
    assert store.schema("seats.t", ["CREATE TABLE seats_t(v TEXT)"]) == 2   # older code leaves a newer schema alone
    with store.write("seats") as tx:
        tx.execute("INSERT INTO seats_t(v, w) VALUES ('a', 'b')")
        with store.write("seats") as inner:   # the same module nests into the open transaction
            inner.execute("INSERT INTO seats_u(v) VALUES ('c')")
    with store.once("k") as act:
        act.intend({"x": 1})

    copy = store.backup(tmp_path / "copies" / "engine-copy.sqlite3")
    reopened = Store.open(copy)
    assert [tuple(r) for r in reopened.read("SELECT v, w FROM seats_t")] == [("a", "b")]
    assert [p.key for p in reopened.intents_pending()] == ["k"]
    assert {r["name"]: r["version"] for r in reopened.read("SELECT name, version FROM engine_schema")} == {
        "engine": 3, "seats.t": 2, "seats.u": 1}   # engine: the once-only acts, the keeper heartbeat, the journal
    with pytest.raises(StoreError, match="never overwrites the live store"):
        reopened.backup(copy)


def test_the_file_store_is_private_and_stays_off_the_windows_drive(tmp_path, monkeypatch):
    assert default_path() == tmp_path / "engine" / FILE_NAME   # conftest points OC_ENGINE_DIR here
    store = Store.open()
    assert store.path == (tmp_path / "engine" / FILE_NAME).resolve()
    assert store.read("PRAGMA journal_mode")[0][0] == "wal"
    assert store.read("PRAGMA synchronous")[0][0] == 2   # FULL
    assert store.read("PRAGMA busy_timeout")[0][0] == 30000
    assert oct(store.path.stat().st_mode & 0o777) == oct(0o600)
    assert oct(store.path.parent.stat().st_mode & 0o777) == oct(0o700)
    monkeypatch.delenv("OC_ENGINE_DIR")
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    assert default_path() == tmp_path / "state" / "opencode-companion" / "engine" / FILE_NAME
    with pytest.raises(StoreError, match="never under /mnt/"):
        Store.open(f"/mnt/c/tmp/engine-store-test/{FILE_NAME}")
    monkeypatch.setenv("XDG_STATE_HOME", "/mnt/c/tmp/engine-store-test-state")
    with pytest.raises(StoreError, match="never under /mnt/"):
        Store.open()


def test_two_processes_share_one_file(tmp_path):
    path = tmp_path / "engine" / FILE_NAME
    store = Store.open(path)
    store.schema("seats.t", ["CREATE TABLE seats_t(writer TEXT, n INTEGER)"])
    go = tmp_path / "go"
    writer = """
        import sys, time
        from pathlib import Path
        from engine.store import Store
        path, name, go, hold = sys.argv[1], sys.argv[2], Path(sys.argv[3]), float(sys.argv[4])
        store = Store.open(path)
        while not go.exists():
            time.sleep(0.005)
        for n in range(25):
            with store.write("seats") as tx:
                tx.execute("INSERT INTO seats_t(writer, n) VALUES (?, ?)", (name, n))
                if n == 0 and hold:
                    time.sleep(hold)   # the other process's writes queue behind this one
        print("ok")
    """
    env = dict(os.environ, PYTHONPATH=str(SCRIPTS), PYTHONDONTWRITEBYTECODE="1")
    procs = [subprocess.Popen([sys.executable, "-c", textwrap.dedent(writer), str(path), name, str(go), hold],
                              env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
             for name, hold in (("a", "1.0"), ("b", "0"))]
    time.sleep(0.5)
    go.touch()
    results = [p.communicate(timeout=120) for p in procs]
    assert [p.returncode for p in procs] == [0, 0], results
    rows = store.read("SELECT writer, COUNT(*), COUNT(DISTINCT n) FROM seats_t GROUP BY writer ORDER BY writer")
    assert [tuple(r) for r in rows] == [("a", 25, 25), ("b", 25, 25)]
    # a third process reads the same committed rows
    reader = child("""
        import sys
        from engine.store import Store
        print(Store.open(sys.argv[1]).read("SELECT COUNT(*) FROM seats_t")[0][0])
    """, str(path))
    assert reader.stdout.strip() == "50", reader.stderr


def test_a_concurrent_first_intent_has_one_winner(tmp_path):
    path = tmp_path / "engine" / FILE_NAME
    Store.open(path)
    go = tmp_path / "go"
    racer = """
        import sys, time
        from pathlib import Path
        from engine.store import Store, OnceRefused
        store, go = Store.open(sys.argv[1]), Path(sys.argv[2])
        with store.once("batch:B0141") as act:
            while not go.exists():
                time.sleep(0.002)
            try:
                act.intend({"by": sys.argv[3]})
                print("won")
            except OnceRefused:
                print("refused")
    """
    env = dict(os.environ, PYTHONPATH=str(SCRIPTS), PYTHONDONTWRITEBYTECODE="1")
    procs = [subprocess.Popen([sys.executable, "-c", textwrap.dedent(racer), str(path), str(go), name], env=env,
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True) for name in "abcd"]
    time.sleep(0.5)
    go.touch()
    outs = [p.communicate(timeout=120) for p in procs]
    assert all(p.returncode == 0 for p in procs), outs
    assert sorted(o.strip() for o, _ in outs) == ["refused", "refused", "refused", "won"]
    assert len(Store.open(path).intents_pending()) == 1


def test_sqlite_errors_of_the_modules_own_tables_reach_the_caller_unchanged():
    store = Store.memory()
    store.schema("seats.t", ["CREATE TABLE seats_t(v TEXT UNIQUE)"])
    with store.write("seats") as tx:
        tx.execute("INSERT INTO seats_t(v) VALUES ('a')")
    with pytest.raises(sqlite3.IntegrityError):
        with store.write("seats") as tx:
            tx.execute("INSERT INTO seats_t(v) VALUES ('a')")
    assert not store.db.in_transaction


def _open_under(folder: Path) -> list[str]:
    """This process's descriptors open on files under ``folder``."""
    held = []
    for fd in os.listdir("/proc/self/fd"):
        try:
            target = os.readlink(f"/proc/self/fd/{fd}")
        except OSError:
            continue   # closed between the listing and the read
        if target.startswith(f"{folder}/"):
            held.append(target)
    return held


def test_a_store_dropped_without_close_lets_go_of_its_file_at_once(tmp_path):
    """A store a caller drops without close() (``Seats.open().holder(…)``, as the scripts and the host do) closes its
    file, -wal and -shm as its last reference goes, never only at a later full garbage collection: a long-lived process
    or a long test run may hold a thousand descriptors before one comes, and select() refuses any above 1023."""
    import gc
    from engine.seats import Seats
    folder = (tmp_path / "engine").resolve()   # conftest's OC_ENGINE_DIR: Seats.open() opens the store here
    collecting = gc.isenabled()
    gc.disable()   # what is closed here is closed by the drop itself, not by a collection
    try:
        store = Store.open(folder / "dropped.sqlite3")
        store.read("SELECT 1")
        assert len(_open_under(folder)) == 3   # the file, -wal and -shm
        del store
        assert _open_under(folder) == []
        assert Seats.open().holder("primary") is None   # the one-line form: a store opened, read and dropped
        assert _open_under(folder) == []
        with Store.open(folder / "closed.sqlite3") as kept:
            kept.read("SELECT 1")
            assert _open_under(folder)
        assert _open_under(folder) == []
    finally:
        if collecting:
            gc.enable()
