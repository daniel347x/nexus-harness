"""The engine's one store (rebuilt for I-1 on real kept schemas): module ownership, in-memory adapter,
multi-process and multi-thread isolation, read snapshots, and file-descriptor hygiene."""
from __future__ import annotations

import asyncio
import gc
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import textwrap
import threading
import time

import pytest

from engine.mark.schema import SCHEMA as MARK_SCHEMA
from engine.operations.schema import OPERATIONS_SCHEMA
from engine.relay.schema import RELAY_SCHEMA
from engine.seats.forks import FORKS_SCHEMA
from engine.store import (
    ENGINE_SCHEMA,
    FILE_NAME,
    Store,
    StoreError,
    WriteRefused,
    default_path,
)

SCRIPTS = Path(__file__).resolve().parent


def child(code: str, *args: str, timeout: float = 60) -> subprocess.CompletedProcess:
    """Run ``code`` in a separate Python process that imports the engine as the scripts do."""
    env = dict(os.environ, PYTHONPATH=str(SCRIPTS), PYTHONDONTWRITEBYTECODE="1")
    return subprocess.run(
        [sys.executable, "-c", textwrap.dedent(code), *args],
        env=env, capture_output=True, text=True, timeout=timeout,
    )


def test_a_module_writing_another_modules_tables_is_refused():
    store = Store.memory()
    store.schema("seats.forks", FORKS_SCHEMA)
    store.schema("mark", MARK_SCHEMA)
    with store.write("seats") as tx:
        tx.execute(
            "INSERT INTO seats_fork_reports("
            "fork_session, manager_session_num, manager_session_id, fork_kind, route_kind, reported_at"
            ") VALUES ('cc-mine', 1, 'cc-mgr', 'quick_fork', 'done', 1.0)"
        )

    with pytest.raises(WriteRefused, match="not seats_fork_reports"):
        with store.write("mark") as tx:
            tx.execute("INSERT INTO mark_meta(key, value, updated_at) VALUES ('its_own', '1', 1.0)")
            tx.execute("UPDATE seats_fork_reports SET route_summary='taken'")
    assert [r["fork_session"] for r in store.read("SELECT fork_session FROM seats_fork_reports")] == ["cc-mine"]
    assert store.read("SELECT * FROM mark_meta") == []   # the whole transaction rolled back

    for sql in (
        "DELETE FROM seats_fork_reports",
        "INSERT INTO engine_schema(name, version, updated_at) VALUES ('x', 1, 0)",
        "CREATE TABLE seats_fork_new(a)",
        "CREATE INDEX mark_on_seats ON seats_fork_reports(reported_at)",
    ):
        with pytest.raises(WriteRefused):
            with store.write("mark") as tx:
                tx.execute(sql)
    with pytest.raises(WriteRefused, match="not seats_fork_reports"):
        store.schema("mark", [*MARK_SCHEMA, "CREATE TABLE seats_fork_reports(a)"])
    with pytest.raises(WriteRefused, match="additive DDL"):
        with store.write("mark") as tx:
            tx.execute("DROP TABLE mark_meta")   # not even its own outside Store.schema()
    with pytest.raises(WriteRefused, match="read\\(\\) never writes"):
        store.read("UPDATE seats_fork_reports SET route_summary='x'")
    with pytest.raises(StoreError, match="one module's transaction at a time"):
        with store.write("seats"):
            with store.write("mark"):
                pass
    with pytest.raises(StoreError, match="history"):
        with store.write("history"):
            pass
    assert [r["fork_session"] for r in store.read("SELECT fork_session FROM seats_fork_reports")] == ["cc-mine"]


def test_the_memory_adapter_keeps_the_same_rules_and_backs_up_to_a_file(tmp_path):
    store = Store.memory()
    assert store.path is None
    assert store.schema("mark", MARK_SCHEMA[:1]) == 1
    assert store.schema("mark", MARK_SCHEMA) == 2
    assert store.schema("relay", RELAY_SCHEMA) == 2   # one version per name: schemas never collide
    assert store.schema("mark", MARK_SCHEMA[:1]) == 2   # older code leaves a newer schema alone
    with store.write("mark") as tx:
        tx.execute("INSERT INTO mark_meta(key, value, updated_at) VALUES ('a', 'b', 1.0)")
        with store.write("mark") as inner:   # the same module nests into the open transaction
            inner.execute("INSERT INTO mark_meta(key, value, updated_at) VALUES ('c', 'd', 2.0)")

    copy = store.backup(tmp_path / "copies" / "engine-copy.sqlite3")
    reopened = Store.open(copy)
    try:
        assert [(r["key"], r["value"]) for r in reopened.read("SELECT key, value FROM mark_meta ORDER BY key")] == [
            ("a", "b"), ("c", "d"),
        ]
        assert {r["name"]: r["version"] for r in reopened.read("SELECT name, version FROM engine_schema")} == {
            "engine": len(ENGINE_SCHEMA), "mark": 2, "relay": 2,
        }
        with pytest.raises(StoreError, match="never overwrites the live store"):
            reopened.backup(copy)
    finally:
        reopened.close()


def test_the_file_store_is_private_and_stays_off_the_windows_drive(tmp_path, monkeypatch):
    assert default_path() == tmp_path / "engine" / FILE_NAME   # conftest points OC_ENGINE_DIR here
    store = Store.open(create=True)
    try:
        assert store.path == (tmp_path / "engine" / FILE_NAME).resolve()
        assert store.read("PRAGMA journal_mode")[0][0] == "wal"
        assert store.read("PRAGMA synchronous")[0][0] == 2   # FULL
        assert store.read("PRAGMA busy_timeout")[0][0] == 30000
        assert oct(store.path.stat().st_mode & 0o777) == oct(0o600)
        assert oct(store.path.parent.stat().st_mode & 0o777) == oct(0o700)
    finally:
        store.close()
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
    store = Store.open(path, create=True)
    try:
        store.schema("mark", MARK_SCHEMA)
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
                with store.write("mark") as tx:
                    tx.execute("INSERT INTO mark_meta(key, value, updated_at) VALUES (?, ?, ?)",
                               (f"{name}:{n}", name, float(n)))
                    if n == 0 and hold:
                        time.sleep(hold)   # the other process's writes queue behind this one
            store.close()
            print("ok")
        """
        env = dict(os.environ, PYTHONPATH=str(SCRIPTS), PYTHONDONTWRITEBYTECODE="1")
        procs = [
            subprocess.Popen(
                [sys.executable, "-c", textwrap.dedent(writer), str(path), name, str(go), hold],
                env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
            )
            for name, hold in (("a", "1.0"), ("b", "0"))
        ]
        time.sleep(0.5)
        go.touch()
        results = [p.communicate(timeout=120) for p in procs]
        assert [p.returncode for p in procs] == [0, 0], results
        rows = store.read("SELECT value, COUNT(*), COUNT(DISTINCT key) FROM mark_meta GROUP BY value ORDER BY value")
        assert [tuple(r) for r in rows] == [("a", 25, 25), ("b", 25, 25)]
        reader = child("""
            import sys
            from engine.store import Store
            print(Store.open(sys.argv[1]).read("SELECT COUNT(*) FROM mark_meta")[0][0])
        """, str(path))
        assert reader.stdout.strip() == "50", reader.stderr
    finally:
        store.close()


def test_sqlite_errors_of_the_modules_own_tables_reach_the_caller_unchanged():
    store = Store.memory()
    store.schema("mark", MARK_SCHEMA)
    with store.write("mark") as tx:
        tx.execute("INSERT INTO mark_meta(key, value, updated_at) VALUES ('dup', '1', 1.0)")
    with pytest.raises(sqlite3.IntegrityError):
        with store.write("mark") as tx:
            tx.execute("INSERT INTO mark_meta(key, value, updated_at) VALUES ('dup', '2', 2.0)")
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
    """A store a caller drops without close() closes its file, -wal and -shm as its last reference goes,
    never only at a later full garbage collection."""
    folder = (tmp_path / "engine").resolve()
    collecting = gc.isenabled()
    gc.disable()   # what is closed here is closed by the drop itself, not by a collection
    try:
        store = Store.open(folder / "dropped.sqlite3", create=True)
        store.read("SELECT 1")
        assert len(_open_under(folder)) == 4   # the file, -wal, -shm and .maintenance.lock
        del store
        assert _open_under(folder) == []
        assert Store.open(folder / "one_line.sqlite3", create=True).read("SELECT 1")[0][0] == 1
        assert _open_under(folder) == []
        assert Store.reader(folder / "one_line.sqlite3").read("SELECT 1")[0][0] == 1
        assert _open_under(folder) == []
        with Store.open(folder / "closed.sqlite3", create=True) as kept:
            kept.read("SELECT 1")
            assert _open_under(folder)
        assert _open_under(folder) == []
    finally:
        if collecting:
            gc.enable()


# ------------------------------------------------------------------------------------ threads sharing one store

def on_another_thread(work):
    """``work()`` run on a thread of its own, as asyncio.to_thread and executors run it -> its value (or error)."""
    box: dict = {}

    def run():
        try:
            box["value"] = work()
        except BaseException as error:  # noqa: BLE001 — handed back to the caller's thread
            box["error"] = error
    worker = threading.Thread(target=run)
    worker.start()
    worker.join(60)
    if "error" in box:
        raise box["error"]
    return box["value"]


@pytest.mark.parametrize("kind", ["file", "memory"])
def test_a_store_opened_on_one_thread_serves_every_other(tmp_path, kind):
    """Every store verb works on any thread, whichever thread opened the store."""
    folder = tmp_path / "engine"
    store = on_another_thread((lambda: Store.open(folder / FILE_NAME, create=True)) if kind == "file" else Store.memory)
    assert store.schema("mark", MARK_SCHEMA) == 2
    with store.write("mark") as tx:
        tx.execute("INSERT INTO mark_meta(key, value, updated_at) VALUES ('k1', 'loop', 1.0)")

    def worker_turn():
        with store.write("mark") as tx:
            tx.execute("INSERT INTO mark_meta(key, value, updated_at) VALUES ('k2', 'executor', 2.0)")
        return [r["value"] for r in store.read("SELECT value FROM mark_meta ORDER BY updated_at")]

    assert asyncio.run(asyncio.to_thread(worker_turn)) == ["loop", "executor"]
    copy = store.backup(tmp_path / "copies" / f"{kind}.sqlite3")
    with Store.open(copy) as reopened:
        assert [r["value"] for r in reopened.read("SELECT value FROM mark_meta ORDER BY updated_at")] == [
            "loop", "executor",
        ]
    store.close()   # closed here, though another thread opened it
    if kind == "file":
        assert _open_under(folder.resolve()) == []


def test_a_reader_opened_on_one_thread_reads_on_every_other_and_refuses_every_write(tmp_path):
    """Store.reader takes the store's one lock and check_same_thread=False: opened on one thread, it reads on
    another and on an asyncio.to_thread executor, and stays read-only on each of them."""
    path = tmp_path / "engine" / FILE_NAME
    with Store.open(path, create=True) as live:
        live.schema("mark", MARK_SCHEMA)
        with live.write("mark") as tx:
            tx.execute("INSERT INTO mark_meta(key, value, updated_at) VALUES ('k', 'kept', 1.0)")
    reader = on_another_thread(lambda: Store.reader(path))

    def rows():
        return [r["value"] for r in reader.read("SELECT value FROM mark_meta")]

    def refused() -> list[str]:
        said = []
        with pytest.raises(WriteRefused) as caught:
            with reader.write("mark") as tx:
                tx.execute("INSERT INTO mark_meta(key, value, updated_at) VALUES ('k2', 'written', 2.0)")
        said.append(str(caught.value))
        with pytest.raises(WriteRefused) as caught:
            reader.read("UPDATE mark_meta SET value='changed'")
        said.append(str(caught.value))
        return said

    assert rows() == ["kept"]
    assert on_another_thread(rows) == ["kept"]
    assert asyncio.run(asyncio.to_thread(rows)) == ["kept"]
    said = asyncio.run(asyncio.to_thread(refused))
    assert "read-only store" in said[0] and "read() never writes" in said[1]
    assert on_another_thread(refused)
    on_another_thread(reader.close)
    with Store.open(path) as live:
        assert [r["value"] for r in live.read("SELECT value FROM mark_meta")] == ["kept"]


def test_a_read_snapshot_serves_the_table_census_and_is_refused_after_its_exit():
    """ReadSnapshot answers tables()/table_exists()/table_sql() from one census per snapshot, and refuses after exit."""
    store = Store.memory()
    store.schema("mark", MARK_SCHEMA)
    with store.read_snapshot() as snapshot:
        tables = snapshot.tables()
        assert "mark_meta" in tables and "engine_schema" in tables and "engine_once" not in tables
        trace = []
        store.db.set_trace_callback(trace.append)
        try:
            assert snapshot.table_exists("mark_meta") is True
            assert snapshot.table_exists("no_such_table") is False
            assert snapshot.table_sql("mark_meta") == tables["mark_meta"] and "CREATE TABLE" in tables["mark_meta"]
            assert snapshot.table_sql("no_such_table") is None
        finally:
            store.db.set_trace_callback(None)
        assert not any("sqlite_master" in sql for sql in trace)
    for call in (snapshot.tables, lambda: snapshot.table_exists("mark_meta"), lambda: snapshot.table_sql("mark_meta")):
        with pytest.raises(StoreError, match="this read snapshot has ended"):
            call()


def test_another_threads_write_waits_for_this_transaction_and_never_joins_it():
    """One connection, one transaction at a time: another thread's write waits, never nests into an unrelated thread's tx."""
    store = Store.memory()
    store.schema("mark", MARK_SCHEMA)
    store.schema("operations", OPERATIONS_SCHEMA)
    outcome: dict = {}

    def theirs(module: str, trying: threading.Event):
        trying.set()
        try:
            with store.write(module) as tx:
                if module == "mark":
                    tx.execute("INSERT INTO mark_meta(key, value, updated_at) VALUES ('t', 'theirs', 1.0)")
                else:
                    tx.execute(
                        "INSERT INTO opencode_restart_runs(id, boot_id, state, started_at) "
                        "VALUES ('t', 'boot-1', 'started', 1.0)"
                    )
            outcome[module] = "committed"
        except Exception as error:  # noqa: BLE001
            outcome[module] = f"{type(error).__name__}: {error}"

    for module in ("mark", "operations"):
        trying = threading.Event()
        worker = threading.Thread(target=theirs, args=(module, trying))
        with pytest.raises(RuntimeError, match="abandoned"):
            with store.write("mark") as tx:
                tx.execute("INSERT INTO mark_meta(key, value, updated_at) VALUES ('mine', 'mine', 0.0)")
                worker.start()
                assert trying.wait(10)
                time.sleep(0.3)
                raise RuntimeError("abandoned")
        worker.join(10)
        assert outcome[module] == "committed"
    assert [r["value"] for r in store.read("SELECT value FROM mark_meta")] == ["theirs"]
    assert [r["id"] for r in store.read("SELECT id FROM opencode_restart_runs")] == ["t"]


def test_threads_sharing_one_store_see_only_whole_transactions(tmp_path):
    """Writers and readers on one shared file store: every write lands and no read sees a torn transaction."""
    store = Store.open(tmp_path / "engine" / FILE_NAME, create=True)
    try:
        store.schema("mark", MARK_SCHEMA)
        torn: list = []
        errors: list = []

        def writer(w):
            for n in range(40):
                with store.write("mark") as tx:
                    tx.execute("INSERT INTO mark_meta(key, value, updated_at) VALUES (?, '0', 1.0)", (f"{w}:{n}:0",))
                    time.sleep(0.0005)
                    tx.execute("INSERT INTO mark_meta(key, value, updated_at) VALUES (?, '1', 1.0)", (f"{w}:{n}:1",))

        def reader():
            for _ in range(80):
                [(first, second)] = [tuple(r) for r in store.read(
                    "SELECT COALESCE(SUM(value = '0'), 0), COALESCE(SUM(value = '1'), 0) FROM mark_meta"
                )]
                if first != second:
                    torn.append((first, second))
                time.sleep(0.0003)

        def guarded(work, arg):
            try:
                work(arg) if arg is not None else work()
            except BaseException as error:  # noqa: BLE001
                errors.append(f"{work.__name__}: {type(error).__name__}: {error}")

        threads = (
            [threading.Thread(target=guarded, args=(writer, w)) for w in range(4)]
            + [threading.Thread(target=guarded, args=(reader, None)) for _ in range(2)]
        )
        for t in threads:
            t.start()
        for t in threads:
            t.join(120)
        assert errors == [] and torn == []
        assert store.read("SELECT COUNT(*) FROM mark_meta")[0][0] == 4 * 40 * 2
    finally:
        store.close()


def test_a_thread_kept_waiting_on_the_store_is_refused_never_hung(monkeypatch):
    """A thread kept waiting past LOCK_SECONDS is refused with StoreError instead of hanging."""
    import engine.store as engine_store
    monkeypatch.setattr(engine_store, "LOCK_SECONDS", 0.3)
    store = Store.memory()
    store.schema("mark", MARK_SCHEMA)
    with store.write("mark") as tx:
        tx.execute("INSERT INTO mark_meta(key, value, updated_at) VALUES ('k', 'held', 1.0)")
        with pytest.raises(StoreError, match="in use by another thread for 0.3 s"):
            on_another_thread(lambda: store.read("SELECT value FROM mark_meta"))
    assert [r["value"] for r in store.read("SELECT value FROM mark_meta")] == ["held"]
    assert on_another_thread(lambda: [r["value"] for r in store.read("SELECT value FROM mark_meta")]) == ["held"]
