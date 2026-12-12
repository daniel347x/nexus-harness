"""W5-B.6 breaking-epoch fence ([ap:DUGY0A] §3.4, [ap:RNQJZT]): explicit Store floors, the CLI exit-75 seam, the keeper's
stop, and the resident hosts' non-destructive answers.

The fence is deliberately narrow: only a breaking release raises ``min_writer_version``/``min_reader_version``, an
additive release leaves both at 0, and ``Act.done``/``Act.release`` never raise — so an already executed side effect
always records its receipt. Every test here proves one of those boundaries, or the process behaviour around it.
"""
from __future__ import annotations

import ast
import asyncio
import importlib
import importlib.util
import json
from pathlib import Path
import re
import sqlite3
import subprocess
import sys
from types import SimpleNamespace

import pytest

from engine.store import (CODE_SCHEMA_MODULES, ENGINE_SCHEMA, OUTBOX_WRITES, StaleBuildError, Store, _code_version_for)

SCRIPTS = Path(__file__).resolve().parent
REPO = SCRIPTS.parent
PANE = REPO / "transcription-pane"
V2 = REPO / "manager-v2"
NOOP = (("SELECT 1",),)   # a breaking release with no DDL appends exactly this one step
STALE = ("engine", len(ENGINE_SCHEMA) + 1, len(ENGINE_SCHEMA))


def _old_schema(path: Path, version: int = 8) -> None:
    """A store file as an engine build before W5-B.6 wrote it: engine_schema with no floor columns."""
    db = sqlite3.connect(path)
    db.execute("CREATE TABLE engine_schema(name TEXT PRIMARY KEY, version INTEGER NOT NULL, updated_at REAL NOT NULL)")
    db.execute("INSERT INTO engine_schema VALUES ('engine', ?, 1.0)", (version,))
    db.commit()
    db.close()


def _breaking_engine(steps_extra=NOOP, **floors):
    return tuple(ENGINE_SCHEMA) + tuple(steps_extra), floors


def test_a_pre_step_9_store_hydrates_for_a_writer_and_a_reader(tmp_path):
    path = tmp_path / "engine.sqlite3"
    _old_schema(path)
    store = Store.open(path)
    try:
        assert store._versions["engine"] == len(ENGINE_SCHEMA)      # Step 9 applied, no OperationalError
        assert store._has_floor_columns and store._min_writers["engine"] == 0 and store._min_readers["engine"] == 0
    finally:
        store.close()
    reader = Store.reader(path)
    try:
        assert reader._versions["engine"] == len(ENGINE_SCHEMA) and reader._has_floor_columns
        assert reader._min_writers["engine"] == 0 and reader._min_readers["engine"] == 0
    finally:
        reader.close()


def test_a_reader_on_a_pre_step_9_backup_hydrates_with_empty_floors(tmp_path):
    path = tmp_path / "engine.sqlite3"
    _old_schema(path, version=5)
    reader = Store.reader(path)
    try:
        assert reader._versions == {"engine": 5}
        assert reader._min_writers == {} and reader._min_readers == {} and reader._has_floor_columns is False
    finally:
        reader.close()


def test_a_pre_step_9_resident_reader_notices_a_later_breaking_epoch(tmp_path):
    path = tmp_path / "engine.sqlite3"
    _old_schema(path)
    reader = Store.reader(path)
    try:
        with Store.open(path) as writer:
            writer.schema("engine", tuple(ENGINE_SCHEMA) + NOOP,
                          min_reader_version=len(ENGINE_SCHEMA) + 1)
        with pytest.raises(StaleBuildError):
            reader.check_reader_floors()
    finally:
        reader.close()


def test_room_answers_stale_build_coverage_and_cli_exit_75_without_querying_incompatible_rows(tmp_path):
    from engine.room import Room
    from oc_room import exit_code
    path = tmp_path / "engine.sqlite3"
    with Store.open(path) as writer:
        writer.schema("engine", tuple(ENGINE_SCHEMA) + NOOP,
                      min_reader_version=len(ENGINE_SCHEMA) + 1)
    opened = Room.open(path)
    try:
        answer = opened.sessions()
        assert answer["coverage"]["store"] == "stale_build"
        assert answer["error"]["code"] == "unknown_coverage"
        assert answer["data"] == {"state": "unknown"}
        assert exit_code(answer) == 75
        with pytest.raises(StaleBuildError):
            opened.sessions_by_id(["ses_example"])
    finally:
        opened.store.close()


W5B6_UNCHECKED_READERS = (
    ("allocator", (None,)), ("allocator_queue", ()), ("allocator_holds", ()),
    ("allocator_spikes", ()), ("allocator_ladders", ()), ("allocator_directives", ()),
    ("allocator_actuations", ()), ("allocator_loop_state", ()), ("allocator_price_runs", ()),
    ("allocator_artifacts", ()), ("allocator_notices", ()), ("allocator_report", ()),
    ("boom_answer", ("[ap:ROOMB6]", "standing")), ("leg", ("[ap:ROOMB6]",)),
    ("program_sensitivity", ("[ap:ROOMB6]",)),
)


@pytest.fixture(params=[False, True], ids=["fresh_reader", "resident_reader"])
def stale_room(tmp_path, request):
    """A real read-only Room, fenced either before it opens or after its resident reader was admitted."""
    from engine.alloc import Allocator
    from engine.meta import index
    from engine.prog import Boom, ProgRecords
    from engine.room import Room
    from engine.seats import Seats

    path = tmp_path / "reader.sqlite3"
    with Store.open(path) as writer:
        Seats(writer)
        index.ensure(writer)
        Allocator(writer)
        ProgRecords.ensure(writer)
        Boom.ensure(writer)
        opened = Room.open(path) if request.param else None

        def open_room():
            nonlocal opened
            if opened is None:
                opened = Room.open(path)
            return opened

        try:
            yield writer, open_room
        finally:
            if opened is not None:
                opened.store.close()


@pytest.mark.parametrize("floor_scope", ["all", "alloc"])
@pytest.mark.parametrize("method,args", W5B6_UNCHECKED_READERS, ids=[row[0] for row in W5B6_UNCHECKED_READERS])
def test_every_previously_unchecked_room_reader_fences_before_domain_sql(stale_room, floor_scope, method, args):
    """WO-2: all 15 readers notice any breaking floor before even one incompatible domain-table read."""
    from oc_room import exit_code

    writer, open_room = stale_room
    with writer.write("engine") as tx:
        tx.execute("UPDATE engine_schema SET min_reader_version=999" +
                   (" WHERE name='alloc'" if floor_scope == "alloc" else ""))
    opened = open_room()
    domain_reads, statements = [], []

    def authorize(action, table, column, database, source):
        if action == sqlite3.SQLITE_READ and table not in ("engine_schema", "sqlite_master"):
            domain_reads.append((table, column))
            return sqlite3.SQLITE_DENY
        return sqlite3.SQLITE_OK

    opened.store.db.set_authorizer(authorize)
    opened.store.db.set_trace_callback(statements.append)
    try:
        answer = getattr(opened, method)(*args)
        assert answer["coverage"]["store"] == "stale_build", answer
        assert answer["error"]["code"] == "unknown_coverage", answer
        assert answer["data"] == {"state": "unknown"}, answer
        assert exit_code(answer) == 75
        assert domain_reads == []
        assert any("min_reader_version" in sql and "engine_schema" in sql for sql in statements)
    finally:
        opened.store.db.set_authorizer(None)
        opened.store.db.set_trace_callback(None)


def test_reader_floor_checks_preserve_non_stale_error_contracts(tmp_path):
    """The new checks do not turn existing exceptions or Boom migration codes into different envelopes."""
    from engine.alloc import CoverageError
    from engine.room import Room

    path = tmp_path / "healthy.sqlite3"
    with Store.open(path):
        pass
    opened = Room.open(path)
    try:
        with pytest.raises(ValueError, match="socket handle"):
            opened.leg("not a socket")
        with pytest.raises(CoverageError, match="extended tables"):
            opened.allocator_queue()
        assert opened.boom_answer("[ap:ROOMB6]", "standing")["error"]["code"] == "boom_not_migrated"
        assert opened.program_sensitivity()["data"]["company_facing"] is False
    finally:
        opened.store.close()


def test_boom_bridge_maps_a_real_room_stale_answer_to_http_503(tmp_path):
    """The existing hub seam maps Room.boom_answer's returned stale envelope, not only raised Store errors."""
    from engine.room import Room
    sys.path.insert(0, str(PANE))
    import boom_bridge

    path = tmp_path / "boom.sqlite3"
    with Store.open(path) as writer:
        with writer.write("engine") as tx:
            tx.execute("UPDATE engine_schema SET min_reader_version=999")
    opened = Room.open(path)
    try:
        bridge = boom_bridge.BoomBridge(hub=SimpleNamespace(boom_answer_meta=opened.boom_answer))
        with pytest.raises(boom_bridge.BoomError) as refused:
            bridge._hub_call("boom_answer_meta", "[ap:ROOMB6]", "standing")
        assert refused.value.code == 503 and refused.value.detail_code == "store_unavailable"
    finally:
        opened.store.close()


def test_an_additive_release_never_raises_for_an_older_writer_or_reader(tmp_path):
    from engine.meta.index import SCHEMA as META_INDEX

    path = tmp_path / "engine.sqlite3"
    store = Store.open(path)
    try:
        assert store.schema("meta.index", META_INDEX) == len(META_INDEX)
        # An old build carrying one step fewer: a newer, additive store is left as it is, and the lazy no-op must not
        # widen the open "msg" transaction it is asked from (W2-A WO-2).
        with store.write("msg") as tx:
            assert store.schema("meta.index", META_INDEX[:-1]) == len(META_INDEX)
            tx.execute("SELECT 1")
    finally:
        store.close()
    reader = Store.reader(path)
    try:
        assert reader.schema("meta.index", META_INDEX[:-1]) == len(META_INDEX)
    finally:
        reader.close()


def test_a_breaking_writer_floor_fences_a_fresh_old_build(tmp_path):
    path = tmp_path / "engine.sqlite3"
    store = Store.open(path)
    steps, floors = _breaking_engine(min_writer_version=len(ENGINE_SCHEMA) + 1)
    assert store.schema("engine", steps, **floors) == len(ENGINE_SCHEMA) + 1
    store.close()

    with pytest.raises(StaleBuildError) as refused:
        Store.open(path)
    assert (refused.value.schema_name, refused.value.disk_floor, refused.value.code_version) == STALE
    assert "restart this process on published origin/main" in str(refused.value)
    db = sqlite3.connect(path)
    try:
        assert db.execute("SELECT version, min_writer_version FROM engine_schema WHERE name='engine'").fetchone() == (
            len(ENGINE_SCHEMA) + 1, len(ENGINE_SCHEMA) + 1)   # the refused open wrote nothing
    finally:
        db.close()


def test_a_breaking_writer_floor_fences_a_resident_writer_and_an_unknown_new_schema(tmp_path):
    path = tmp_path / "engine.sqlite3"
    resident, newer = Store.open(path), Store.open(path)
    steps, floors = _breaking_engine(min_writer_version=len(ENGINE_SCHEMA) + 1)
    newer.schema("engine", steps, **floors)
    with pytest.raises(StaleBuildError) as refused:
        with resident.write("engine") as tx:
            tx.execute("INSERT INTO engine_heartbeat(id, pass, started_at) VALUES (1, 1, 1.0)")
    assert (refused.value.disk_floor, refused.value.code_version) == (len(ENGINE_SCHEMA) + 1, len(ENGINE_SCHEMA))
    assert resident.read("SELECT COUNT(*) FROM engine_heartbeat")[0][0] == 0   # rolled back, not a byte written
    # A brand-new breaking sub-schema this build does not know: code version 0, so 0 < 1 fences the write. (Its own
    # file: the engine floor above would fence the fresh open before this check.)
    second = tmp_path / "second.sqlite3"
    migrator = Store.open(second)
    migrator.schema("meta.experimental", (("CREATE TABLE meta_experimental(x INTEGER)",),), min_writer_version=1)
    stranger = Store.open(second)
    with pytest.raises(StaleBuildError) as unknown:
        with stranger.write("meta") as tx:
            tx.execute("INSERT INTO meta_experimental VALUES (1)")
    assert unknown.value.schema_name == "meta.experimental" and unknown.value.code_version == 0
    assert stranger.read("SELECT COUNT(*) FROM meta_experimental")[0][0] == 0
    for store in (resident, newer, migrator, stranger):
        store.close()


def test_a_current_build_outbox_pair_never_self_fences(tmp_path):
    from engine.desk.schema import DESK_SCHEMA
    from engine.prog.schema import PROG_SCHEMA

    assert ("prog", "desk") in OUTBOX_WRITES   # W5-B.6's one added pair (ProgRecords.seal's Desk convergence)
    memory = Store.memory()
    memory.schema("prog.records", PROG_SCHEMA, min_writer_version=len(PROG_SCHEMA))
    memory.schema("desk", DESK_SCHEMA, min_writer_version=len(DESK_SCHEMA))
    with memory.write(("prog", "desk")) as tx:
        tx.execute("SELECT 1")

    # A fresh process that applied only "desk" resolves "prog.records" from CODE_SCHEMA_MODULES, never fencing itself.
    path = tmp_path / "engine.sqlite3"
    writer = Store.open(path)
    writer.schema("prog.records", PROG_SCHEMA, min_writer_version=len(PROG_SCHEMA))
    writer.close()
    other = Store.open(path)
    try:
        other.schema("desk", DESK_SCHEMA, min_writer_version=len(DESK_SCHEMA))
        assert "prog.records" not in other._code_versions
        with other.write(("prog", "desk")) as tx:
            tx.execute("SELECT 1")
        assert _code_version_for("prog.records", {}) == len(PROG_SCHEMA)
    finally:
        other.close()


def test_schema_records_the_code_version_before_the_fast_path_and_never_widens(tmp_path):
    from engine.meta.index import SCHEMA as META_INDEX

    path = tmp_path / "engine.sqlite3"
    store = Store.open(path)
    try:
        store.schema("meta.index", META_INDEX)
        with store.write("msg") as tx:   # a fast path that entered a write would be refused as a widening
            assert store.schema("meta.index", META_INDEX) == len(META_INDEX)
            tx.execute("SELECT 1")
        assert store._code_versions["meta.index"] == len(META_INDEX)
    finally:
        store.close()

    newer = Store.open(path)
    try:
        newer.schema("meta.index", META_INDEX + NOOP)   # a newer additive release migrated one step further
        assert newer._versions["meta.index"] == len(META_INDEX) + 1
    finally:
        newer.close()
    older = Store.open(path)
    try:
        assert older.schema("meta.index", META_INDEX) == len(META_INDEX) + 1
        # The disk version is newer, but the code version recorded first is THIS build's: 12, not 13.
        assert older._code_versions["meta.index"] == len(META_INDEX)
    finally:
        older.close()


def test_act_intend_is_fenced_while_done_and_release_are_not(tmp_path):
    path = tmp_path / "engine.sqlite3"
    old, newer = Store.open(path), Store.open(path)
    with old.once("k-done") as act:
        act.intend({"n": 1}, owner_module="msg", intent_kind="send", target_key="k-done")
    with old.once("k-release") as act:
        act.intend({"n": 2}, owner_module="msg", intent_kind="send", target_key="k-release")
    steps, floors = _breaking_engine(min_writer_version=len(ENGINE_SCHEMA) + 1)
    newer.schema("engine", steps, **floors)
    with pytest.raises(StaleBuildError):
        with old.once("k-new") as act:
            act.intend({"n": 3}, owner_module="msg", intent_kind="send", target_key="k-new")
    assert old._once_row("k-new") is None
    with old.once("k-done") as act:   # C12: an external effect already executed always records its receipt
        assert act.done("delivered", {"ok": True}) == "delivered"
    with old.once("k-release") as act:
        act.release()
    assert old._once_row("k-release") is None
    for store in (old, newer):
        store.close()


def test_act_receipts_restore_and_retirement_stay_exempt_with_the_engine_floor_raised(tmp_path):
    path = tmp_path / "engine.sqlite3"
    resident, newer = Store.open(path), Store.open(path)
    with resident.once("k-done") as act:
        act.intend({"n": 1}, owner_module="msg", intent_kind="send", target_key="k-done")
    steps, floors = _breaking_engine(min_writer_version=len(ENGINE_SCHEMA) + 1)
    newer.schema("engine", steps, **floors)
    with resident.once("k-done") as act:   # an executed effect always records its receipt (C1/C12)
        assert act.done("delivered", {"ok": True}) == "delivered"
    # Retirement runs on the store's own short transaction, never through the writer floor.
    marker = path.parent / "restore-marker.json"
    marker.write_text(json.dumps({"schema_version": 1, "group": "fixture", "snapshot": "snap",
                                  "restored_at": "2026-12-12T00:00:00Z", "engine_db": str(path)}), encoding="utf-8")
    assert resident.commit_retired_drop(["desk_deliveries"]) == []   # absent table: the exemption, zero writes
    resident._consume_restore_marker()   # the restore marker is consumed, never fenced by the engine floor
    assert json.loads(marker.read_text(encoding="utf-8"))["consumed_at"]
    for store in (resident, newer):
        store.close()


def test_a_breaking_reader_floor_surfaces_on_the_reader_only(tmp_path):
    path = tmp_path / "engine.sqlite3"
    writer = Store.open(path)
    steps, floors = _breaking_engine(min_reader_version=len(ENGINE_SCHEMA) + 1)
    writer.schema("engine", steps, **floors)
    writer.close()
    # The non-strict reader survives the skew: the error is recorded and the store stays open for a typed answer.
    reader = Store.reader(path)
    try:
        assert isinstance(reader.reader_stale_error, StaleBuildError)
        with pytest.raises(StaleBuildError) as refused:
            reader.check_reader_floors()
        assert refused.value.floor_kind == "reader"
        assert reader.reader_stale_error is refused.value
        with pytest.raises(StaleBuildError):   # a module's own ensure() on a reader still fails closed too
            reader.schema("engine", tuple(ENGINE_SCHEMA))
        assert reader.schema("engine", steps) == len(ENGINE_SCHEMA) + 1   # this build carries the floor's version
    finally:
        reader.close()
    with pytest.raises(StaleBuildError):   # the strict boundary refuses up front and closes the connection
        Store.reader(path, raise_on_stale=True)


def test_a_resident_reader_notices_a_floor_another_writer_raised(tmp_path):
    from engine.meta.index import SCHEMA as META_INDEX

    path = tmp_path / "engine.sqlite3"
    writer = Store.open(path)
    writer.schema("meta.index", META_INDEX)
    writer.close()
    reader = Store.reader(path)
    try:
        reader.check_reader_floors()   # a clean check passes and clears the attribute
        assert reader.reader_stale_error is None
        later = Store.open(path)
        later.schema("meta.index", META_INDEX, min_reader_version=len(META_INDEX) + 1)
        later.close()
        with pytest.raises(StaleBuildError) as refused:
            reader.check_reader_floors()   # the live read sees the floor the reader opened before
        assert (refused.value.schema_name, refused.value.disk_floor, refused.value.code_version) == (
            "meta.index", len(META_INDEX) + 1, len(META_INDEX))
        assert reader.reader_stale_error is refused.value
    finally:
        reader.close()


def _run_launcher(script: Path, *args: str) -> subprocess.CompletedProcess:
    env = {"PYTHONPATH": str(SCRIPTS), "PYTHONDONTWRITEBYTECODE": "1"}
    return subprocess.run([sys.executable, str(SCRIPTS / "_oc_cli_run.py"), str(script), *args],
                          capture_output=True, text=True, timeout=60, env={**env})


def test_the_cli_seam_turns_only_a_stale_build_into_exit_75(tmp_path):
    stale = tmp_path / "stale.py"
    stale.write_text("import sys\nfrom engine.store import StaleBuildError\n"
                     "print('ran as', __name__, sys.argv[1:])\n"
                     f"raise StaleBuildError({STALE[0]!r}, {STALE[1]}, {STALE[2]})\n", encoding="utf-8")
    done = _run_launcher(stale, "a", "b")
    assert done.returncode == 75, done.stderr
    lines = [line for line in done.stderr.splitlines() if line]
    assert len(lines) == 1 and "restart this process on published origin/main" in lines[0]
    assert "Traceback" not in done.stderr
    assert "ran as __main__ ['a', 'b']" in done.stdout   # runpy's __main__ and the script's own argv

    broken = tmp_path / "broken.py"
    broken.write_text("raise ValueError('boom')\n", encoding="utf-8")
    crashed = _run_launcher(broken)
    assert crashed.returncode == 1 and "Traceback" in crashed.stderr and "ValueError: boom" in crashed.stderr

    exited = tmp_path / "exited.py"
    exited.write_text("import sys\nsys.exit(3)\n", encoding="utf-8")
    assert _run_launcher(exited).returncode == 3


def test_the_cli_seam_installs_no_excepthook_and_oc_sh_routes_every_script_through_it():
    launcher = (SCRIPTS / "_oc_cli_run.py").read_text(encoding="utf-8")
    assert "excepthook =" not in launcher and "set_excepthook" not in launcher   # no library path changes
    before = sys.excepthook
    import engine.store  # noqa: F401 — pytest imports the same module directly; it must change no global hook
    assert sys.excepthook is before
    text = (SCRIPTS / "oc.sh").read_text(encoding="utf-8")
    assert re.search(r'exec "\$_OC_FAST_PY" -X utf8 "\$_OC_HERE/_oc_cli_run\.py" "\$_OC_SCRIPT" "\$@"', text)
    assert re.search(r'exec "\$PY" -X utf8 "\$_OC_HERE/_oc_cli_run\.py" "\$_OC_SCRIPT" "\$@"', text)
    assert text.count("_oc_cli_run.py") == 3   # the fast path, the venv-missing branch and the venv exec


def test_the_keeper_lets_a_stale_build_through_and_exits_75_with_the_store_closed(capsys):
    from engine.keeper import Keeper

    keeper = Keeper.__new__(Keeper)
    report = {"steps": {}, "errors": {}}
    with pytest.raises(StaleBuildError):
        keeper._step(report, "engine", lambda: (_ for _ in ()).throw(StaleBuildError(*STALE)))
    assert report == {"steps": {}, "errors": {}}   # never recorded as a step error to retry
    keeper._step(report, "engine", lambda: (_ for _ in ()).throw(ValueError("ordinary")))
    assert "ValueError: ordinary" in report["errors"]["engine"][0]

    closed = []
    fake = SimpleNamespace(run_pass=lambda: (_ for _ in ()).throw(StaleBuildError(*STALE)),
                           store=SimpleNamespace(close=lambda: closed.append(True)))
    with pytest.raises(SystemExit) as stopped:
        Keeper.run(fake, passes=1, sleep=lambda seconds: None)
    assert stopped.value.code == 75 and closed == [True]
    assert "keeper stops" in capsys.readouterr().err


def test_the_installed_unit_never_restarts_a_stale_keeper():
    unit = (SCRIPTS / "systemd" / "oc-engine.service").read_text(encoding="utf-8")
    assert "Restart=always" in unit and "RestartPreventExitStatus=75" in unit
    assert unit.index("Restart=always") < unit.index("RestartPreventExitStatus=75")


def test_boom_bridge_skips_a_stale_touch_before_the_blanket_handler(caplog):
    sys.path.insert(0, str(PANE))
    import boom_bridge

    class Refused:
        @staticmethod
        def open(db_path):
            raise StaleBuildError(*STALE)

    original = boom_bridge.Store
    boom_bridge.Store = Refused
    try:
        with caplog.at_level("WARNING", logger="boom_bridge"):
            assert boom_bridge._touch_bg("db", "program", "account", 1.0, lambda: 2.0) is None
    finally:
        boom_bridge.Store = original
    assert any("stale build" in record.message for record in caplog.records)


def test_seal_queue_pauses_its_drain_but_keeps_entries_durable(caplog):
    sys.path.insert(0, str(PANE))
    import seal_queue

    queue = seal_queue.SealQueue()
    queue.run_one = lambda: (_ for _ in ()).throw(StaleBuildError(*STALE))
    with caplog.at_level("WARNING", logger="seal_queue"):
        queue._loop()   # returns instead of spinning: the drain is paused, entries stay in prog_records
    assert queue._stop.is_set() and queue._thread is None
    assert any("seal queue paused" in record.message for record in caplog.records)


@pytest.mark.parametrize("reply,stderr", [
    ('{"ok": false, "error": {"code": "stale_build"}}', ""),
    ("", "oc.sh: stale build: engine needs a newer writer")])
def test_seal_queue_keeps_the_running_request_when_its_cli_child_is_stale(reply, stderr):
    sys.path.insert(0, str(PANE))
    import seal_queue
    queue = seal_queue.SealQueue(runner=lambda *args: (75, reply, stderr))
    queue._recovered = True
    queue._next = lambda: {"id": "kept", "action": "seal", "core": "ROOMB6", "via": "app:desktop"}
    queue._change = lambda *args: pytest.fail("a stale child must not finish or refuse the durable request")
    assert queue.run_one() is None and queue._stop.is_set()


def test_conductor_notices_log_once_and_skip_without_crashing_the_host(caplog):
    from claude_headless import conductor_notice

    notices = conductor_notice.ConductorNotices.__new__(conductor_notice.ConductorNotices)
    notices._stale_build, notices.clock, notices.tasks = False, lambda: 0.0, {}
    lookups, saves = [], []

    def entry(operation_id, program):
        lookups.append(operation_id)
        return {"operation_id": operation_id}, {"status": "sending", "staged_at": 0.0, "text": "hello",
                                                "message_id": None, "attempts": 0}

    async def prepare(record, program, item):
        return item

    notices.entry, notices.prepare = entry, prepare
    notices.save = lambda *args, **changes: saves.append((args, changes))
    notices._mail_send = lambda *args: (_ for _ in ()).throw(StaleBuildError(*STALE))
    with caplog.at_level("WARNING", logger="claude_headless.conductor_notice"):
        asyncio.run(notices.advance("operation", "program"))
        asyncio.run(notices.advance("operation", "program"))   # a skip: never a second attempt in this process
    assert notices._stale_build and saves == [] and lookups == ["operation"]
    assert sum("stale build" in record.message for record in caplog.records) == 1


def _load(path: Path, name: str):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


def test_the_manager_apps_answer_503_stale_build(tmp_path, monkeypatch):
    history = tmp_path / "history.json"
    history.write_text(json.dumps({
        "library_dir": str(tmp_path / "library"), "lock_dir": str(tmp_path / "locks"),
        "archive_path": str(tmp_path / "archive.sqlite3"), "export_dir": str(tmp_path / "exports"),
    }), encoding="utf-8")
    monkeypatch.setenv("OC_SESSION_HISTORY_CONFIG", str(history))

    v1 = _load(PANE / "server.py", "pane_server_w5b6_test")
    handler = v1.Handler.__new__(v1.Handler)
    handler._reply_status = handler._reply_bytes = handler._committed_event_id = None
    handler.command, handler.path, handler.headers, handler.server = "GET", "/api/x", {}, SimpleNamespace()
    handler._cloudflare_bound = lambda: False
    handler._dispatch = lambda: (_ for _ in ()).throw(StaleBuildError(*STALE))
    seen = {}
    handler._json = lambda status, payload, **kwargs: seen.update(status=status, payload=payload, **kwargs)
    v1.Handler._route(handler)
    assert seen["status"] == 503 and seen["payload"]["error"] == "stale_build"
    assert seen["payload"]["detail"].startswith("stale build: engine")

    v2 = _load(V2 / "server.py", "v2_server_w5b6_test")
    other = v2.V2Handler.__new__(v2.V2Handler)
    other._headers_sent = False
    other.command, other.path, other.server = "GET", "/api/v2/health", SimpleNamespace()
    other._dispatch_inner = lambda: (_ for _ in ()).throw(StaleBuildError(*STALE))
    answer = {}
    other._json = lambda status, payload, **kwargs: answer.update(status=status, payload=payload, **kwargs)
    v2.V2Handler._dispatch(other)
    assert answer["status"] == 503 and answer["payload"]["error"] == "stale_build"


def test_every_production_schema_name_is_in_the_code_manifest():
    found = set()
    for path in (SCRIPTS / "engine").rglob("*.py"):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        relative = path.relative_to(SCRIPTS).with_suffix("")
        parts = list(relative.parts)
        if parts[-1] == "__init__":
            parts = parts[:-1]
        module_name = ".".join(parts)
        for node in ast.walk(tree):
            if not (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
                    and node.func.attr == "schema" and node.args):
                continue
            argument = node.args[0]
            value = None
            if isinstance(argument, ast.Constant) and isinstance(argument.value, str):
                value = argument.value
            elif isinstance(argument, ast.Name):
                value = getattr(importlib.import_module(module_name), argument.id, None)
            elif isinstance(argument, ast.Starred):
                continue   # `store.schema(*CURSOR_SCHEMA)`: both names are asserted against the manifest below
            assert isinstance(value, str), f"unresolved schema name in {path}"
            found.add(value)
    assert found <= set(CODE_SCHEMA_MODULES)
    assert {"sb.cursor", "sb.switch"} <= set(CODE_SCHEMA_MODULES)   # the two `schema(*NAME)` calls this scan skips
    for name, (module_path, attribute) in CODE_SCHEMA_MODULES.items():
        assert len(getattr(importlib.import_module(module_path), attribute)) > 0, name
