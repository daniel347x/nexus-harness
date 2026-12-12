"""The engine's one store (spec [ap:D0GOY0] §3): once-only acts across a crash, each module writing only its own tables,
the in-memory adapter, two processes sharing one file, and threads sharing one store."""
from __future__ import annotations

import asyncio
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import textwrap
import threading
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
            act.intend({"session": "cc-one", "message_id": "m-1"},
                       owner_module="msg", intent_kind="send", target_key="wake:inbox:1")
            os._exit(9)   # dies after the intent, before the act and its outcome
    """, str(path))
    assert crashed.returncode == 9, crashed.stderr

    store = Store.open(path)
    pending = store.intents_pending()
    assert [(p.key, p.intent) for p in pending] == [("wake:inbox:1", {"session": "cc-one", "message_id": "m-1"})]
    with store.once("wake:inbox:1") as act:
        assert act.intent == {"session": "cc-one", "message_id": "m-1"} and act.outcome is None
        with pytest.raises(OnceRefused, match="already holds an intent"):
            act.intend({"session": "cc-two", "message_id": "m-2"},   # reconciled, never replaced
                       owner_module="msg", intent_kind="send", target_key="wake:inbox:1")
        assert act.done("delivered", {"by": "reconciliation"}) == "delivered"
    assert store.intents_pending() == []
    with store.once("wake:inbox:1") as act:
        assert (act.outcome, act.evidence, act.intent["message_id"]) == ("delivered", {"by": "reconciliation"}, "m-1")
        with pytest.raises(OnceRefused, match="already acted on"):
            act.intend({"session": "cc-one", "message_id": "m-3"},
                       owner_module="msg", intent_kind="send", target_key="wake:inbox:1")
        with pytest.raises(OnceRefused, match="never released"):
            act.release()


def test_a_once_key_is_released_only_when_nothing_was_done_and_its_first_outcome_wins():
    store = Store.memory()
    with store.once("k") as act:
        with pytest.raises(StoreError, match="before intend"):
            act.done("delivered")
        act.intend({"n": 1}, owner_module="msg", intent_kind="send", target_key="k")
        act.release()
        assert act.intent is None
    with store.once("k") as act:
        assert act.intent is None   # free again
        act.intend({"n": 2}, owner_module="msg", intent_kind="send", target_key="k")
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
        act.intend({"x": 1}, owner_module="msg", intent_kind="send", target_key="k")

    copy = store.backup(tmp_path / "copies" / "engine-copy.sqlite3")
    reopened = Store.open(copy)
    assert [tuple(r) for r in reopened.read("SELECT v, w FROM seats_t")] == [("a", "b")]
    assert [p.key for p in reopened.intents_pending()] == ["k"]
    from engine.store import ENGINE_SCHEMA
    assert {r["name"]: r["version"] for r in reopened.read("SELECT name, version FROM engine_schema")} == {
        "engine": len(ENGINE_SCHEMA), "seats.t": 2, "seats.u": 1}   # engine: once, heartbeat, journal, once age index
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
                act.intend({"by": sys.argv[3]},
                           owner_module="msg", intent_kind="send", target_key="batch:B0141")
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


# ------------------------------------------------------------------------------------ threads sharing one store

def on_another_thread(work):
    """``work()`` run on a thread of its own, as asyncio.to_thread and executors run it → its value (or its error)."""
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
    """KAGHVA's post-release outage: oc_managers.manager_state reads the inbox on an executor thread
    (asyncio.to_thread), which opened and cached the engine's store there; run_inbox's admit then wrote it on the
    event loop's thread, and SQLite refused (sqlite3.ProgrammingError: objects created in a thread can only be used in
    that same thread), so nothing reached the inbox. Every verb works on any thread, whichever thread opened the store."""
    folder = tmp_path / "engine"
    store = on_another_thread((lambda: Store.open(folder / FILE_NAME)) if kind == "file" else Store.memory)
    # The Switchboard's own table and kinds: M0's one-writer rule (store.WRITERS) records seat.* verdicts as sb's.
    assert store.schema("sb.t", ["CREATE TABLE sb_t(v TEXT)"]) == 1
    with store.write("sb") as tx:
        tx.execute("INSERT INTO sb_t(v) VALUES ('loop')")
        assert tx.event("seat.waiting", program="[ap:PROG01]", why="threads") > 0
    assert store.event("sb", "seat.rested", program="[ap:PROG01]") > 0
    assert [e["kind"] for e in store.events()] == ["seat.waiting", "seat.rested"]
    with store.once("wake:inbox:1") as act:
        act.intend({"session": "cc-one"}, owner_module="msg", intent_kind="send", target_key="wake:inbox:1")
    assert [p.key for p in store.intents_pending()] == ["wake:inbox:1"]
    with store.once("wake:inbox:1") as act:
        assert act.done("delivered", {"by": "this thread"}) == "delivered"
    with store.once("wake:inbox:2") as act:
        act.intend({"session": "cc-two"}, owner_module="msg", intent_kind="send", target_key="wake:inbox:2")
        act.release()

    def worker_turn():   # and back again: a third thread writes and reads the same store
        with store.write("sb") as tx:
            tx.execute("INSERT INTO sb_t(v) VALUES ('executor')")
        with store.once("wake:inbox:3") as act:
            act.intend({"session": "cc-three"}, owner_module="msg", intent_kind="send",
                       target_key="wake:inbox:3")
        return [r["v"] for r in store.read("SELECT v FROM sb_t ORDER BY rowid")]
    assert asyncio.run(asyncio.to_thread(worker_turn)) == ["loop", "executor"]
    assert [p.key for p in store.intents_pending()] == ["wake:inbox:3"]
    copy = store.backup(tmp_path / "copies" / f"{kind}.sqlite3")
    assert [r["v"] for r in Store.open(copy).read("SELECT v FROM sb_t ORDER BY rowid")] == ["loop", "executor"]
    store.close()   # closed here, though another thread opened it
    if kind == "file":
        assert _open_under(folder.resolve()) == []


def test_a_reader_opened_on_one_thread_reads_on_every_other_and_refuses_every_write(tmp_path):
    """Store.reader (oc.sh meta, meta compare) takes the store's one lock and check_same_thread=False, as __init__ does
    (the integration fix in ed0cc101, [ap:351PB2]): opened on one thread, it reads on another and on an
    asyncio.to_thread executor, and stays read-only on each of them."""
    path = tmp_path / "engine" / FILE_NAME
    with Store.open(path) as live:
        live.schema("sb.t", ["CREATE TABLE sb_t(v TEXT)"])
        with live.write("sb") as tx:
            tx.execute("INSERT INTO sb_t(v) VALUES ('kept')")
    reader = on_another_thread(lambda: Store.reader(path))

    def rows():
        return [r["v"] for r in reader.read("SELECT v FROM sb_t")]

    def refused() -> list[str]:
        said = []
        with pytest.raises(WriteRefused) as caught:
            with reader.write("sb") as tx:
                tx.execute("INSERT INTO sb_t(v) VALUES ('written')")
        said.append(str(caught.value))
        with pytest.raises(WriteRefused) as caught:
            reader.read("UPDATE sb_t SET v='changed'")
        said.append(str(caught.value))
        return said

    assert rows() == ["kept"]                                          # the test's own thread
    assert on_another_thread(rows) == ["kept"]                         # a third thread
    assert asyncio.run(asyncio.to_thread(rows)) == ["kept"]            # an executor, as oc_managers reads
    said = asyncio.run(asyncio.to_thread(refused))
    assert "read-only store" in said[0] and "read() never writes" in said[1]
    assert on_another_thread(refused)
    on_another_thread(reader.close)                                    # closed from yet another thread
    with Store.open(path) as live:
        assert [r["v"] for r in live.read("SELECT v FROM sb_t")] == ["kept"]   # nothing was written


def test_a_read_snapshot_serves_the_table_census_and_is_refused_after_its_exit():
    """WO-1: engine.meta.index asks whatever storage it is handed for its tables, so a ReadSnapshot answers
    tables()/table_exists()/table_sql() from the open snapshot's ONE census (no per-call sqlite_master query), and
    every one of them is refused once the snapshot's context has ended."""
    store = Store.memory()
    store.schema("seats.t", ["CREATE TABLE seats_t(v TEXT)"])
    with store.read_snapshot() as snapshot:
        tables = snapshot.tables()
        assert "seats_t" in tables and "engine_once" in tables
        trace = []
        store.db.set_trace_callback(trace.append)
        try:
            assert snapshot.table_exists("seats_t") is True
            assert snapshot.table_exists("no_such_table") is False
            assert snapshot.table_sql("seats_t") == tables["seats_t"] and "CREATE TABLE seats_t" in tables["seats_t"]
            assert snapshot.table_sql("no_such_table") is None
        finally:
            store.db.set_trace_callback(None)
        assert not any("sqlite_master" in sql for sql in trace)   # the snapshot's census answers every call
    for call in (snapshot.tables, lambda: snapshot.table_exists("seats_t"), lambda: snapshot.table_sql("seats_t")):
        with pytest.raises(StoreError, match="this read snapshot has ended"):
            call()


def test_another_threads_write_waits_for_this_transaction_and_never_joins_it():
    """One connection, one transaction at a time: a write begun on another thread while this one is open waits for its
    end (as another process's write does), never nests into it (rolled back with it, though its own block ended
    cleanly) and is never refused as a second module's transaction."""
    store = Store.memory()
    store.schema("seats.t", ["CREATE TABLE seats_t(v TEXT)"])
    store.schema("meta.t", ["CREATE TABLE meta_t(v TEXT)"])
    outcome: dict = {}

    def theirs(module: str, trying: threading.Event):
        trying.set()
        try:
            with store.write(module) as tx:
                tx.execute(f"INSERT INTO {module}_t(v) VALUES ('theirs')")
            outcome[module] = "committed"
        except Exception as error:  # noqa: BLE001 — reported to the assertion below
            outcome[module] = f"{type(error).__name__}: {error}"

    for module in ("seats", "meta"):
        trying = threading.Event()
        worker = threading.Thread(target=theirs, args=(module, trying))
        with pytest.raises(RuntimeError, match="abandoned"):
            with store.write("seats") as tx:
                tx.execute("INSERT INTO seats_t(v) VALUES ('mine')")
                worker.start()
                assert trying.wait(10)
                time.sleep(0.3)   # the other thread has reached write() and waits there
                raise RuntimeError("abandoned")   # this transaction rolls back; theirs then runs on its own
        worker.join(10)
        assert outcome[module] == "committed"
    assert [r["v"] for r in store.read("SELECT v FROM seats_t")] == ["theirs"]
    assert [r["v"] for r in store.read("SELECT v FROM meta_t")] == ["theirs"]


def test_threads_sharing_one_store_see_only_whole_transactions_and_one_intent_wins(tmp_path):
    """Writers, readers and once-only racers on one shared file store: every write lands, no read ever sees inside
    another thread's open transaction, and of eight threads intending one key exactly one wins, as across processes.
    The racers all hold their act at once (a barrier): once() never locks the act itself, only its reads and records."""
    store = Store.open(tmp_path / "engine" / FILE_NAME)
    store.schema("seats.t", ["CREATE TABLE seats_t(writer INTEGER, n INTEGER, half INTEGER)"])
    torn: list = []
    winners: list = []
    errors: list = []
    gate = threading.Barrier(8)

    def writer(w):
        for n in range(40):
            with store.write("seats") as tx:
                tx.execute("INSERT INTO seats_t VALUES (?,?,0)", (w, n))
                time.sleep(0.0005)   # room for another thread to come in mid-transaction
                tx.execute("INSERT INTO seats_t VALUES (?,?,1)", (w, n))

    def reader():
        for _ in range(80):
            [(first, second)] = [tuple(r) for r in store.read(
                "SELECT COALESCE(SUM(half = 0), 0), COALESCE(SUM(half = 1), 0) FROM seats_t")]
            if first != second:
                torn.append((first, second))
            time.sleep(0.0003)

    def racer(r):
        with store.once("batch:B0141") as act:
            gate.wait(10)   # all eight hold the key's act, read before any intent
            try:
                act.intend({"by": r}, owner_module="msg", intent_kind="send", target_key="batch:B0141")
                winners.append(r)
            except OnceRefused:
                pass

    def guarded(work, arg):
        try:
            work(arg) if arg is not None else work()
        except BaseException as error:  # noqa: BLE001 — every thread's failure reaches the assertion
            errors.append(f"{work.__name__}: {type(error).__name__}: {error}")

    threads = ([threading.Thread(target=guarded, args=(writer, w)) for w in range(4)]
               + [threading.Thread(target=guarded, args=(reader, None)) for _ in range(2)]
               + [threading.Thread(target=guarded, args=(racer, r)) for r in range(8)])
    for t in threads:
        t.start()
    for t in threads:
        t.join(120)
    assert errors == [] and torn == []
    assert store.read("SELECT COUNT(*) FROM seats_t")[0][0] == 4 * 40 * 2
    assert len(winners) == 1
    assert [(p.key, p.intent) for p in store.intents_pending()] == [("batch:B0141", {"by": winners[0]})]


def test_a_thread_kept_waiting_on_the_store_is_refused_never_hung(monkeypatch):
    """A thread that holds the store and waits on another thread that needs it would wait forever; the waiting thread
    is refused after LOCK_SECONDS instead (nothing done), as SQLite refuses a process after its busy timeout."""
    import engine.store as engine_store
    monkeypatch.setattr(engine_store, "LOCK_SECONDS", 0.3)
    store = Store.memory()
    store.schema("seats.t", ["CREATE TABLE seats_t(v TEXT)"])
    with store.write("seats") as tx:
        tx.execute("INSERT INTO seats_t(v) VALUES ('held')")
        with pytest.raises(StoreError, match="in use by another thread for 0.3 s"):
            on_another_thread(lambda: store.read("SELECT v FROM seats_t"))
    assert [r["v"] for r in store.read("SELECT v FROM seats_t")] == ["held"]   # committed; the store is free again
    assert on_another_thread(lambda: [r["v"] for r in store.read("SELECT v FROM seats_t")]) == ["held"]
