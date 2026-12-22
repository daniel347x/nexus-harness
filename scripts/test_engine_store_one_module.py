"""P1.3 tests for I-1 store machinery, B2 transaction-interior floor checks, B4 static tables, and F1 guards."""
from __future__ import annotations

from importlib import import_module
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import textwrap
import threading
import time

import pytest

from engine.alloc.schema import SCHEMA as ALLOC_SCHEMA
from engine.desk.schema import DESK_SCHEMA
from engine.mark.schema import SCHEMA as MARK_SCHEMA
from engine.relay.schema import RELAY_SCHEMA
from engine.seats.forks import FORKS_SCHEMA
from engine.state.schema import ensure as ensure_state
import engine.store as engine_store
from engine.store import (
    ALLOWED_MODULE_COMPOSITIONS,
    ALLOWED_MODULE_PAIRS,
    ENGINE_SCHEMA,
    MODULES,
    RebuildTable,
    SCHEMA_CODE_VERSIONS,
    StaleBuildError,
    StateWakeSignalError,
    Store,
    StoreError,
    WriteRefused,
    _canonical_live_path,
)

SCRIPTS = Path(__file__).resolve().parent


def _open_under(folder: Path) -> list[str]:
    held = []
    for fd in os.listdir("/proc/self/fd"):
        try:
            target = os.readlink(f"/proc/self/fd/{fd}")
        except OSError:
            continue
        if target.startswith(f"{folder}/"):
            held.append(target)
    return held


def test_write_takes_one_module():
    # Deleted legacy symbols must be absent.
    for deleted in (
        "OUTBOX_WRITES", "_normalize_modules", "CODE_SCHEMA_MODULES", "_RESOLVED_CODE_VERSIONS",
        "_code_version_for", "RESTORE_MARKER_NAME", "_classify_restore_marker",
        "Act", "Pending", "OnceRefused", "OnceCancelled", "EVENT_KINDS", "WRITERS",
    ):
        assert not hasattr(engine_store, deleted), f"{deleted} must be deleted from engine.store"
    for deleted_attr in (
        "OUTBOX_WRITES", "once", "intents_pending", "pending_once", "event", "events",
        "restore_marker_state", "_consume_restore_marker", "_enforce_intend_floor", "_once_row",
    ):
        assert not hasattr(Store, deleted_attr), f"Store.{deleted_attr} must be deleted"

    assert MODULES == (
        "engine", "state", "seats", "desk", "alloc", "mark", "prog", "relay", "warm",
        "optimizer", "purge", "supervision", "operations", "dev_roots", "snapshots",
        "login", "app", "refusals", "neon_gate", "proxy",
    )
    assert ALLOWED_MODULE_PAIRS == frozenset({
        ("alloc", "state"),
        ("desk", "state"),
        ("operations", "state"),
        ("purge", "state"),
        ("state", "supervision"),
    })
    assert len(ALLOWED_MODULE_COMPOSITIONS) == 17
    assert ALLOWED_MODULE_PAIRS == frozenset(c for c in ALLOWED_MODULE_COMPOSITIONS if len(c) == 2)
    assert all("warm" not in c for c in ALLOWED_MODULE_COMPOSITIONS)
    assert {c for c in ALLOWED_MODULE_COMPOSITIONS if "desk" in c} == {
        ("desk", "state"),
        # [ap:40QKKD] §5.5, [ap:YO65YU] M-26444/M-26447: X22 retires supervision, not purge.
        ("desk", "state", "supervision"),
    }

    store = Store.memory()
    try:
        # Real kept schemas install cleanly, including exact-table 'seats' with FORKS_SCHEMA indexes.
        assert store.schema("seats.forks", FORKS_SCHEMA) == 1
        assert store.schema("mark", MARK_SCHEMA) == 2
        assert store.schema("desk", DESK_SCHEMA) == 4
        assert store.schema("relay", RELAY_SCHEMA) == 2

        # Exact-table ownership on 'seats': seats_fork_reports / seats_fork_programs allowed; seats_other refused.
        with store.write("seats") as tx:
            tx.execute(
                "INSERT INTO seats_fork_reports("
                "fork_session, manager_session_num, manager_session_id, fork_kind, route_kind, reported_at"
                ") VALUES ('cc-1', 1, 'cc-mgr', 'quick_fork', 'done', 1.0)"
            )
            # Explicit REINDEX of an owned exact-table index and owned table (incl. sqlite_autoindex_*) succeeds.
            tx.execute("REINDEX seats_fork_reports_manager_idx")
            tx.execute("REINDEX seats_fork_reports")
            # Reads of other modules' tables stay open inside a write transaction.
            assert tx.execute("SELECT COUNT(*) FROM mark_meta").fetchone()[0] == 0

        # P1.3.R6 disposition: exact-table module CANNOT REINDEX another module's table, autoindex,
        # or an index whose name happens to share an owned-table prefix.
        with pytest.raises(WriteRefused):
            with store.write("seats") as tx:
                tx.execute("REINDEX mark_meta")
        with pytest.raises(WriteRefused):
            with store.write("seats") as tx:
                tx.execute("REINDEX mark_marks_subject")
        # Create a spoof-named index on mark_meta via trusted SQL and confirm seats cannot REINDEX it.
        store._run("CREATE INDEX seats_fork_reports_spoof ON mark_meta(updated_at)")
        with pytest.raises(WriteRefused):
            with store.write("seats") as tx:
                tx.execute("REINDEX seats_fork_reports_spoof")

        with pytest.raises(WriteRefused):
            with store.write("seats") as tx:
                tx.execute("CREATE TABLE seats_tenures(id INTEGER PRIMARY KEY)")
        with pytest.raises(WriteRefused):
            with store.write("seats") as tx:
                tx.execute("CREATE TABLE seats_other(id INTEGER PRIMARY KEY)")

        # Prefix ownership on 'mark' refuses writing 'seats' or 'desk' tables, rolling back cleanly.
        with pytest.raises(WriteRefused):
            with store.write("mark") as tx:
                tx.execute("INSERT INTO mark_meta(key, value, updated_at) VALUES ('k', 'v', 1.0)")
                tx.execute("DELETE FROM seats_fork_reports")
        assert store.read("SELECT * FROM mark_meta") == []
        assert store.read("SELECT COUNT(*) FROM seats_fork_reports")[0][0] == 1

        # Subset nesting allowed: single inside single, single inside declared pair.
        with store.write("mark") as outer:
            outer.execute("INSERT INTO mark_meta(key, value, updated_at) VALUES ('a', '1', 1.0)")
            with store.write("mark") as inner:
                inner.execute("INSERT INTO mark_meta(key, value, updated_at) VALUES ('b', '2', 1.0)")
        assert len(store.read("SELECT * FROM mark_meta")) == 2

        with store.write(("desk", "state")) as outer:
            with store.write("desk") as inner:
                inner.execute(
                    "INSERT INTO desk_counters(key, value, updated_at_ms) VALUES ('c1', 1, 1000)"
                )
        assert store.read("SELECT value FROM desk_counters WHERE key='c1'")[0][0] == 1

        # Widening inside an open transaction refused with StoreError.
        with pytest.raises(StoreError):
            with store.write("desk"):
                with store.write(("desk", "state")):
                    pass
        with pytest.raises(StoreError):
            with store.write("desk"):
                with store.write("mark"):
                    pass

        # Argument validation BEFORE BEGIN IMMEDIATE refuses lists, sets, duplicates, reversed tuples,
        # other multi-module tuples, and every module name MODULES lacks, naming the rejected value.
        bad_modules = [
            ["desk", "state"],
            {"desk", "state"},
            ("desk", "desk"),
            ("state", "desk"),
            ("state", "alloc"),
            ("supervision", "state"),
            ("warm", "state"),
            ("desk", "operations", "state"),
            ("desk",),
            ("desk", "mark"),
            ("strand", "msg"),
            ("prog", "desk"),
            ("meta", "prog"),
            "meta",
            "sb",
            "msg",
            "strand",
            "dk",
            "history",
            "",
            123,
        ]
        for bad in bad_modules:
            with pytest.raises(StoreError) as exc_info:
                with store.write(bad):
                    pass
            assert repr(bad) in str(exc_info.value) or str(bad) in str(exc_info.value)
            assert not store.db.in_transaction
    finally:
        store.close()


def test_open_reads_no_restore_marker(tmp_path):
    # 1. Valid and corrupt restore-marker.json beside a store are completely ignored (never read/consumed/quarantined).
    valid_dir = tmp_path / "valid_case"
    valid_dir.mkdir()
    marker = valid_dir / "restore-marker.json"
    marker_body = '{"schema_version": 1, "group": "N", "snapshot": "s1", "restored_at": "2026-12-14", "engine_db": "x"}\n'
    marker.write_text(marker_body, encoding="utf-8")

    with Store.open(valid_dir / "engine.sqlite3", create=True) as store:
        assert marker.read_text(encoding="utf-8") == marker_body
        tables = store.tables()
        for dropped in ("engine_once", "engine_heartbeat", "engine_events", "engine_restore_receipts"):
            assert dropped not in tables
        row = store.read(
            "SELECT version, min_writer_version, min_reader_version FROM engine_schema WHERE name='engine'"
        )[0]
        assert (row["version"], row["min_writer_version"], row["min_reader_version"]) == (11, 11, 10)

    corrupt_dir = tmp_path / "corrupt_case"
    corrupt_dir.mkdir()
    corrupt_marker = corrupt_dir / "restore-marker.json"
    corrupt_marker.write_text("{corrupt", encoding="utf-8")
    with Store.open(corrupt_dir / "engine.sqlite3", create=True):
        assert corrupt_marker.exists()
        assert corrupt_marker.read_text(encoding="utf-8") == "{corrupt"
        assert [p.name for p in corrupt_dir.glob("restore-marker*")] == ["restore-marker.json"]

    # 2. Pre-v9 3-column engine_schema DB carrying cut engine tables gets floor columns added, drops cut tables,
    #    and persists (version=10, min_writer_version=10, min_reader_version=10) on the very first open.
    pre_v9 = tmp_path / "pre_v9.sqlite3"
    raw = sqlite3.connect(pre_v9)
    raw.executescript(
        "CREATE TABLE engine_schema(name TEXT PRIMARY KEY, version INTEGER NOT NULL, updated_at REAL NOT NULL);"
        "INSERT INTO engine_schema VALUES ('engine', 8, 1.0);"
        "CREATE TABLE engine_once(key TEXT PRIMARY KEY);"
        "CREATE TABLE engine_heartbeat(id INTEGER PRIMARY KEY);"
        "CREATE TABLE engine_events(id INTEGER PRIMARY KEY);"
        "CREATE TABLE engine_restore_receipts(receipt_id TEXT PRIMARY KEY);"
    )
    raw.commit()
    raw.close()
    with Store.open(pre_v9) as upgraded:
        tables = upgraded.tables()
        for dropped in ("engine_once", "engine_heartbeat", "engine_events", "engine_restore_receipts"):
            assert dropped not in tables
        row = upgraded.read(
            "SELECT version, min_writer_version, min_reader_version FROM engine_schema WHERE name='engine'"
        )[0]
        assert (row["version"], row["min_writer_version"], row["min_reader_version"]) == (11, 11, 10)

    # 3. Pre-v9 3-column DB with an unlisted schema row refuses with StoreError BEFORE ALTER TABLE mutates it (P1.3.R3).
    pre_v9_bad = tmp_path / "pre_v9_bad.sqlite3"
    raw = sqlite3.connect(pre_v9_bad)
    raw.executescript(
        "CREATE TABLE engine_schema(name TEXT PRIMARY KEY, version INTEGER NOT NULL, updated_at REAL NOT NULL);"
        "INSERT INTO engine_schema VALUES ('engine', 8, 1.0);"
        "INSERT INTO engine_schema VALUES ('bogus.unlisted', 1, 1.0);"
        "CREATE TABLE engine_once(key TEXT PRIMARY KEY);"
    )
    raw.commit()
    raw.close()
    with pytest.raises(StoreError, match="bogus.unlisted"):
        Store.open(pre_v9_bad)
    check = sqlite3.connect(pre_v9_bad)
    cols = {r[1] for r in check.execute("PRAGMA table_info(engine_schema)").fetchall()}
    tables_after = {r[0] for r in check.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
    check.close()
    assert "min_writer_version" not in cols and "min_reader_version" not in cols
    assert "engine_once" in tables_after


def test_engine_floor_fences_an_old_build(tmp_path):
    path = tmp_path / "floor.sqlite3"
    with Store.open(path, create=True) as store:
        store.schema("mark", MARK_SCHEMA)

    # Simulate a newer build raising engine's floors to 12.
    raw = sqlite3.connect(path)
    raw.execute("UPDATE engine_schema SET version=12, min_writer_version=12, min_reader_version=12 WHERE name='engine'")
    raw.commit()
    raw.close()

    with pytest.raises(StaleBuildError) as open_exc:
        Store.open(path)
    assert open_exc.value.schema_name == "engine" and open_exc.value.disk_floor == 12

    with pytest.raises(StaleBuildError) as reader_exc:
        Store.reader(path, raise_on_stale=True)
    assert reader_exc.value.floor_kind == "reader" and reader_exc.value.disk_floor == 12

    # raise_on_stale=False keeps reader open and records reader_stale_error; check_reader_floors raises live.
    with Store.reader(path, raise_on_stale=False) as reader:
        assert isinstance(reader.reader_stale_error, StaleBuildError)
        with pytest.raises(StaleBuildError):
            reader.check_reader_floors()

    # B2 mandatory queued-writer case: Writer B opens before the floor bump, enters Store.write(),
    # blocks waiting on SQLite's write lock inside BEGIN IMMEDIATE while Writer A raises the engine floor
    # and commits; Writer B then enforces the floor inside its outermost BEGIN IMMEDIATE, refuses with
    # StaleBuildError, rolls back, and writes ZERO bytes.
    qpath = tmp_path / "queued.sqlite3"
    store_a = Store.open(qpath, create=True)
    store_a.schema("mark", MARK_SCHEMA)
    store_b = Store.open(qpath)
    try:
        b_entering_begin = threading.Event()
        b_outcome: dict[str, object] = {}

        orig_run = store_b._run

        def traced_run(sql, args=()):
            if sql == "BEGIN IMMEDIATE":
                b_entering_begin.set()
            return orig_run(sql, args)

        store_b._run = traced_run

        def writer_b():
            try:
                with store_b.write("mark") as tx:
                    tx.execute("INSERT INTO mark_meta(key, value, updated_at) VALUES ('stale', 'bad', 1.0)")
                b_outcome["result"] = "committed"
            except BaseException as exc:  # noqa: BLE001
                b_outcome["error"] = exc

        # Writer A takes SQLite's write lock BEFORE Writer B begins.
        store_a._run("BEGIN IMMEDIATE")
        t = threading.Thread(target=writer_b)
        t.start()
        assert b_entering_begin.wait(10.0), "Writer B never reached BEGIN IMMEDIATE"
        time.sleep(0.15)  # allow Writer B to block on SQLite's file write lock inside BEGIN IMMEDIATE

        # Writer A commits the raised engine writer floor while Writer B is queued on the lock.
        store_a._run("UPDATE engine_schema SET version=12, min_writer_version=12 WHERE name='engine'")
        store_a._run("COMMIT")

        t.join(15.0)
        assert not t.is_alive(), "Writer B hung"
        err = b_outcome.get("error")
        assert isinstance(err, StaleBuildError), f"expected StaleBuildError, got {b_outcome!r}"
        assert err.schema_name == "engine" and err.disk_floor == 12 and err.code_version == 11
        assert not store_b.db.in_transaction
        assert store_a.read("SELECT * FROM mark_meta") == []
    finally:
        store_b.close()
        store_a.close()


def test_unknown_schema_name_refused(tmp_path):
    folder = (tmp_path / "unknown_dir").resolve()
    folder.mkdir()
    path = folder / "engine.sqlite3"
    with Store.open(path, create=True) as store:
        store.schema("mark", MARK_SCHEMA)
        # Store.schema refuses unlisted and retired names immediately.
        with pytest.raises(StoreError, match="unlisted.part"):
            store.schema("unlisted.part", ["CREATE TABLE mark_x(a)"])
        with pytest.raises(StoreError, match="meta.index"):
            store.schema("meta.index", ["CREATE TABLE meta_x(a)"])

    # Open a live writer & reader BEFORE injecting an unlisted schema row (even with floors = 0).
    live_writer = Store.open(path)
    live_reader = Store.reader(path)
    try:
        raw = sqlite3.connect(path)
        raw.execute("INSERT INTO engine_schema VALUES ('unknown.ghost', 1, 1.0, 0, 0)")
        raw.commit()
        raw.close()

        # 1. Store.open refuses naming the unlisted schema (even when engine is already v10).
        with pytest.raises(StoreError, match="unknown.ghost"):
            Store.open(path)

        # 2. Store.write refuses inside outermost BEGIN IMMEDIATE with zero rows written.
        with pytest.raises(StoreError, match="unknown.ghost"):
            with live_writer.write("mark") as tx:
                tx.execute("INSERT INTO mark_meta(key, value, updated_at) VALUES ('k', 'v', 1.0)")
        assert not live_writer.db.in_transaction
        assert live_writer.read("SELECT * FROM mark_meta") == []

        # 3. Store.check_reader_floors on already-open reader refuses unconditionally.
        with pytest.raises(StoreError, match="unknown.ghost"):
            live_reader.check_reader_floors()
    finally:
        live_writer.close()
        live_reader.close()

    # 4. Store.reader(raise_on_stale=False) propagates StoreError unconditionally AND closes db (no fd leak),
    #    even when a stale floor is ALSO present on another row (P1.3.R4).
    raw = sqlite3.connect(path)
    raw.execute("UPDATE engine_schema SET min_reader_version=99 WHERE name='engine'")
    raw.commit()
    raw.close()
    assert _open_under(folder) == []
    with pytest.raises(StoreError, match="unknown.ghost"):
        Store.reader(path, raise_on_stale=False)
    assert _open_under(folder) == []

    # 5. Pre-v9 3-column store with an unlisted schema row also refuses in Store.reader (P1.3.R4).
    pre_v9_path = folder / "pre_v9_reader.sqlite3"
    raw = sqlite3.connect(pre_v9_path)
    raw.executescript(
        "CREATE TABLE engine_schema(name TEXT PRIMARY KEY, version INTEGER NOT NULL, updated_at REAL NOT NULL);"
        "INSERT INTO engine_schema VALUES ('engine', 8, 1.0);"
        "INSERT INTO engine_schema VALUES ('unknown.prev9', 1, 1.0);"
    )
    raw.commit()
    raw.close()
    with pytest.raises(StoreError, match="unknown.prev9"):
        Store.reader(pre_v9_path, raise_on_stale=False)
    assert _open_under(folder) == []


def test_retired_names_admitted_until_cutover(tmp_path):
    retired_entries = {name: ver for name, (ver, status) in SCHEMA_CODE_VERSIONS.items() if status == "retired"}
    assert len(retired_entries) == 23
    # Both 12-12 w4e fixture schemas are admitted retired until 7c drops them; login, app, refusals, operations, neon_gate & proxy landed (kept).
    assert retired_entries["desk.w4e_fixture"] == 1
    assert retired_entries["mark.w4e_fixture"] == 1
    assert SCHEMA_CODE_VERSIONS["login"] == (1, "kept")
    assert SCHEMA_CODE_VERSIONS["app"] == (1, "kept")
    assert SCHEMA_CODE_VERSIONS["refusals"] == (1, "kept")
    assert SCHEMA_CODE_VERSIONS["operations"] == (3, "kept")
    assert SCHEMA_CODE_VERSIONS["neon_gate"] == (1, "kept")
    assert SCHEMA_CODE_VERSIONS["proxy"] == (1, "kept")
    assert SCHEMA_CODE_VERSIONS["prog.boom"] == (4, "kept")

    path = tmp_path / "retired.sqlite3"
    with Store.open(path, create=True) as store:
        store.schema("mark", MARK_SCHEMA)

    raw = sqlite3.connect(path)
    for name, ver in retired_entries.items():
        raw.execute("INSERT INTO engine_schema VALUES (?, ?, 1.0, ?, ?)", (name, ver, ver, ver))
    raw.commit()
    raw.close()

    with Store.open(path) as store:
        with store.write("mark") as tx:
            tx.execute("INSERT INTO mark_meta(key, value, updated_at) VALUES ('ok', '1', 1.0)")
        assert store.read("SELECT value FROM mark_meta WHERE key='ok'")[0][0] == "1"

    with Store.reader(path, raise_on_stale=True) as reader:
        assert reader.read("SELECT value FROM mark_meta WHERE key='ok'")[0][0] == "1"

    # Unlisted schema names (such as unknown fixtures) are still refused loudly.
    for unlisted in ("unlisted.future", "desk.unlisted_fixture"):
        ex_path = tmp_path / f"{unlisted}.sqlite3"
        with Store.open(ex_path, create=True):
            pass
        raw = sqlite3.connect(ex_path)
        raw.execute("INSERT INTO engine_schema VALUES (?, 1, 1.0, 0, 0)", (unlisted,))
        raw.commit()
        raw.close()
        with pytest.raises(StoreError, match=unlisted):
            Store.open(ex_path)


def test_cutover_7a_runs_each_kept_schema(tmp_path):
    """P1 pending check activated in 2h: cutover.apply_7a runs every kept schema built on this branch
    (22 non-engine kept schemas incl. state v7, desk v4, prog.boom v3, relay v2, optimizer v1, supervision v1,
    purge v1, dev_roots v1, snapshots v1, login v1, app v1, refusals v1, operations v1, neon_gate v1,
    proxy v1, plus engine v11) idempotently with zero baton tables."""
    from engine.state import cutover

    path = tmp_path / "cutover_7a.sqlite3"
    first = cutover.apply_7a(path)
    second = cutover.apply_7a(path)

    expected_non_engine_kept = {
        "state", "seats.forks", "desk", "alloc", "mark",
        "prog.records", "prog.boom", "prog.cards", "prog.reports",
        "relay", "warm", "optimizer", "supervision", "purge", "dev_roots", "snapshots",
        "login", "app", "refusals", "operations", "neon_gate", "proxy",
    }
    expected_kept = {k: v for k, (v, status) in SCHEMA_CODE_VERSIONS.items() if status == "kept"}
    assert set(first["kept_schemas"]) == expected_non_engine_kept == set(expected_kept) - {"engine"}
    assert len(first["kept_schemas"]) == 22
    assert first["engine_version"] == expected_kept["engine"] == 11
    assert first["engine_floors"] == [11, 10]
    for name in first["kept_schemas"]:
        assert first["versions"][name] == expected_kept[name]
    assert second["versions"] == first["versions"]
    assert second["engine_floors"] == [11, 10]

    with Store.reader(path, raise_on_stale=True) as reader:
        rows = {
            r["name"]: (int(r["version"]), int(r["min_writer_version"]), int(r["min_reader_version"]))
            for r in reader.read("SELECT name, version, min_writer_version, min_reader_version FROM engine_schema")
        }
        assert set(rows) == set(expected_kept)
        assert rows["engine"] == (11, 11, 10)
        # Preserved lifecycle, close, stop-receipt, OpenCode stop-act backfill, and programs.folder_name steps.
        assert rows["state"] == (20, 20, 19)
        assert rows["prog.reports"] == (2, 2, 1)
        assert rows["desk"] == (4, 4, 4)
        assert rows["prog.boom"] == (4, 4, 4)
        assert rows["relay"] == (2, 2, 2)
        assert rows["warm"][0] == 2
        assert rows["supervision"] == (1, 1, 1)
        assert rows["purge"] == (1, 1, 1)
        assert rows["dev_roots"] == (1, 1, 1)
        assert rows["snapshots"] == (1, 1, 1)
        assert rows["login"][0] == 1
        assert rows["app"][0] == 1
        assert rows["refusals"][0] == 1
        assert rows["operations"] == (3, 1, 1)
        assert rows["neon_gate"][0] == 1
        assert rows["proxy"][0] == 1
        for baton in cutover.BATON_TABLES:
            assert not reader.table_exists(baton)


def test_kept_schema_steps_name_no_baton_table():
    kept_on_branch = {
        "engine": ("engine.store", "ENGINE_SCHEMA"),
        "state": ("engine.state.schema", "STATE_SCHEMA"),
        "seats.forks": ("engine.seats.forks", "FORKS_SCHEMA"),
        "desk": ("engine.desk.schema", "DESK_SCHEMA"),
        "alloc": ("engine.alloc.schema", "SCHEMA"),
        "mark": ("engine.mark.schema", "SCHEMA"),
        "prog.records": ("engine.prog.schema", "PROG_SCHEMA"),
        "prog.boom": ("engine.prog.boom", "BOOM_SCHEMA"),
        "prog.cards": ("engine.prog.cards", "CARDS_SCHEMA"),
        "prog.reports": ("engine.prog.reports", "REPORTS_SCHEMA"),
        "relay": ("engine.relay.schema", "RELAY_SCHEMA"),
        "optimizer": ("engine.optimizer.schema", "OPTIMIZER_SCHEMA"),
        "supervision": ("engine.supervision.schema", "SUPERVISION_SCHEMA"),
        "purge": ("engine.purge.schema", "PURGE_SCHEMA"),
        "dev_roots": ("engine.dev_roots.schema", "DEV_ROOTS_SCHEMA"),
        "snapshots": ("engine.snapshots.schema", "SNAPSHOTS_SCHEMA"),
        "login": ("engine.login.schema", "LOGIN_SCHEMA"),
        "app": ("engine.app.schema", "APP_SCHEMA"),
        "refusals": ("engine.refusals.schema", "REFUSALS_SCHEMA"),
        "operations": ("engine.operations.schema", "OPERATIONS_SCHEMA"),
        "neon_gate": ("engine.neon_gate.schema", "NEON_GATE_SCHEMA"),
        "proxy": ("engine.proxy.schema", "PROXY_SCHEMA"),
    }
    kept_declared = {k for k, (_, status) in SCHEMA_CODE_VERSIONS.items() if status == "kept"}
    assert set(kept_on_branch) | {"warm"} == kept_declared
    assert SCHEMA_CODE_VERSIONS["warm"] == (2, "kept")

    baton_tables = (
        "prog_bookkeeping_meta",
        "prog_bookkeeping_reclaim",
        "prog_bookkeeping_rows",
        "prog_conductor_items",
        "prog_conductor_state",
        "prog_ledger_items",
        "prog_operation_journals",
    )
    for name, (mod_path, attr) in kept_on_branch.items():
        steps = getattr(import_module(mod_path), attr)
        expected_ver, status = SCHEMA_CODE_VERSIONS[name]
        assert status == "kept"
        assert len(steps) == expected_ver, f"{name}: len({attr})={len(steps)} != literal {expected_ver}"
        for step in steps:
            stmts = [step.create_sql, *step.index_sql] if isinstance(step, RebuildTable) else (
                [step] if isinstance(step, str) else list(step)
            )
            for stmt in stmts:
                lower = stmt.lower()
                for baton in baton_tables:
                    assert baton not in lower, f"{name} mentions baton table {baton!r}"


def test_open_refuses_live_store_in_test():
    import conftest

    before = len(conftest._LIVE_ENGINE_STORE_OPENS)
    with pytest.raises(StoreError, match="live_store_refused_in_test"):
        Store.open(_canonical_live_path())
    assert len(conftest._LIVE_ENGINE_STORE_OPENS) == before, (
        "F1 must raise StoreError BEFORE conftest's sqlite3.connect audit hook fires"
    )


def test_open_refuses_live_store_from_checkout():
    """F1 checkout guard tested in a clean subprocess with pytest/test env stripped and an audit hook guard (P1.3.R7)."""
    env = {
        k: v
        for k, v in os.environ.items()
        if k not in ("OC_TEST_ISOLATION", "PYTEST_CURRENT_TEST", "OC_ENGINE_DIR")
    }
    env["PYTHONPATH"] = str(SCRIPTS)
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    probe = textwrap.dedent("""
        import sys
        from pathlib import Path
        from engine.store import Store, StoreError, _canonical_live_path, _is_unadmitted_git_checkout

        assert "pytest" not in sys.modules
        live = _canonical_live_path()
        hook_fired = []

        def guard(event, args):
            if event != "sqlite3.connect":
                return
            raw = args[0] if args else None
            if raw is None or isinstance(raw, bytes):
                return
            text = os.fspath(raw) if not isinstance(raw, str) else raw
            if text.startswith("file:"):
                text = text[5:].split("?", 1)[0]
            try:
                if Path(text).expanduser().resolve() == live:
                    hook_fired.append(text)
                    raise RuntimeError("audit_hook_caught_live_connect")
            except OSError:
                return

        import os
        sys.addaudithook(guard)
        assert _is_unadmitted_git_checkout() is True
        try:
            Store.open(live)
        except StoreError as exc:
            assert "live_store_refused_from_checkout" in str(exc), str(exc)
        else:
            raise AssertionError("Store.open(live) did not raise StoreError")
        assert hook_fired == [], f"audit hook fired: {hook_fired}"
        print("OK")
    """)
    res = subprocess.run([sys.executable, "-c", probe], env=env, capture_output=True, text=True, timeout=30)
    assert res.returncode == 0, f"stdout={res.stdout!r}\nstderr={res.stderr!r}"
    assert res.stdout.strip() == "OK"


def test_open_refuses_mnt_path():
    with pytest.raises(StoreError, match="never under /mnt/"):
        Store.open("/mnt/c/tmp/p1-f1-never-created/engine.sqlite3")


def test_two_static_pairs_admitted_any_other_set_refused():
    store = Store.memory()
    try:
        # [ap:40QKKD] §2.1, [ap:YO65YU], [ap:MTAN2E] rev 2, [ap:T97NBK] rev 2: all kept state steps apply in one schema transaction.
        assert ensure_state(store) == 20
        assert store.schema("desk", DESK_SCHEMA) == 4
        assert store.schema("alloc", ALLOC_SCHEMA) == 4
        assert store.schema("mark", MARK_SCHEMA) == 2

        # 1. ("desk", "state") writes desk_counters + messages atomically, admits subset nesting,
        #    and refuses mark_meta with WriteRefused rolling back both tables.
        with store.write(("desk", "state")) as tx:
            tx.execute("INSERT INTO desk_counters(key, value, updated_at_ms) VALUES ('pair-d', 1, 1000)")
            tx.execute(
                'INSERT INTO messages(key, kind, "to", wake, delivery, created_at, state, claims) '
                "VALUES ('m-desk-1', 'steer', 'cc-1', 'now', 'steer', 1.0, 'waiting', 0)"
            )
            with store.write("desk") as inner_desk:
                inner_desk.execute("INSERT INTO desk_counters(key, value, updated_at_ms) VALUES ('pair-d2', 2, 1001)")
            with store.write("state") as inner_state:
                inner_state.execute(
                    'INSERT INTO messages(key, kind, "to", wake, delivery, created_at, state, claims) '
                    "VALUES ('m-desk-2', 'steer', 'cc-1', 'now', 'steer', 2.0, 'waiting', 0)"
                )
        assert sorted(r["key"] for r in store.read("SELECT key FROM desk_counters")) == ["pair-d", "pair-d2"]
        assert sorted(r["key"] for r in store.read("SELECT key FROM messages")) == ["m-desk-1", "m-desk-2"]

        with pytest.raises(WriteRefused):
            with store.write(("desk", "state")) as tx:
                tx.execute("INSERT INTO desk_counters(key, value, updated_at_ms) VALUES ('pair-d-rb', 9, 1002)")
                tx.execute(
                    'INSERT INTO messages(key, kind, "to", wake, delivery, created_at, state, claims) '
                    "VALUES ('m-desk-rb', 'steer', 'cc-1', 'now', 'steer', 3.0, 'waiting', 0)"
                )
                tx.execute("INSERT INTO mark_meta(key, value, updated_at) VALUES ('bad', '1', 1.0)")
        assert store.read("SELECT * FROM desk_counters WHERE key='pair-d-rb'") == []
        assert store.read("SELECT * FROM messages WHERE key='m-desk-rb'") == []
        assert store.read("SELECT * FROM mark_meta") == []

        # 2. ("alloc", "state") writes alloc_program_policy + messages atomically, admits subset nesting,
        #    and refuses mark_meta with WriteRefused rolling back both tables.
        with store.write(("alloc", "state")) as tx:
            tx.execute(
                "INSERT INTO alloc_program_policy(program, state, updated_by, updated_at, version) "
                "VALUES ('[ap:PAIR01]', 'active', 'cc-1', 1.0, 1)"
            )
            tx.execute(
                'INSERT INTO messages(key, kind, "to", wake, delivery, created_at, state, claims) '
                "VALUES ('m-alloc-1', 'steer', 'cc-1', 'now', 'steer', 4.0, 'waiting', 0)"
            )
            with store.write("alloc") as inner_alloc:
                inner_alloc.execute(
                    "INSERT INTO alloc_program_policy(program, state, updated_by, updated_at, version) "
                    "VALUES ('[ap:PAIR02]', 'active', 'cc-1', 2.0, 1)"
                )
            with store.write("state") as inner_state:
                inner_state.execute(
                    'INSERT INTO messages(key, kind, "to", wake, delivery, created_at, state, claims) '
                    "VALUES ('m-alloc-2', 'steer', 'cc-1', 'now', 'steer', 5.0, 'waiting', 0)"
                )
        assert sorted(r["program"] for r in store.read("SELECT program FROM alloc_program_policy")) == [
            "[ap:PAIR01]",
            "[ap:PAIR02]",
        ]
        assert sorted(
            r["key"] for r in store.read("SELECT key FROM messages WHERE key LIKE 'm-alloc-%'")
        ) == ["m-alloc-1", "m-alloc-2"]

        with pytest.raises(WriteRefused):
            with store.write(("alloc", "state")) as tx:
                tx.execute(
                    "INSERT INTO alloc_program_policy(program, state, updated_by, updated_at, version) "
                    "VALUES ('[ap:PAIRRB]', 'active', 'cc-1', 3.0, 1)"
                )
                tx.execute(
                    'INSERT INTO messages(key, kind, "to", wake, delivery, created_at, state, claims) '
                    "VALUES ('m-alloc-rb', 'steer', 'cc-1', 'now', 'steer', 6.0, 'waiting', 0)"
                )
                tx.execute("INSERT INTO mark_meta(key, value, updated_at) VALUES ('bad', '1', 1.0)")
        assert store.read("SELECT * FROM alloc_program_policy WHERE program='[ap:PAIRRB]'") == []
        assert store.read("SELECT * FROM messages WHERE key='m-alloc-rb'") == []
        assert store.read("SELECT * FROM mark_meta") == []

        # 3. Every other module set raises StoreError naming the rejected value BEFORE BEGIN IMMEDIATE.
        trace: list[str] = []
        store.db.set_trace_callback(trace.append)
        try:
            rejected = [
                ("state", "desk"),
                ("state", "alloc"),
                ("supervision", "state"),
                ("warm", "state"),
                ("desk", "alloc"),
                ("desk", "mark"),
                ("mark", "state"),
                ("prog", "state"),
                ("desk", "state", "alloc"),
                ("desk", "operations", "state"),
                ["desk", "state"],
                {"desk", "state"},
                ("desk", "desk"),
                ("state", "state"),
                ("unlisted", "state"),
                "unlisted",
            ]
            for bad in rejected:
                with pytest.raises(StoreError) as exc_info:
                    with store.write(bad):
                        pass
                assert repr(bad) in str(exc_info.value) or str(bad) in str(exc_info.value)
                assert not store.db.in_transaction
            assert trace == []
        finally:
            store.db.set_trace_callback(None)
    finally:
        store.close()
