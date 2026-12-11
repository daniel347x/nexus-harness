"""Immutable W4-D acceptance tests: [ap:LLW6KF] rev 2, section 9.1.

Only external Workflowy and native execution boundaries are simulated. Storage,
transactions, constraints, file locks, journal files, deletion, scope derivation,
freeze gates, and archive ripeness use their real owners. New production imports
are deliberately lazy: the pre-build baseline must collect, then fail normally
for a named missing interface, rather than fail during collection or skip.

The public surfaces below are the locked W4-D, W4-A, and W4-B surfaces. Helpers
prefixed with an underscore and CountingWorkflowy are test fixtures, not proposed
production APIs. In particular, fixture SQL is not a second operational writer.
"""
from __future__ import annotations

import ast
import asyncio
from collections import Counter
from contextlib import contextmanager, nullcontext
import copy
from datetime import datetime, timezone
import fcntl
import hashlib
import importlib
import inspect
import json
import os
from pathlib import Path
import re
import shutil
import sqlite3
import subprocess
import sys
import time
from types import SimpleNamespace

import pytest
import yaml

from engine.store import Store


SCRIPTS = Path(__file__).resolve().parent
P, STATE, HISTORY = "[ap:PROG]", "[ap:STATE]", "[ap:HISTORY]"
PAGE, OLD, UNIT, SPEC = "[ap:PAGE]", "[ap:OLD]", "[ap:UNIT]", "[ap:SPEC]"
ARCHIVE, FROZEN_SCOPE = "[ap:SESSIONS]", "[ap:FROZENSCOPE]"
NOW = 1_800_000_000.0
DAY = 86400
TABLES = (
    "prog_bookkeeping_meta", "prog_conductor_state", "prog_conductor_items",
    "prog_operation_journals", "prog_bookkeeping_reclaim",
)
FORBIDDEN_COLUMNS = {
    "active_scopes_json", "handoff_unhandled_returns_json", "last_operation_key",
}
HISTORY_REASON = (
    "bounded Conductor history Dock: always writable; frozen children archive individually"
)


def _module(name):
    path = SCRIPTS.joinpath(*name.split(".")).with_suffix(".py")
    package = SCRIPTS.joinpath(*name.split("."), "__init__.py")
    assert path.is_file() or package.is_file(), f"W4-D interface is not built: {name}"
    return importlib.import_module(name)


def _required(owner, name):
    assert hasattr(owner, name), f"W4-D interface is not built: {owner.__name__}.{name}"
    return getattr(owner, name)


def _b():
    return _module("engine.prog.bookkeeping")


def _cb():
    return importlib.import_module("conductor_bookkeeping")


def _fenced(value):
    return "```yaml\n" + yaml.safe_dump(value, sort_keys=False, allow_unicode=True) + "```\n"


def _decode(note, key="conductor_state"):
    documents = re.findall(r"```(?:yaml|yml)\s*\n(.*?)```", note, re.S)
    if not documents:
        documents = [note]
    for document in documents:
        value = yaml.safe_load(document)
        if isinstance(value, dict) and key in value:
            assert isinstance(value[key], dict), note
            return value[key]
    raise AssertionError(f"The rendered note has no {key} mapping.")


def _sha(value):
    return hashlib.sha256(value.encode("utf-8") if isinstance(value, str) else value).hexdigest()


def _iso(value=NOW):
    return datetime.fromtimestamp(value, timezone.utc).isoformat().replace("+00:00", "Z")


def _insert(tx, table, **values):
    columns = tuple(values)
    tx.execute(
        f"INSERT INTO {table}({','.join(columns)}) VALUES ({','.join('?' for _ in columns)})",
        tuple(values.values()),
    )


def _one(store, table, where="", args=()):
    rows = store.read(f"SELECT * FROM {table}" + (f" WHERE {where}" if where else ""), args)
    assert len(rows) == 1, (table, [dict(r) for r in rows])
    return dict(rows[0])


def _snapshot(store, *, all_tables=False):
    tables = [r["name"] for r in store.read(
        "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' ORDER BY name"
    )]
    return {
        table: sorted((tuple(row) for row in store.read(f"SELECT * FROM {table}")), key=repr)
        for table in tables if all_tables or table in TABLES
    }


def _mark(store):
    with store.write("prog") as tx:
        tx.execute(
            "INSERT OR REPLACE INTO prog_bookkeeping_meta(key,value) VALUES ('migrated_at',?)",
            (str(NOW),),
        )


def _seed_state(store, *, program=P, version=1, history=HISTORY, next_step="Collect the worker.",
                handoff=False, **changes):
    values = dict(
        program=program, state_handle=STATE, history_dock_ap=history, next_step=next_step,
        version=version, updated_at=NOW, handoff_active=int(handoff),
    )
    values.update(changes)
    with store.write("prog") as tx:
        _insert(tx, "prog_conductor_state", **values)


def _core_store(*, migrated=True, state=True, history=HISTORY):
    b = _b()
    store = Store.memory()
    b.Bookkeeping.ensure(store)
    if migrated:
        _mark(store)
    if state:
        _seed_state(store, history=history)
    return store, b.Bookkeeping(store, clock=lambda: NOW)


def _item(store, key, *, kind="in_flight", status="open", age=100, program=P, payload=None):
    with store.write("prog") as tx:
        _insert(
            tx, "prog_conductor_items", program=program, item_kind=kind, item_key=key,
            socket_ap=OLD if kind == "in_flight" else None, session_id="cc-worker",
            status=status, payload_json=json.dumps(payload or {}),
            opened_at=NOW - (age + 1) * DAY,
            settled_at=None if status == "open" else NOW - age * DAY,
        )


def _record(bookkeeping, key, *, kind="step", outcome="in_progress", age=0, directory=None,
            started=None, summary=None):
    digest = _sha(key)
    path = Path(directory) / "PROG" / digest if directory is not None else None
    if path is not None:
        path.mkdir(parents=True, exist_ok=True)
        (path / "execution.lock").touch()
        (path / "journal.json").write_text(json.dumps({"operation": key}), encoding="utf-8")
    journal_key = f"PROG:{digest}"
    bookkeeping.record_journal(
        journal_key=journal_key, program=P, operation_id=key, kind=kind,
        instruction_ref=PAGE, input_sha256=_sha("Submitted input for " + key), input_bytes=24,
        outcome=outcome, journal_dir=str(path) if path is not None else None,
        journal_path=str(path / "journal.json") if path else f"/fixture/{digest}/journal.json",
        summary=summary or {"outcome": outcome, "operation": key},
        started_at=NOW - (age + 1) * DAY if started is None else started,
        finished_at=NOW - age * DAY if outcome in ("completed", "failed", "abandoned") else None,
        now=NOW,
    )
    return journal_key


@contextmanager
def _held(path, mode=fcntl.LOCK_EX):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a+b") as stream:
        fcntl.flock(stream.fileno(), mode | fcntl.LOCK_NB)
        try:
            yield stream
        finally:
            fcntl.flock(stream.fileno(), fcntl.LOCK_UN)


def _is_exclusively_locked(path):
    with Path(path).open("a+b") as stream:
        try:
            fcntl.flock(stream.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return True
        fcntl.flock(stream.fileno(), fcntl.LOCK_UN)
        return False


def _assert_code(error, code):
    assert getattr(error.value, "code", None) == code, str(error.value)


def _drain(step):
    cursor = None
    for _ in range(20):
        result = step(cursor)
        if result.exhausted:
            return
        assert result.cursor != cursor, "A non-exhausted retention step must advance its cursor."
        cursor = result.cursor
    raise AssertionError("The finite fixture did not exhaust its retention scan.")


@pytest.fixture(autouse=True)
def _private_paths(tmp_path, monkeypatch):
    """Never let a CLI, Room constructor, or journal reach a resident store."""
    monkeypatch.setenv("OC_ENGINE_DIR", str(tmp_path / "engine"))
    monkeypatch.setenv("OC_BOOKKEEPING_DIR", str(tmp_path / "bookkeeping"))
    for key in (
        "OPENCODE_SESSION_ID", "CLAUDE_CODE_SESSION_ID", "CLAUDE_SESSION_ID",
        "OC_CLAUDE_EXECUTION_ID", "CC_CONTEXT_EXECUTION_ID", "AGY_CONTEXT_EXECUTION_ID", "OC_SESSION_ID",
    ):
        monkeypatch.delenv(key, raising=False)


class TestP1SchemaAndAPI:
    def test_five_tables_and_zero_duplicate_columns(self):
        b = _b()
        with Store.memory() as store:
            b.Bookkeeping.ensure(store)
            tables = {r["name"] for r in store.read("SELECT name FROM sqlite_master WHERE type='table'")}
            assert set(TABLES) <= tables
            columns = {r["name"] for r in store.read("PRAGMA table_info(prog_conductor_state)")}
            assert not columns & FORBIDDEN_COLUMNS
            journal_columns = {r["name"] for r in store.read("PRAGMA table_info(prog_operation_journals)")}
            assert {"phase2_committed_at", "phase2_state_version"} <= journal_columns
            indexes = {r["name"] for r in store.read("SELECT name FROM sqlite_master WHERE type='index'")}
            assert {
                "prog_conductor_items_open", "prog_conductor_items_settled_age",
                "prog_operation_journals_program", "prog_operation_journals_outcome_age",
            } <= indexes
            foreign_keys = [dict(r) for r in store.read("PRAGMA foreign_key_list(prog_conductor_items)")]
            assert any(r["table"] == "prog_conductor_state" and r["from"] == "program" and
                       r["on_delete"] == "CASCADE" for r in foreign_keys)
            assert store.read("PRAGMA foreign_key_list(prog_bookkeeping_reclaim)") == []
            _seed_state(store)
            for bad in ("", "PROG", "[ap:]", "[ap:BAD ID]", "[ap:BAD!]", "[ap:PROG]tail"):
                with pytest.raises(sqlite3.IntegrityError), store.write("prog") as tx:
                    _insert(tx, "prog_conductor_state", program=bad, updated_at=NOW)
                with pytest.raises(sqlite3.IntegrityError), store.write("prog") as tx:
                    tx.execute("UPDATE prog_conductor_state SET history_dock_ap=?", (bad,))
            for column, bad in (
                ("handoff_active", 2), ("version", 0), ("next_reads_json", "{}"),
                ("state_extra_json", "[]"), ("handoff_chat_notes_json", "{}"),
                ("pending_halt_json", "{"),
            ):
                with pytest.raises(sqlite3.IntegrityError), store.write("prog") as tx:
                    tx.execute(f"UPDATE prog_conductor_state SET {column}=? WHERE program=?", (bad, P))
            for kind in b.ITEM_KINDS:
                _item(store, kind, kind=kind)
            for column, bad in (("item_kind", "other"), ("status", "active"), ("payload_json", "[]")):
                with pytest.raises(sqlite3.IntegrityError), store.write("prog") as tx:
                    tx.execute(f"UPDATE prog_conductor_items SET {column}=? WHERE item_key=?", (bad, "wait"))
            _mark(store)
            bk = b.Bookkeeping(store)
            key = _record(bk, "Schema fixture")
            for column, bad in (("kind", "other"), ("outcome", "done"), ("input_bytes", -1),
                                ("summary_json", "{"), ("program", "[ap:BAD ID]")):
                with pytest.raises(sqlite3.IntegrityError), store.write("prog") as tx:
                    tx.execute(f"UPDATE prog_operation_journals SET {column}=? WHERE journal_key=?", (bad, key))
            with pytest.raises(sqlite3.IntegrityError), store.write("prog") as tx:
                _insert(tx, "prog_bookkeeping_reclaim", path="/fixture/x", journal_key="x",
                        kind="other", queued_at=NOW)
            assert b.SCHEMA_NAME == "prog.bookkeeping"
            assert b.ITEM_KINDS == ("in_flight", "wait", "scope_entry", "unreviewed_arrival")
            assert b.ITEM_STATUSES == ("open", "settled", "retired")
            assert b.JOURNAL_KINDS == ("step", "handoff")
            assert b.JOURNAL_OUTCOMES == ("in_progress", "completed", "failed", "unknown", "abandoned")
            assert b.HISTORY_DOCK_PIN_REASON == HISTORY_REASON
            assert (b.ITEMS_RETENTION_DAYS, b.JOURNAL_DIR_RETENTION_DAYS,
                    b.JOURNAL_ROW_RETENTION_DAYS, b.RETENTION_BATCH_LIMIT) == (90, 30, 90, 50)
            import engine.store as store_module
            assert issubclass(b.BookkeepingError, store_module.ProgError)
            assert issubclass(b.BookkeepingConflict, store_module.ProgConflict)
            assert issubclass(b.BookkeepingNotFound, store_module.ProgNotFound)
            assert issubclass(b.BookkeepingInvalid, store_module.ProgInvalidRecord)
            assert b.ProgNotMigrated is store_module.ProgNotMigrated
            assert b.normalize_program("[ap:prog]") == P
            assert b.normalize_outcome("in progress") == b.normalize_outcome("still running") == "in_progress"
            for path in (SCRIPTS / "engine" / "prog").glob("bookkeeping*.py"):
                assert "json_extract" not in path.read_text(encoding="utf-8").lower(), path

    def test_pre_migration_fail_closed_exit_75(self, tmp_path):
        b = _b()
        store, bk = _core_store(migrated=False)
        before, changes = _snapshot(store), store.db.total_changes
        assert not b.Bookkeeping.is_migrated(store)
        calls = (
            lambda: b.Bookkeeping.require_migrated(store),
            lambda: b.Bookkeeping.get_state(store, P),
            lambda: b.Bookkeeping.get_baton(store, P),
            lambda: b.Bookkeeping.get_journal(store, "PROG:missing"),
            lambda: b.Bookkeeping.list_journals(store, P),
            lambda: bk.step(P, journal_key="PROG:missing", expected_version=1),
            lambda: bk.handoff(P, journal_key="PROG:missing", expected_version=1,
                               reason="Hand over.", predecessor_n=3),
            lambda: bk.ack_handoff(P, reason="Acknowledge.", actor="dan"),
            lambda: bk.settle_item(P, "wait", "one"),
            lambda: bk.abandon_journal("PROG:missing", reason="Abandon.", actor="dan", base_dir=tmp_path),
            lambda: bk.set_history_dock(P, HISTORY),
            lambda: bk.set_rendered_sha256(P, "a" * 64),
            lambda: _record(bk, "Before migration"),
        )
        for call in calls:
            with pytest.raises(b.ProgNotMigrated, match="bookkeeping_migration_pending"):
                call()
        assert b.Bookkeeping.history_dock(store, P) is None
        bk.retarget_handoff(P, successor_n=5)
        assert _snapshot(store) == before and store.db.total_changes == changes

    def test_phase2_per_op_ledger_ab_interleave_and_cas(self, monkeypatch):
        b = _b()
        store, bk = _core_store()
        a, bb, c = (_record(bk, label) for label in ("A", "B", "C"))
        trace = []
        store.db.set_trace_callback(trace.append)
        bk.step(P, journal_key=a, expected_version=1, next_step="A state.",
                upsert_items=[{"item_kind": "wait", "item_key": "A wait",
                               "payload_json": json.dumps({"target": "cc-a"})}])
        assert _one(store, "prog_conductor_state")["version"] == 2
        assert _one(store, "prog_operation_journals", "journal_key=?", (a,))["phase2_state_version"] == 2
        assert _one(store, "prog_operation_journals", "journal_key=?", (a,))["phase2_committed_at"] is not None
        assert sum(s == "BEGIN IMMEDIATE" for s in trace) == sum(s == "COMMIT" for s in trace) == 1
        bk.step(P, journal_key=bb, expected_version=2, next_step="B state.")
        before = _snapshot(store)
        retry = bk.step(P, journal_key=a, expected_version=1, next_step="Never restore A.")
        assert retry["already_committed"] is True
        assert (retry["state_version"], retry["current_state_version"]) == (2, 3)
        assert _snapshot(store) == before
        with pytest.raises(b.BookkeepingConflict):
            bk.step(P, journal_key=c, expected_version=2, next_step="Never commit C.")
        assert _snapshot(store) == before
        assert _one(store, "prog_operation_journals", "journal_key=?", (c,))["phase2_committed_at"] is None

        # Fail after the real transaction body, before COMMIT: state, items, and the
        # per-operation stamp must roll back together, not in three transactions.
        original = store.write

        @contextmanager
        def fail_commit(module):
            with original(module) as tx:
                yield tx
                raise RuntimeError("Injected failure before the real commit.")

        with monkeypatch.context() as patch:
            patch.setattr(store, "write", fail_commit)
            with pytest.raises(RuntimeError, match="Injected failure"):
                bk.step(P, journal_key=c, expected_version=3, next_step="Uncommitted state.",
                        upsert_items=[{"item_kind": "wait", "item_key": "Rolled back", "payload_json": "{}"}])
        assert _snapshot(store) == before

    def test_all_four_handoff_active_exits_and_lock_checked_abandon(self, tmp_path):
        b = _b()
        store, bk = _core_store()
        _item(store, "An open assignment")

        def handoff(label):
            key = _record(bk, label, kind="handoff")
            version = _one(store, "prog_conductor_state")["version"]
            bk.handoff(P, journal_key=key, expected_version=version, reason="Keep the undelivered baton.",
                       predecessor_n=3, successor_n=4, next_step="The durable next step.",
                       chat_notes=[{"text": "Preserve the human's words."}])

        handoff("First handoff")
        key = _record(bk, "Successor step")
        bk.step(P, journal_key=key, expected_version=_one(store, "prog_conductor_state")["version"])
        assert _one(store, "prog_conductor_state")["handoff_active"] == 0
        handoff("Second handoff")
        before = _one(store, "prog_conductor_state")
        bk.retarget_handoff(P, successor_n=5)
        after = _one(store, "prog_conductor_state")
        assert after["handoff_active"] == 1 and after["handoff_successor_n"] == 5
        for field in ("handoff_reason", "handoff_chat_notes_json", "next_step", "handoff_predecessor_n"):
            assert after[field] == before[field]
        bk.ack_handoff(P, reason="The operator collected the baton.", actor="dan")
        assert _one(store, "prog_conductor_state")["handoff_active"] == 0
        before = _snapshot(store)
        bk.retarget_handoff(P, successor_n=6)
        assert _snapshot(store) == before
        handoff("Third handoff")
        with store.write("prog") as tx:
            b.Bookkeeping.on_program_seal(tx, P, NOW)
        assert _one(store, "prog_conductor_state")["handoff_active"] == 0
        assert _one(store, "prog_conductor_items")["status"] == "retired"

        key = _record(bk, "Abandon after executor stops", directory=tmp_path)
        directory = Path(_one(store, "prog_operation_journals", "journal_key=?", (key,))["journal_dir"])
        before = _snapshot(store)
        with _held(directory / "execution.lock"):
            with pytest.raises(b.BookkeepingConflict) as error:
                bk.abandon_journal(key, reason="Explicit operator disposition.", actor="dan", base_dir=tmp_path)
            assert "journal_lock_held" in str(error.value) or error.value.code == "journal_lock_held"
        assert _snapshot(store) == before
        bk.abandon_journal(key, reason="Explicit operator disposition.", actor="dan", base_dir=tmp_path)
        assert _one(store, "prog_operation_journals", "journal_key=?", (key,))["outcome"] == "abandoned"

    def test_render_conductor_state_bounded_valid_yaml(self):
        b = _b()
        store, _ = _core_store()
        state = _one(store, "prog_conductor_state")
        state.update(
            version=12, log_head_ap="[ap:LOG]", next_step="An unusually long next step. 漢字 " * 1200,
            next_reads_json=json.dumps([f"[ap:READ{i}]" for i in range(60)]),
            handoff_active=1, handoff_reason="Continue the existing work.",
            handoff_predecessor_n=3, handoff_successor_n=4,
            state_extra_json=json.dumps({
                "stage_configuration": "[ap:POLICY]", "keep_writable": [UNIT],
                "ledger": "[ap:LEDGER]", "profile": "minimal", "prose": "Large prose. " * 4000,
            }))
        items = [
            {"program": P, "item_kind": "in_flight", "item_key": str(i), "socket_ap": f"[ap:SOCKET{i}]",
             "session_id": f"cc-worker-{i}", "status": "open", "opened_at": NOW, "settled_at": None, "version": 1,
             "payload_json": json.dumps({"role": "IMPLEMENTER", "agent": "sol61-max",
                                         "status": "running", "since": _iso()})}
            for i in range(60)
        ] + [
            {"program": P, "item_kind": "scope_entry", "item_key": f"[ap:SCOPE{i}]", "status": "open",
             "socket_ap": None, "session_id": None, "opened_at": NOW, "settled_at": None, "version": 1,
             "payload_json": json.dumps({"handle": f"[ap:SCOPE{i}]"})}
            for i in range(50)
        ]
        note, digest = b.render_conductor_state(state, items, updated_iso=_iso())
        assert len(note.encode("utf-8")) <= 8192 and digest == _sha(note)
        value = _decode(note)
        assert value["version"] == 12 and value["history_dock"] == HISTORY
        assert value["stage_configuration"] == "[ap:POLICY]" and value["keep_writable"] == [UNIT]
        assert "handoff" not in value
        assert state["next_step"].startswith("An unusually long next step.")
        assert b.render_conductor_state(state, items, updated_iso=_iso()) == (note, digest)

    def test_on_program_seal_hook_and_retention_steps(self, tmp_path):
        b = _b()
        store, bk = _core_store()
        for status, age in (("open", 150), ("settled", 91), ("retired", 91), ("settled", 89), ("settled", 90)):
            _item(store, f"{status} at {age} days", status=status, age=age)
        with store.write("prog") as tx:
            tx.execute("UPDATE prog_conductor_items SET settled_at=? WHERE status='open'", (NOW - 150 * DAY,))
        _drain(lambda after: bk.prune_items_step(NOW, after=after, delete_limit=1, examine_limit=2))
        remaining = {r["item_key"] for r in store.read("SELECT * FROM prog_conductor_items")}
        assert remaining == {"open at 150 days", "settled at 89 days", "settled at 90 days"}
        keys = {}
        for outcome in ("completed", "failed", "abandoned", "in_progress", "unknown"):
            for age, directory in ((31, tmp_path), (91, None), (29, tmp_path), (30, tmp_path), (90, None)):
                label = f"{outcome} at {age} days"
                keys[label] = _record(bk, label, outcome=outcome, age=age, directory=directory)
                if outcome in ("in_progress", "unknown"):
                    with store.write("prog") as tx:
                        tx.execute("UPDATE prog_operation_journals SET finished_at=? WHERE journal_key=?",
                                   (NOW - age * DAY, keys[label]))
        _drain(lambda after: bk.prune_journals_step(NOW, after=after, limit=2))
        rows = {r["journal_key"]: dict(r) for r in store.read("SELECT * FROM prog_operation_journals")}
        queued = {r["journal_key"] for r in store.read("SELECT * FROM prog_bookkeeping_reclaim")}
        assert queued == {keys[f"{outcome} at 31 days"] for outcome in b.TERMINAL_OUTCOMES}
        for outcome in b.TERMINAL_OUTCOMES:
            assert keys[f"{outcome} at 91 days"] not in rows
            assert keys[f"{outcome} at 29 days"] in rows
            assert keys[f"{outcome} at 30 days"] in rows and keys[f"{outcome} at 90 days"] in rows
        for outcome in ("in_progress", "unknown"):
            assert all(keys[f"{outcome} at {age} days"] in rows for age in (29, 30, 31, 90, 91))
        _seed_state(store, program="[ap:OTHER]")
        _item(store, "Another program's assignment", program="[ap:OTHER]")
        with store.write("prog") as tx:
            tx.execute("UPDATE prog_conductor_state SET handoff_active=1 WHERE program=?", (P,))
            b.Bookkeeping.on_program_seal(tx, P, NOW)
        assert _one(store, "prog_conductor_state", "program=?", (P,))["handoff_active"] == 0
        assert not store.read("SELECT 1 FROM prog_conductor_items WHERE program=? AND status='open'", (P,))
        assert _one(store, "prog_conductor_items", "program=?", ("[ap:OTHER]",))["status"] == "open"

    def test_reclaim_disk_lock_and_path_confinement(self, tmp_path):
        b = _b()
        base, outside = tmp_path / "bookkeeping", tmp_path / "outside"
        outside.mkdir()
        (outside / "keep.txt").write_text("Do not delete this file.", encoding="utf-8")
        store, bk = _core_store()
        key = _record(bk, "Reclaim a terminal directory", outcome="completed", age=31, directory=base)
        row = _one(store, "prog_operation_journals")
        target = Path(row["journal_dir"])
        missing = base / "PROG" / ("9" * 64)
        orphan = base / "PROG" / ("8" * 64)
        orphan.mkdir(parents=True)
        with store.write("prog") as tx:
            for path, journal_key in (
                (target, key), (missing, "PROG:missing"), (orphan, "PROG:pre-cutover"),
                (outside, "PROG:escape"), (base / "PROG", "PROG:whole-core"),
            ):
                _insert(tx, "prog_bookkeeping_reclaim", path=str(path), journal_key=journal_key,
                        kind="journal_dir", queued_at=NOW)
        with _held(target / "execution.lock"):
            bk.reclaim_disk(base_dir=base, limit=32, budget_s=10, now=NOW)
            assert target.exists()
            assert _one(store, "prog_operation_journals")["journal_dir"] == str(target)
        bk.reclaim_disk(base_dir=base, limit=32, budget_s=10, now=NOW)
        assert not target.exists() and not orphan.exists() and not missing.exists()
        assert _one(store, "prog_operation_journals")["journal_dir"] is None
        queued = {r["path"] for r in store.read("SELECT * FROM prog_bookkeeping_reclaim")}
        assert not {str(target), str(orphan), str(missing)} & queued
        assert (outside / "keep.txt").read_text() == "Do not delete this file."
        assert (base / "PROG").is_dir()
        before = _snapshot(store)
        bk.reclaim_disk(base_dir=base, limit=32, budget_s=10, now=NOW)
        assert _snapshot(store) == before

    def test_shared_migration_lock_and_mirror_drift_hash(self, tmp_path):
        b = _b()
        base = tmp_path / "bookkeeping"
        base.mkdir()
        with _held(base / "_migrate.lock"):
            with pytest.raises(b.BookkeepingConflict, match="bookkeeping_migration_in_progress"):
                with b.acquire_bookkeeping_shared_lock(base):
                    raise AssertionError("A shared writer lock crossed the exclusive migration lock.")
        with b.acquire_bookkeeping_shared_lock(base):
            assert _is_exclusively_locked(base / "_migrate.lock")
        store, bk = _core_store()
        bk.set_rendered_sha256(P, "a" * 64, min_version=1)
        key = _record(bk, "A newer semantic version")
        bk.step(P, journal_key=key, expected_version=1, next_step="The newer semantic state.")
        bk.set_rendered_sha256(P, "b" * 64, min_version=2)
        assert b.Bookkeeping.check_mirror_drift(store, P, "Stray text.")["drifted"] is True


def _legacy_state(version=7):
    return {
        "schema_version": 1, "program": P, "version": version, "updated": _iso(),
        "stage_configuration": "[ap:POLICY]", "profile": "minimal", "ledger": "[ap:LEDGER]",
        "keep_writable": [UNIT], "next_step": "Collect the worker.",
        "next_reads": [SPEC], "active_scopes": [UNIT],
        "in_flight": [{"socket": OLD, "session_id": "cc-worker", "role": "IMPLEMENTER",
                       "status": "running", "since": _iso(NOW - DAY)}],
        "waits": [{"kind": "seat", "target": "cc-worker", "socket": OLD}],
        "log_head": None,
        "handoff": {
            "reason": "The predecessor stopped.", "next_step": "A legacy duplicate next step.",
            "predecessor": {"number": 3, "session_id": "cc-conductor"},
            "successor": None, "next_reads": [SPEC],
            "unhandled_returns": [{"return_id": "seat:cc-worker:one", "socket": OLD}],
            "chat_only_notes": [],
        },
    }


class CountingWorkflowy:
    """A bounded-read Workflowy transport, with exact delivered-node accounting."""

    def __init__(self, *, history=True, history_count=0, state=None):
        self.rows = {}
        self.calls, self.writes, self.reads = [], [], []
        self.receipts = {}
        self.nodes_read = self.note_bytes_read = self.history_dock_children_read = 0
        self.after_pin = None
        self._serial = 0
        self.put(P, "🧪 PROGRAM · Bookkeeping acceptance #prog-root", None, _fenced({
            "program_interface": {
                "schema_version": 1, "seeded_by": "human", "state": STATE,
                "sessions": [], "sessions_archive": ARCHIVE, "seal": None,
            },
        }))
        self.put(STATE, "⚙️ ConductorState · v7", P, _fenced({"conductor_state": state or _legacy_state()}))
        self.put("[ap:POLICY]", "StageConfiguration", P, _fenced({"policy": {"profile": "minimal"}}))
        self.put(SPEC, "UnitSpec · LOCKED · rev 3", UNIT, "The existing locked contract.")
        self.put(UNIT, "📁 Unit · Active work", P)
        self.put(OLD, "⚖️ RESULT · Previous leg", UNIT, "## Result\nThe previous leg landed.\n")
        self.put(ARCHIVE, "Conductor sessions · earlier", P, "")
        self.put("[ap:OLDSESSION]", "Old registry part", ARCHIVE, "Large old registry prose. " * 100)
        self.put(FROZEN_SCOPE, "📁 Unit · Finished #frozen", P)
        self.put("[ap:FROZENCHILD]", "Finished child", FROZEN_SCOPE, "Finished history. " * 100)
        if history:
            self.put(HISTORY, "📁 Conductor history · [ap:PROG] #wfy-ns--local #pinned", P,
                     "Bounded logs, Reports, and receipts.")
        for i in range(history_count):
            self.put(f"[ap:HIST{i}]", f"Conductor run · Old operation {i} #frozen", HISTORY,
                     "A retained receipt. " + "x" * 2200)

    def put(self, handle, title, parent, note="", *, completed=False):
        tags = re.findall(r"(?<!\S)#[\w-]+", title)
        name = title if re.match(r"^\[ap:[A-Za-z0-9]+\](?:\s|$)", title) else f"{handle} {title}"
        self.rows[handle] = {
            "id": handle, "uuid": handle, "ap_id": handle, "name": name,
            "title": title, "parent_id": parent, "parent": parent, "note": note,
            "tags": tags, "completed": completed, "created_at": NOW - 10 * DAY,
            "modified_at": NOW - 10 * DAY, "createdAt": NOW - 10 * DAY, "modifiedAt": NOW - 10 * DAY,
        }

    def key(self, handle):
        for key in self.rows:
            if str(key).upper() == str(handle).upper():
                return key
        raise KeyError(handle)

    def below(self, handle, ancestor):
        current, seen = self.rows[handle].get("parent_id"), set()
        while current in self.rows and current not in seen:
            if current == ancestor:
                return True
            seen.add(current)
            current = self.rows[current].get("parent_id")
        return False

    def _read(self, row):
        self.nodes_read += 1
        self.note_bytes_read += len((row.get("note") or "").encode("utf-8"))
        self.history_dock_children_read += int(self.below(row["id"], HISTORY))
        self.reads.append(row["id"])
        return copy.deepcopy(row)

    def reset_counts(self):
        self.nodes_read = self.note_bytes_read = self.history_dock_children_read = 0
        self.reads.clear()

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False

    async def read_note(self, handle):
        row = self._read(self.rows[self.key(handle)])
        self.calls.append(("node", "read", {"node_handle": handle}, None))
        return row["name"], row.get("note") or ""

    async def children(self, parent):
        parent = self.key(parent)
        return [self._read(row) for row in self.rows.values() if row.get("parent_id") == parent]

    def _scry(self, handle, depth=None):
        handle = self.key(handle)
        delivered = []

        def visit(identifier, level):
            row = self._read(self.rows[identifier])
            delivered.append(identifier)
            children = [r["id"] for r in self.rows.values() if r.get("parent_id") == identifier]
            row["children"] = [visit(child, level + 1) for child in children] if depth is None or level < depth else []
            row["children_status"] = "complete" if not children or depth is None or level < depth else "not_exported"
            return row

        root = visit(handle, 0)
        return {"success": True, "root": root, "children": root["children"],
                "node_count": len(delivered), "export_root_children_status": "complete"}

    async def call(self, family, verb, params, *, invocation_id=None, **kwargs):
        self.calls.append((family, verb, copy.deepcopy(params), invocation_id))
        if (family, verb) == ("node", "scry"):
            return json.dumps(self._scry(params["root_handle"], params.get("depth")))
        if verb in ("dock.peek", "children"):
            parent = params.get("dock_handle") or params.get("parent_handle") or params.get("node_handle")
            return json.dumps({"success": True, "rows": await self.children(parent)})
        if verb == "ancestors":
            current, chain = self.key(params["node_handle"]), []
            while current in self.rows:
                chain.append(current)
                current = self.rows[current].get("parent_id")
            return json.dumps({"success": True, "rows": [self._read(self.rows[h]) for h in reversed(chain)]})
        if verb == "resolve":
            try:
                row = self.rows[self.key(params.get("node_handle") or params.get("handle"))]
            except KeyError:
                return json.dumps({"success": False, "error": {"code": "not_found"}})
            return json.dumps({"success": True, "uuid": row["id"], "ap_id": row["ap_id"],
                               "detail": {"uuid": row["id"], "ap_id": row["ap_id"]}})
        if verb == "read":
            name, note = await self.read_note(params["node_handle"])
            return json.dumps({"success": True, "name": name, "note": note})
        if verb == "freeze.status":
            frozen = [{"root": h, "ap_id": h, "registered": True, "contested": False}
                      for h, r in self.rows.items() if "#frozen" in r["tags"]]
            pins = [{"node": h} for h, r in self.rows.items() if "#pinned" in r["tags"]]
            return json.dumps({"success": True, "frozen_roots": frozen, "pins": pins,
                               "detail": {"frozen_roots": frozen, "pins": pins}})
        if invocation_id and invocation_id in self.receipts:
            return self.receipts[invocation_id]
        self.writes.append((family, verb, copy.deepcopy(params), invocation_id))
        if verb in ("point.capture", "dock.create"):
            self._serial += 1
            handle = f"[ap:CREATED{self._serial}]"
            title = params.get("name") or params.get("topic")
            note = params.get("content", params.get("description", ""))
            if verb == "dock.create":
                assert params["record_kind"] == "scope" and params.get("local") is True
                title += " #wfy-ns--local"
            for tag in params.get("tags") or ():
                title += " #" + tag.lstrip("#")
            self.put(handle, title, self.key(params["parent_handle"]), note)
            reply = {"success": True, "uuid": handle, "ap_id": handle,
                     "detail": {"uuid": handle, "ap_id": handle, "root_node_ids": [handle]},
                     "root_node_ids": [handle]}
        elif verb in ("pin", "freeze", "unfreeze"):
            applied, refused = [], []
            for handle in params["handles"]:
                handle = self.key(handle)
                row = self.rows[handle]
                if verb == "freeze" and "#pinned" in row["tags"]:
                    refused.append({"handle": handle, "root": handle, "reason": "pinned", "code": "pinned"})
                    continue
                mark = "#pinned" if verb == "pin" else "#frozen"
                if verb == "unfreeze":
                    row["tags"] = [t for t in row["tags"] if t != mark]
                    row["name"] = row["name"].replace(" " + mark, "")
                elif mark not in row["tags"]:
                    row["tags"].append(mark)
                    row["name"] += " " + mark
                applied.append({"node": handle, "root": handle, "ap_id": handle,
                                "fingerprint": "fixture", "registered": True})
            key = {"pin": "pinned", "freeze": "frozen", "unfreeze": "thawed"}[verb]
            reply = {"success": True, "detail": {key: applied, "refused": refused}}
        elif verb in ("edit", "append_note", "prepend_note"):
            handle = self.key(params["node_handle"])
            row = self.rows[handle]
            assert "#frozen" not in row["tags"], f"An immutable fixture record was edited: {handle}"
            old, edits = row.get("note") or "", params.get("note_edits")
            matches = []
            if verb in ("append_note", "prepend_note"):
                text, separator = params["text"], params.get("separator", "\n")
                row["note"] = old + separator + text if verb == "append_note" else text + separator + old
            elif "note" in params:
                row["note"] = params["note"]
            elif edits is not None or "note_search" in params:
                edits = edits if edits is not None else [
                    {"search": params["note_search"], "replace": params.get("note_replace", "")}]
                updated = old
                for edit in edits:
                    count = updated.count(edit["search"])
                    matches.append({"matched": count == 1, "index": updated.find(edit["search"])})
                    if count == 1:
                        updated = updated.replace(edit["search"], edit.get("replace") or "", 1)
                if all(item["matched"] for item in matches):
                    row["note"] = updated
            if "name" in params:
                row["name"] = f"{handle} {params['name']}"
            reply = {"success": True, "edits_applied": len(matches) if all(m["matched"] for m in matches) else 0,
                     "edit_results": matches}
        elif verb == "complete":
            self.rows[self.key(params["node_handle"])]["completed"] = True
            reply = {"success": True}
        else:
            raise AssertionError(f"Unexpected Workflowy boundary: {family}.{verb}")
        rendered = json.dumps(reply)
        if invocation_id:
            self.receipts[invocation_id] = rendered
        if verb == "pin" and self.after_pin is not None:
            result = self.after_pin()
            if inspect.isawaitable(result):
                await result
        return rendered


def _envelope(*, data=None, items=None, more=False, cursor=None, error=None):
    return {"ok": error is None, "as_of": NOW, "coverage": {"store": "ok"}, "stale": [],
            "data": data, "items": items, "has_more": more, "next_cursor": cursor, "error": error}


class MigrationRoom:
    """The public Room page shape; only migration discovery is external here."""

    def __init__(self, sessions=()):
        self.session_rows = list(sessions)
        self.calls = []

    def sessions(self, **kwargs):
        self.calls.append(("sessions", copy.deepcopy(kwargs)))
        offset = int(kwargs.get("cursor") or 0)
        rows = self.session_rows[offset:offset + 1]
        more = offset + len(rows) < len(self.session_rows)
        return _envelope(items=rows, more=more, cursor=str(offset + 1) if more else None)

    def programs(self, **kwargs):
        self.calls.append(("programs", copy.deepcopy(kwargs)))
        return _envelope(items=[{"program": P, "handle": P, "kind": "full", "status": "running"}])


def _migration_env(tmp_path, sessions=()):
    b = _b()
    m = _module("engine.prog.bookkeeping_migrate")
    store = Store.memory()
    b.Bookkeeping.ensure(store)
    base = tmp_path / "bookkeeping"
    base.mkdir(parents=True, exist_ok=True)
    wf = CountingWorkflowy(history=False)
    return SimpleNamespace(b=b, m=m, store=store, base=base, wf=wf, room=MigrationRoom(sessions))


def _migrate(env, **kwargs):
    return asyncio.run(env.m.migrate_bookkeeping(
        env.store, wf=env.wf, room=env.room, base_dir=env.base, now=NOW, **kwargs,
    ))


def _disk_journal(base, operation, *, kind="step", outcome="failed", age=1,
                  phase="before", after_version=6, core="PROG", submitted=None):
    """The exact legacy input.json / journal.json envelope, not a new importer API."""
    identity = [P, PAGE if kind == "step" else 3, operation]
    digest = _cb()._digest(identity)
    directory = Path(base) / core / digest
    directory.mkdir(parents=True, exist_ok=True)
    submitted = submitted or f"The exact submitted input for {operation}."
    sha = _sha(submitted)
    phase_name = "record and human" if kind == "step" else "write the baton"
    steps = {"check" if kind == "step" else "export": {"status": "completed"}}
    if phase in ("after", "during"):
        steps[phase_name] = {"status": "completed" if phase == "after" else "in progress"}
    journal = {
        "schema_version": 1, "identity": identity, "operation": operation, "kind": kind,
        "program": P, "instruction": PAGE, "input_sha256": sha, "input_bytes": len(submitted.encode("utf-8")),
        "journal": str(directory / "journal.json"), "outcome": outcome, "steps": steps,
        "effects": {}, "produce": {}, "started_at": NOW - (age + 1) * DAY,
        "updated_at": NOW - age * DAY,
        "finished_at": NOW - age * DAY if outcome in ("completed", "abandoned", "failed") else None,
        "next": "Resume the retained operation.",
    }
    plan = {"kind": kind, "program": P, "page": PAGE, "state_plan": {"after": {"version": after_version}},
            "context": {"root": {"id": P, "ap_id": P}, "tree": {"root": P, "nodes": []}}}
    (directory / "input.json").write_text(json.dumps({
        "identity": identity, "input_sha256": sha, "submitted": submitted, "plan": plan,
    }), encoding="utf-8")
    (directory / "journal.json").write_text(json.dumps(journal), encoding="utf-8")
    (directory / "execution.lock").touch()
    return directory, journal


def _save_journal(directory, journal):
    (directory / "journal.json").write_text(json.dumps(journal), encoding="utf-8")


class TestP2Migration:
    def test_single_tx_atomic_cutover_and_idempotence(self, tmp_path, monkeypatch):
        env = _migration_env(tmp_path)
        recent, _ = _disk_journal(env.base, "Recent completed", outcome="completed", age=5, phase="after")
        old, _ = _disk_journal(env.base, "Old completed", outcome="completed", age=91, phase="after")
        locks = [env.base / "_migrate.lock", env.base / "PROG" / "mutation.lock",
                 recent / "execution.lock", old / "execution.lock"]
        observed, statements = [], []
        workflowy_lock_spans = []
        original_read, original_call = env.wf.read_note, env.wf.call

        async def read_under_locks(*args, **kwargs):
            workflowy_lock_spans.append([_is_exclusively_locked(path) for path in locks])
            return await original_read(*args, **kwargs)

        async def call_under_locks(*args, **kwargs):
            workflowy_lock_spans.append([_is_exclusively_locked(path) for path in locks])
            return await original_call(*args, **kwargs)

        monkeypatch.setattr(env.wf, "read_note", read_under_locks)
        monkeypatch.setattr(env.wf, "call", call_under_locks)

        def trace(statement):
            statements.append(statement)
            if statement in ("BEGIN IMMEDIATE", "COMMIT"):
                observed.append((statement, [_is_exclusively_locked(path) for path in locks]))

        env.store.db.set_trace_callback(trace)
        report = _migrate(env)
        assert report["ok"]
        assert sum(s == "BEGIN IMMEDIATE" for s in statements) == 1
        assert sum(s == "COMMIT" for s in statements) == 1
        assert observed == [("BEGIN IMMEDIATE", [True] * 4), ("COMMIT", [True] * 4)]
        assert workflowy_lock_spans and all(all(span) for span in workflowy_lock_spans)
        assert all(not _is_exclusively_locked(path) for path in locks)
        assert env.b.Bookkeeping.is_migrated(env.store)
        state = _one(env.store, "prog_conductor_state")
        assert state["version"] == 7 and state["next_step"] == "Collect the worker."
        assert state["last_rendered_sha256"] == _sha(env.wf.rows[STATE]["note"])
        history = state["history_dock_ap"]
        assert history and "#pinned" in env.wf.rows[history]["tags"]
        assert "#wfy-ns--local" in env.wf.rows[history]["tags"]
        kinds = {r["item_kind"] for r in env.store.read("SELECT * FROM prog_conductor_items")}
        assert kinds == {"in_flight", "wait", "scope_entry", "unreviewed_arrival"}
        row = _one(env.store, "prog_operation_journals")
        assert row["journal_dir"] == str(recent) and row["outcome"] == "completed"
        assert row["phase2_committed_at"] == NOW - 5 * DAY and row["phase2_state_version"] == 6
        assert _one(env.store, "prog_bookkeeping_reclaim")["path"] == str(old)
        before, changes, calls = _snapshot(env.store), env.store.db.total_changes, len(env.wf.calls)
        assert _migrate(env)["already_migrated"] is True
        assert _snapshot(env.store) == before and env.store.db.total_changes == changes
        assert len(env.wf.calls) == calls

        # A fault at the final commit cannot leave even the migration marker behind.
        failing = _migration_env(tmp_path / "rollback")
        original = failing.store.write

        @contextmanager
        def abort(module):
            with original(module) as tx:
                yield tx
                raise RuntimeError("Injected cutover commit failure.")

        before = _snapshot(failing.store)
        with monkeypatch.context() as patch:
            patch.setattr(failing.store, "write", abort)
            with pytest.raises(RuntimeError, match="Injected cutover"):
                _migrate(failing)
        assert _snapshot(failing.store) == before and not failing.b.Bookkeeping.is_migrated(failing.store)

    @pytest.mark.parametrize("case", [
        "own turn", "top-level turn live", "nested turn live", "allow busy",
        "migration lock", "mutation lock", "execution lock",
    ])
    @pytest.mark.parametrize("backend", ["claude", "opencode", "neon"])
    def test_busy_conductor_and_held_lock_refusals(self, tmp_path, case, backend):
        sid = {"claude": "cc-conductor", "opencode": "ses_conductor", "neon": "agy-conductor"}[backend]
        row = {"id": sid, "program": P, "role": "conductor", "state": "open"}
        if case in ("own turn", "allow busy"):
            row["assessment"] = {"work": {"own_turn": "busy"}}
        elif case == "top-level turn live":
            row["turn_live"] = True
        elif case == "nested turn live":
            row["assessment"] = {"work": {"turn_live": True}}
        env = _migration_env(tmp_path, [{"id": "cc-idle", "assessment": {"work": {"own_turn": "idle"}}}, row])
        directory, _ = _disk_journal(env.base, "Lock fixture", phase="before")
        paths = {"migration lock": env.base / "_migrate.lock",
                 "mutation lock": env.base / "PROG" / "mutation.lock",
                 "execution lock": directory / "execution.lock"}
        before, changes = _snapshot(env.store), env.store.db.total_changes
        with _held(paths[case]) if case in paths else nullcontext():
            if case == "allow busy":
                assert _migrate(env, allow_busy=True)["ok"]
                assert env.b.Bookkeeping.is_migrated(env.store)
                return
            with pytest.raises(env.m.MigrationError) as error:
                _migrate(env)
        _assert_code(error, "lock_held_during_migrate" if case in paths else "conductor_busy_during_migrate")
        assert _snapshot(env.store) == before and env.store.db.total_changes == changes
        assert not env.b.Bookkeeping.is_migrated(env.store)
        assert not env.wf.writes
        assert any(call[1].get("cursor") for call in env.room.calls if call[0] == "sessions")

    @pytest.mark.parametrize("case", ["same version edit", "version edit", "cohorts A and B", "cohort C", "quarantine"])
    def test_direct_mcp_pre_commit_fence_and_cohort_abc_and_lock_checked_quarantine(self, tmp_path, case):
        env = _migration_env(tmp_path)
        if case in ("same version edit", "version edit"):
            async def edit_after_pin():
                env.wf.after_pin = None
                value = _decode(env.wf.rows[STATE]["note"])
                value["next_step"] = "A direct MCP edit after the pin."
                if case == "version edit":
                    value["version"] += 1
                await env.wf.call("node", "edit", {"node_handle": STATE, "note": _fenced({"conductor_state": value})})

            env.wf.after_pin = edit_after_pin
            before, changes = _snapshot(env.store), env.store.db.total_changes
            with pytest.raises(env.m.MigrationError) as error:
                _migrate(env)
            _assert_code(error, "conductor_state_changed_during_migrate")
            assert _snapshot(env.store) == before and env.store.db.total_changes == changes
            assert not env.b.Bookkeeping.is_migrated(env.store)
            assert _migrate(env)["ok"]
            assert _one(env.store, "prog_conductor_state")["next_step"] == "A direct MCP edit after the pin."
            creates = [call for call in env.wf.writes if call[1] == "dock.create"]
            assert len(creates) == 1
            return
        if case == "quarantine":
            bad, _ = _disk_journal(env.base, "Corrupt directory")
            neighbor, _ = _disk_journal(env.base, "Keep the neighbor")
            (bad / "journal.json").write_text("{", encoding="utf-8")
            with _held(bad / "execution.lock"):
                with pytest.raises(env.m.MigrationError) as error:
                    env.m.quarantine_corrupt(bad, base_dir=env.base, now=NOW)
                _assert_code(error, "journal_lock_held")
                assert bad.exists() and not (env.base / "_quarantine").exists()
            outside = tmp_path / "outside"
            outside.mkdir()
            link = env.base / "PROG" / ("e" * 64)
            link.symlink_to(outside, target_is_directory=True)
            for path in (outside, link, env.base, env.base / "PROG", env.base / "_quarantine"):
                with pytest.raises(env.m.MigrationError) as error:
                    env.m.quarantine_corrupt(path, base_dir=env.base, now=NOW)
                _assert_code(error, "quarantine_path_invalid")
            with _held(env.base / "_migrate.lock"):
                with pytest.raises(env.m.MigrationError) as error:
                    env.m.quarantine_corrupt(bad, base_dir=env.base, now=NOW)
                _assert_code(error, "journal_lock_held")
            env.m.quarantine_corrupt(bad, base_dir=env.base, now=NOW)
            moved = list((env.base / "_quarantine").iterdir())
            assert len(moved) == 1 and (moved[0] / "journal.json").read_text() == "{"
            assert not bad.exists() and neighbor.exists() and outside.exists()
            return
        if case == "cohort C":
            _disk_journal(env.base, "Ambiguous partial state", phase="during", after_version=7)
            before, changes = _snapshot(env.store), env.store.db.total_changes
            with pytest.raises(env.m.MigrationError) as error:
                _migrate(env)
            _assert_code(error, "ambiguous_pre_cutover_phase2")
            assert _snapshot(env.store) == before and env.store.db.total_changes == changes
            return
        a, _ = _disk_journal(env.base, "Imported A", phase="after")
        before_phase2, _ = _disk_journal(env.base, "Imported uncommitted", outcome="unknown", phase="before")
        assert _migrate(env)["ok"]
        key_a, key_before = f"PROG:{a.name}", f"PROG:{before_phase2.name}"
        stamped = _one(env.store, "prog_operation_journals", "journal_key=?", (key_a,))
        uncommitted = _one(env.store, "prog_operation_journals", "journal_key=?", (key_before,))
        assert stamped["phase2_committed_at"] is not None and stamped["phase2_state_version"] == 7
        assert uncommitted["phase2_committed_at"] is uncommitted["phase2_state_version"] is None
        bk = env.b.Bookkeeping(env.store, base_dir=env.base)
        newer = _record(bk, "Post-cutover B")
        bk.step(P, journal_key=newer, expected_version=7, next_step="Newer B state.")
        before = _snapshot(env.store)
        assert bk.step(P, journal_key=key_a, expected_version=6)["already_committed"] is True
        with pytest.raises(env.b.BookkeepingConflict):
            bk.step(P, journal_key=key_before, expected_version=6)
        assert _snapshot(env.store) == before

    @pytest.mark.parametrize("case", [
        "corrupt YAML", "duplicate YAML key", "broken state pointer",
        "truncated journal", "non-UTF-8 journal", "duplicate SHA",
    ])
    def test_corrupt_yaml_malformed_json_and_dup_sha_fail_closed(self, tmp_path, case):
        env = _migration_env(tmp_path)
        if case == "corrupt YAML":
            env.wf.rows[STATE]["note"] = "```yaml\nconductor_state: [\n```\n"
        elif case == "duplicate YAML key":
            env.wf.rows[STATE]["note"] = "```yaml\nconductor_state:\n  version: 7\n  version: 8\n```\n"
        elif case == "broken state pointer":
            env.wf.rows[P]["note"] = env.wf.rows[P]["note"].replace(STATE, "[ap:MISSING]")
        elif case in ("truncated journal", "non-UTF-8 journal"):
            directory, _ = _disk_journal(env.base, "Malformed JSON")
            (directory / "journal.json").write_bytes(b'{"outcome":' if case == "truncated journal" else b"\xff")
        else:
            # Both directories normalize to the same canonical program and identity
            # digest. They are real, distinct ext4 paths with different input hashes.
            one, _ = _disk_journal(env.base, "Duplicate identity", core="PROG", submitted="First submitted bytes.")
            two, _ = _disk_journal(env.base, "Duplicate identity", core="prog", submitted="Different submitted bytes.")
            assert one.name == two.name and one != two
        expected = ("corrupt_conductor_state" if case in (
            "corrupt YAML", "duplicate YAML key", "broken state pointer") else
                    "duplicate_journal_sha_mismatch" if case == "duplicate SHA" else "corrupt_journal")
        before, changes = _snapshot(env.store), env.store.db.total_changes
        with pytest.raises(env.m.MigrationError) as error:
            _migrate(env)
        _assert_code(error, expected)
        assert _snapshot(env.store) == before and env.store.db.total_changes == changes
        assert not env.b.Bookkeeping.is_migrated(env.store) and not env.wf.writes
        if expected == "corrupt_journal":
            assert str(directory) in str(error.value) and "--quarantine-corrupt" in str(error.value)

    @pytest.mark.parametrize("kind,later", [
        ("step", "start"), ("step", "card and parse"), ("step", "wait"),
        *(("handoff", step) for step in (
            "check records", "file the account", "link HTML", "freeze",
            "seat the successor", "record successor", "card")),
    ])
    def test_cohort_a_later_step_witnesses_and_version_contradictions(self, tmp_path, kind, later):
        env = _migration_env(tmp_path)
        directory, journal = _disk_journal(env.base, f"Later {later}", kind=kind, outcome="unknown", phase="before")
        journal["steps"] = {later: {"status": "in progress"}}
        source = json.loads((directory / "input.json").read_text())
        for raw in ("in progress", "still running", "in_progress", "unknown", "failed"):
            for later_status in ("in progress", "completed", "failed", "unknown"):
                journal["outcome"] = raw
                journal["steps"][later]["status"] = later_status
                cohort, metadata = env.m.classify_journal_cohort(
                    journal, source, imported_state=_legacy_state(),
                    imported_note_sha256=_sha(env.wf.rows[STATE]["note"]), imported_yaml_version=7, now=NOW,
                )
                assert cohort == "cohort_a" and metadata["phase2_committed_at"] is not None
                assert metadata["phase2_state_version"] == 7
        phase_name = "record and human" if kind == "step" else "write the baton"
        journal["steps"] = {phase_name: {"status": "completed"}}
        source["plan"]["state_plan"]["after"]["version"] = 8
        with pytest.raises(env.m.MigrationError) as error:
            env.m.classify_journal_cohort(
                journal, source, imported_state=_legacy_state(), imported_note_sha256=_sha(env.wf.rows[STATE]["note"]),
                imported_yaml_version=7, now=NOW,
            )
        _assert_code(error, "ambiguous_pre_cutover_phase2")

    def test_dry_run_imports_nothing_and_releases_the_real_locks(self, tmp_path):
        env = _migration_env(tmp_path)
        directory, _ = _disk_journal(env.base, "Dry-run journal", outcome="completed", phase="after")
        before, changes = _snapshot(env.store), env.store.db.total_changes
        report = _migrate(env, dry_run=True)
        assert report["ok"] and not env.b.Bookkeeping.is_migrated(env.store)
        assert _snapshot(env.store) == before and env.store.db.total_changes == changes
        assert env.wf.writes == []
        assert all(not _is_exclusively_locked(path) for path in (
            env.base / "_migrate.lock", env.base / "PROG" / "mutation.lock", directory / "execution.lock"))

    @pytest.mark.parametrize("kind", ["step", "handoff"])
    @pytest.mark.parametrize("witness", ["note SHA", "state version", "tidied log head"])
    def test_cohort_a_requires_one_real_corroborating_witness(self, tmp_path, kind, witness):
        env = _migration_env(tmp_path)
        directory, journal = _disk_journal(env.base, "Corroborated journal", kind=kind, phase="after")
        source = json.loads((directory / "input.json").read_text())
        imported = _legacy_state()
        source["plan"]["state_plan"]["after"] = {}
        note_sha = _sha(env.wf.rows[STATE]["note"])
        if witness == "note SHA":
            journal["state_readback"] = {"note_sha256": note_sha}
        elif witness == "state version":
            source["plan"]["state_plan"]["after"]["version"] = 6
        else:
            imported["log_head"] = "[ap:IMPORTEDLOG]"
            journal.update(tidied_state={"version": 7}, produce={"log": "[ap:IMPORTEDLOG]"})
        cohort, metadata = env.m.classify_journal_cohort(
            journal, source, imported_state=imported, imported_note_sha256=note_sha,
            imported_yaml_version=7, now=NOW)
        assert cohort == "cohort_a" and metadata["phase2_state_version"] == 7
        journal.pop("state_readback", None)
        journal.pop("tidied_state", None)
        journal["produce"] = {}
        source["plan"]["state_plan"]["after"] = {}
        with pytest.raises(env.m.MigrationError) as error:
            env.m.classify_journal_cohort(
                journal, source, imported_state=imported, imported_note_sha256=note_sha,
                imported_yaml_version=7, now=NOW)
        _assert_code(error, "ambiguous_pre_cutover_phase2")

    @pytest.mark.parametrize("kind,step", [
        ("step", "state before start"), ("step", "record and human"),
        ("handoff", "log and tidy"), ("handoff", "write the baton"),
    ])
    def test_each_partially_applied_state_phase_is_cohort_c(self, tmp_path, kind, step):
        env = _migration_env(tmp_path)
        directory, journal = _disk_journal(env.base, "Half-applied Phase 2", kind=kind, phase="before", after_version=7)
        source = json.loads((directory / "input.json").read_text())
        journal["steps"][step] = {"status": "in progress"}
        with pytest.raises(env.m.MigrationError) as error:
            env.m.classify_journal_cohort(
                journal, source, imported_state=_legacy_state(),
                imported_note_sha256=_sha(env.wf.rows[STATE]["note"]), imported_yaml_version=7, now=NOW)
        _assert_code(error, "ambiguous_pre_cutover_phase2")

    def test_retired_non_current_conductor_does_not_block_while_current_or_alive_blocks(self, tmp_path):
        retired = {
            "id": "ses_retired_019", "program": P, "role": "conductor", "state": "open", "turn_live": True,
            "tenure": {"role": "conductor", "scope": f"program:{P}", "number": 19, "sub_ordinal": "", "current": False},
            "assessment": {"lifecycle": {"process_state": "none"}, "work": {"turn_live": True}},
        }
        env = _migration_env(tmp_path / "retired_only", [retired])
        assert _migrate(env)["ok"] and env.b.Bookkeeping.is_migrated(env.store)

        current = {
            **retired, "id": "agy-current-140",
            "tenure": {**retired["tenure"], "number": 140, "current": True},
            "assessment": {"lifecycle": {"process_state": "alive"}, "work": {"turn_live": True}},
        }
        env_cur = _migration_env(tmp_path / "current_live", [retired, current])
        with pytest.raises(env_cur.m.MigrationError) as err_cur:
            _migrate(env_cur)
        _assert_code(err_cur, "conductor_busy_during_migrate")

        retired_alive = {
            **retired, "id": "cc-retired-alive",
            "assessment": {"lifecycle": {"process_state": "alive"}, "work": {"turn_live": True}},
        }
        env_alive = _migration_env(tmp_path / "retired_alive", [retired_alive])
        with pytest.raises(env_alive.m.MigrationError) as err_alive:
            _migrate(env_alive)
        _assert_code(err_alive, "conductor_busy_during_migrate")

    def test_superseded_partial_phase2_is_cohort_a_while_head_or_missing_version_refuses(self, tmp_path):
        env = _migration_env(tmp_path)
        note_sha = _sha(env.wf.rows[STATE]["note"])
        for kind, step in (("handoff", "log and tidy"), ("step", "record and human")):
            directory, journal = _disk_journal(
                env.base, f"Superseded {kind}", kind=kind, outcome="unknown", phase="before", after_version=5)
            source = json.loads((directory / "input.json").read_text())
            journal["steps"][step] = {"status": "in progress"}
            cohort, metadata = env.m.classify_journal_cohort(
                journal, source, imported_state=_legacy_state(),
                imported_note_sha256=note_sha, imported_yaml_version=7, now=NOW)
            assert cohort == "cohort_a"
            assert metadata["phase2_committed_at"] is not None
            assert metadata["phase2_state_version"] == 5

            for blocking_after in (7, 8, None):
                bad_source = copy.deepcopy(source)
                bad_source["plan"]["state_plan"]["after"] = (
                    {} if blocking_after is None else {"version": blocking_after})
                with pytest.raises(env.m.MigrationError) as err:
                    env.m.classify_journal_cohort(
                        journal, bad_source, imported_state=_legacy_state(),
                        imported_note_sha256=note_sha, imported_yaml_version=7, now=NOW)
                _assert_code(err, "ambiguous_pre_cutover_phase2")

    @pytest.mark.parametrize("case", [
        "scry_archived", "dock_create_archived_code",
        "dock_create_rate_limited", "dock_create_prose_spoof",
    ])
    def test_archived_root_skips_history_dock_while_other_create_failures_refuse(
        self, tmp_path, monkeypatch, case
    ):
        env = _migration_env(tmp_path / case)
        original_call = env.wf.call

        async def patched_call(family, verb, params, **kwargs):
            if case == "scry_archived" and (family, verb) == ("node", "scry"):
                reply = json.loads(await original_call(family, verb, params, **kwargs))
                reply["archive_warning"] = "⚠️⚠️⚠️ ARCHIVED NODE: NOT IN WORKFLOWY."
                reply["archived"] = [{"handle": P, "archive_file": "manager-sessions-253-273.json"}]
                return json.dumps(reply)
            if (family, verb) == ("anchor", "dock.create"):
                if case == "dock_create_archived_code":
                    return json.dumps({
                        "success": False,
                        "operation": "anchor.dock.create",
                        "error": {"code": "archived_node_read_only",
                                  "message": f"anchor.dock.create: the parent {P} is an ARCHIVED node"},
                    })
                if case == "dock_create_rate_limited":
                    return json.dumps({
                        "success": False,
                        "operation": "anchor.dock.create",
                        "error": {"code": "rate_limited", "message": "429"},
                    })
                if case == "dock_create_prose_spoof":
                    return json.dumps({
                        "success": False,
                        "operation": "anchor.dock.create",
                        "error": {"code": "operation_failed",
                                  "message": "did not resolve archived_node_read_only"},
                    })
            return await original_call(family, verb, params, **kwargs)

        monkeypatch.setattr(env.wf, "call", patched_call)
        before, changes = _snapshot(env.store), env.store.db.total_changes
        if case in ("scry_archived", "dock_create_archived_code"):
            report = _migrate(env)
            assert report["ok"] and report["programs"] == 1
            assert env.b.Bookkeeping.is_migrated(env.store)
            state = _one(env.store, "prog_conductor_state")
            assert state["program"] == P and state["version"] == 7
            assert state["history_dock_ap"] is None
            kinds = {r["item_kind"] for r in env.store.read("SELECT * FROM prog_conductor_items")}
            assert kinds == {"in_flight", "wait", "scope_entry", "unreviewed_arrival"}
            assert not [w for w in env.wf.writes if w[1] in ("dock.create", "pin")]
        else:
            with pytest.raises(RuntimeError, match="not acknowledged"):
                _migrate(env)
            assert _snapshot(env.store) == before and env.store.db.total_changes == changes
            assert not env.b.Bookkeeping.is_migrated(env.store)


def _bind(store, number, *, session=None, report=None):
    from engine.seats import Seats, tenures
    _required(tenures, "bind")
    return tenures.bind(
        store, Seats(store).roles, scope=f"program:{P}", role="conductor",
        to=session or f"cc-conductor-{number}", number=number, source="launch",
        report_ap=report, briefs=(SPEC,), now=NOW + number,
    )


def _world(tmp_path, monkeypatch, *, migrated=True, history=True, history_count=0, version=1):
    """Real file-backed Room / Store plus an offline transport and native owners."""
    b = _b()
    prog = _module("engine.prog")
    records_type = _required(prog, "ProgRecords")
    from engine.alloc import Allocator
    from engine.meta import Meta
    from engine.room import Room
    from fixtures.w1_fixtures import make_card1, make_meta_store

    tmp_path.mkdir(parents=True, exist_ok=True)
    engine_dir = tmp_path / "engine"
    engine_dir.mkdir(exist_ok=True)
    monkeypatch.setenv("OC_ENGINE_DIR", str(engine_dir))
    monkeypatch.setenv("OC_BOOKKEEPING_DIR", str(tmp_path / "bookkeeping"))
    initial = make_meta_store(
        sessions=[make_card1("cc-conductor", phase="done", program=P, role="conductor",
                             lifetime_class="conductor")],
        programs=[{"handle": P, "name": "Bookkeeping acceptance", "kind": "full"}], now=NOW,
    )
    prog.ensure(initial)
    records_type(initial).mark_migrated(at=NOW)
    b.Bookkeeping.ensure(initial)
    if migrated:
        _mark(initial)
    _seed_state(
        initial, version=version, history=HISTORY if history else None,
        state_extra_json=json.dumps({"stage_configuration": "[ap:POLICY]", "profile": "minimal",
                                     "ledger": "[ap:LEDGER]", "keep_writable": [UNIT]}),
    )
    _item(initial, UNIT, kind="scope_entry", age=1, payload={"handle": UNIT})
    _item(initial, OLD, age=1,
          payload={"role": "IMPLEMENTER", "status": "running", "since": _iso(NOW - DAY)})
    Allocator(initial).set_policy(P, source="seed", updated_by="fixture")
    _bind(initial, 3, session="cc-conductor")
    path = engine_dir / importlib.import_module("engine.store").FILE_NAME
    initial.backup(path)
    initial.close()
    store = Store.open(path)
    room = Room.over(store, meta=Meta(store, feeds={}, clock=lambda: NOW), clock=lambda: NOW)
    wf = CountingWorkflowy(history=history, history_count=history_count)
    bk = b.Bookkeeping(store, clock=lambda: NOW, base_dir=tmp_path / "bookkeeping")
    state = _one(store, "prog_conductor_state")
    items = [dict(r) for r in store.read("SELECT * FROM prog_conductor_items WHERE status='open'")]
    note, digest = b.render_conductor_state(state, items, updated_iso=_iso())
    wf.rows[STATE]["note"] = note
    with store.write("prog") as tx:
        tx.execute("UPDATE prog_conductor_state SET last_rendered_sha256=? WHERE program=?", (digest, P))
    cb = _cb()
    runtime_type = cb.BookkeepingRuntime

    class OfflineRuntime(runtime_type):
        def __init__(self):
            super().__init__(wf, journal_directory=tmp_path / "bookkeeping")
            self.store, self.bookkeeping, self.room = store, bk, room
            self.started, self.waited, self.launched, self.cards = [], [], [], []
            self.wait_code = 0

        def now(self):
            return _iso()

        async def call(self, family, verb, params, **kwargs):
            return await wf.call(family, verb, params, **kwargs)

        async def preflight(self, context, parsed, jobs):
            # Casting and process admission are native owner boundaries, not W4-D.
            return None

        async def return_loop_enabled(self, program):
            return False

        async def returned_observation(self, returned, *, plan):
            return {"program": P, "return_id": "seat:cc-worker:one", "returned_at": _iso(),
                    "kind": "seat", "target_session": "cc-worker", "base_session": "cc-conductor",
                    "handler": "Conductor"}

        async def start(self, compiled, *, journal, job):
            self.started.append(copy.deepcopy(compiled))
            return {"status": "running", "target": f"cc-worker-{len(self.started)}",
                    "kind": compiled["owner"], "raw_exit": 0, "output": "The native owner accepted the send."}

        async def reconcile_start(self, compiled, *, journal, job, receipt):
            return copy.deepcopy(receipt)

        async def wait(self, target, *, kind, max_s, start):
            self.waited.append((target, kind, max_s))
            return {"raw_exit": self.wait_code, "output": "The native wait owner returned.",
                    "observation": None}

        async def write_card(self, program, card, *, journal):
            self.cards.append(copy.deepcopy(card))
            return {"written": True}

        async def plan_self_resume(self, program, successor=None):
            return {"raw_exit": 0, "output": "The existing launch owner accepted its dry run."}

        async def check_records(self, plan, *, journal):
            from oc_records_check import check_note
            errors = []
            for handle in (STATE, *journal.data.get("produce", {}).values()):
                if not isinstance(handle, str) or handle not in wf.rows:
                    continue
                for block in check_note(wf.rows[handle]["note"]):
                    errors.extend(block["errors"])
            return {"errors": errors}

        async def launch_handoff(self, *, journal, facts):
            from engine.seats import tenures
            number = journal.plan["input"]["session_number"] + 1
            existing = tenures.get(store, f"program:{P}", "conductor", number)
            if existing is None:
                _bind(store, number)
            self.launched.append(number)
            return {"status": "bound", "phase": "bound", "target": f"cc-conductor-{number}",
                    "number": number, "seated_at": _iso(), "predecessor_archived": True,
                    "first_send": {"accepted": True}, "binding": {"verified": True}, "raw_exit": 0}

    runtime = OfflineRuntime()
    return SimpleNamespace(b=b, cb=cb, store=store, bk=bk, room=room, wf=wf, runtime=runtime,
                           path=path, base=tmp_path / "bookkeeping")


def _install_step(env, operation="A", *, next_step="The next durable step.", start=False):
    run = {
        "schema_version": 1, "id": operation, "program": P, "scope": UNIT,
        "producer": {"kind": "conductor", "session": "cc-conductor", "conductor_number": 3},
        "returned": [{"socket": OLD, "version": "rev 1", "disposition": "resolved"}],
        "state": {"set": {"next_step": next_step}, "memory": {"threads": {}, "rules": {}, "owed": {}},
                  "closes": [], "retires": []},
        "next": {"mode": "none"}, "start": None, "then": None, "on_return": None, "tidy": None,
        "card": {"progress": "The current return is recorded."},
    }
    if start:
        run["next"] = {"mode": "create", "form": "quick", "parent": UNIT,
                       "title": "The next worker", "node_type": "ordinary", "tags": ["prog-result"]}
        run["start"] = {"command": "seat.quick", "argv": [
            "--agent", "quick-sol61-high", "--socket", "$socket", "--program", "$program", "--no-wait"]}
    header = _fenced({"conductor_return": {"schema_version": 1, "program": P, "operation": operation}})
    briefing = (
        "## Task\nContinue the assigned work.\n## Purpose\nKeep the existing tools working.\n"
        "## Materials\nThe locked contract.\n## Known\nThe previous leg returned.\n"
        "## Readings\nThe assigned contract.\n## May change\nThe assigned socket.\n"
        "## Bring back\nWrite the Result in the assigned socket.\n"
    )
    note = (
        header + "## What came back\n[ap:OLD] rev 1 returned.\n"
        "## Decided\nContinue the existing contract.\n## For the next seat\n" + briefing +
        "\n## If it happens again\nKeep the operation identity.\n"
        "## For the human\nThe existing work can continue.\n## Run\n" + _fenced({"run": run})
    )
    env.wf.put(PAGE, "Conductor return · " + operation, UNIT, note)
    return run


def _request(env, operation="A", *, number=3, next_step="Collect the current worker."):
    context = asyncio.run(_required(env.cb, "_light_context")(P, env.runtime))
    inventory = env.cb.tidy_inventory(context["state"])["inventory"]
    return {
        "schema_version": 1, "id": operation, "session_number": number, "occasion": "handoff",
        "reason": "Context target reached.", "stopped_at": "[ap:OLD] · The Result was recorded.",
        "next_step": next_step, "next_reads": [SPEC], "waits": [], "unhandled_returns": [],
        "chat_only_notes": [], "tidy": {"inventory": inventory, "keep": list(inventory), "retire": []},
        "report": {"summary": "The current work landed.", "observed_state": "in_progress",
                   "deliverables": [], "evidence": [OLD], "direct_worker_steers": [],
                   "allocator_lines": [], "human": "Integration remains."},
        "tethers": [], "development_artifacts": [],
        "card": {"progress": "The successor can continue."},
    }


def _execute(env, kind, request=None):
    if kind == "step":
        return asyncio.run(env.cb.execute_step(PAGE, runtime=env.runtime))
    return asyncio.run(env.cb.execute_handoff(P, request, runtime=env.runtime))


class SimulatedCrash(BaseException):
    """A process stop must bypass the coordinator's ordinary exception handling."""


def _crash_after_phase2(monkeypatch, env, kind):
    original = getattr(env.b.Bookkeeping, kind)
    armed = [True]

    def commit_then_crash(self, *args, **kwargs):
        result = original(self, *args, **kwargs)
        if armed[0]:
            armed[0] = False
            raise SimulatedCrash("The process stopped after its real Phase 2 commit.")
        return result

    monkeypatch.setattr(env.b.Bookkeeping, kind, commit_then_crash)


def _journal_rows(env):
    return {r["operation_id"]: dict(r) for r in env.store.read("SELECT * FROM prog_operation_journals")}


def _cli(words, capsys):
    import oc_room
    code = oc_room.main([*words, "--json"])
    captured = capsys.readouterr()
    payload = json.loads(captured.out)
    return code, payload


class TestP3RoomAndCLI:
    def test_room_program_baton_and_history_dock(self, tmp_path, monkeypatch):
        from engine.meta import Meta, index
        from engine.room import Room
        from fixtures.w1_fixtures import make_card1
        import oc_room

        env = _world(tmp_path, monkeypatch, migrated=False)
        statements = []
        with Store.reader(env.path) as reader:
            room = Room.over(reader, meta=Meta(reader, feeds={}, clock=lambda: NOW), clock=lambda: NOW)
            reader.db.set_trace_callback(statements.append)
            plain = room.program(P, index_only=True)
            assert plain["ok"] and plain["data"]["conductor_history_dock"] is None
            refused = room.program(P, baton=True, index_only=True)
            assert not refused["ok"] and refused["error"]["code"] == "prog_migration_pending"
            assert oc_room.exit_code(refused) == 75
            journals = room.bookkeeping_journals(P)
            assert not journals["ok"] and oc_room.exit_code(journals) == 75
        _mark(env.store)
        with env.store.write("prog") as tx:
            tx.execute("UPDATE prog_conductor_state SET handoff_active=1, handoff_successor_n=4 WHERE program=?", (P,))
        with Store.reader(env.path) as reader:
            room = Room.over(reader, meta=Meta(reader, feeds={}, clock=lambda: NOW), clock=lambda: NOW)
            reader.db.set_trace_callback(statements.append)
            assert room.program(P, index_only=True)["data"]["conductor_history_dock"] == HISTORY
            baton = room.program(P, baton=True, index_only=True)
            assert baton["ok"] and baton["data"]["baton"]["handoff_stuck"] is True
            assert set(baton["data"]["baton"]["items"]) == {
                "in_flight", "wait", "scope_entry", "unreviewed_arrival"}
        _bind(env.store, 4, session="cc-successor")
        with env.store.write("meta") as tx:
            card = make_card1("cc-successor", phase="running", lifetime_class="conductor", program=P, role="conductor")
            index.put_sessions(tx, [{
                "id": "cc-successor", "backend": "claude", "program": P, "role": "conductor",
                "state": "open", "created": NOW, "recency": NOW, "facts": {"card1": card},
            }])
        with Store.reader(env.path) as reader:
            room = Room.over(reader, meta=Meta(reader, feeds={}, clock=lambda: NOW), clock=lambda: NOW)
            reader.db.set_trace_callback(statements.append)
            assert room.program(P, baton=True, index_only=True)["data"]["baton"]["handoff_stuck"] is False
        assert not any(s.lstrip().upper().startswith(
            ("INSERT", "UPDATE", "DELETE", "CREATE", "ALTER", "BEGIN IMMEDIATE")) for s in statements)

    def test_room_bookkeeping_journals_and_cli_commands(self, tmp_path, monkeypatch, capsys):
        env = _world(tmp_path, monkeypatch)
        import oc_room
        import oc_common
        import oc_seal
        monkeypatch.setattr(oc_common, "WorkflowyHTTP", lambda: env.wf)
        monkeypatch.setattr(oc_seal, "SealClient", lambda: env.wf)
        for i in range(23):
            _record(env.bk, f"Paged journal {i:02d}", outcome="failed", started=NOW)
        first = env.room.bookkeeping_journals(P, outcome="failed", limit=20)
        assert set(first) == {"ok", "as_of", "coverage", "stale", "data", "items", "has_more", "next_cursor", "error"}
        assert first["ok"] and len(first["items"]) == 20 and first["has_more"]
        second = env.room.bookkeeping_journals(P, outcome="failed", limit=20, cursor=first["next_cursor"])
        keys = [r["journal_key"] for r in first["items"] + second["items"]]
        assert len(keys) == len(set(keys)) == 23 and not second["has_more"]
        assert keys == sorted(keys, reverse=True)
        for words in (["program", P, "--baton", "--index-only"],
                      ["bookkeeping", "journals", P, "--outcome", "failed", "--limit", "20"],
                      ["bookkeeping", "migrate", "--dry-run"]):
            args = oc_room.parser().parse_args([*words, "--json"])
            assert args.verb in ("program", "bookkeeping")
            code, answer = _cli(words, capsys)
            assert code == 0 and answer["ok"], answer
        reason = tmp_path / "reason.txt"
        reason.write_text("The operator has collected this baton.", encoding="utf-8")
        with env.store.write("prog") as tx:
            tx.execute("UPDATE prog_conductor_state SET handoff_active=1 WHERE program=?", (P,))
        code, answer = _cli(["bookkeeping", "ack-handoff", P, "--reason-file", str(reason)], capsys)
        assert code == 0 and answer["ok"]
        assert _one(env.store, "prog_conductor_state")["handoff_active"] == 0
        key = _record(env.bk, "CLI abandon", outcome="unknown", directory=env.base)
        code, answer = _cli(["bookkeeping", "abandon", key, "--reason-file", str(reason)], capsys)
        assert code == 0 and answer["ok"]
        assert _one(env.store, "prog_operation_journals", "journal_key=?", (key,))["outcome"] == "abandoned"
        code, answer = _cli(["bookkeeping", "reclaim", "--limit", "32", "--budget-s", "10"], capsys)
        assert code == 0 and answer["ok"]

    def test_cli_exit_75_and_authority_gates(self, tmp_path, monkeypatch, capsys):
        env = _world(tmp_path, monkeypatch, migrated=False)
        import oc_room
        for code in ("prog_migration_pending", "bookkeeping_migration_pending"):
            assert oc_room.exit_code(_envelope(error={"code": code, "message": "Migration is pending."})) == 75
        for words in (["program", P, "--baton", "--index-only"], ["bookkeeping", "journals", P]):
            status, answer = _cli(words, capsys)
            assert status == 75 and not answer["ok"]
        _mark(env.store)
        key = _record(env.bk, "An active executor", outcome="unknown", directory=env.base)
        directory = Path(_one(env.store, "prog_operation_journals")["journal_dir"])
        reason = tmp_path / "reason.txt"
        reason.write_text("The operator resolved this operation.", encoding="utf-8")
        with _held(directory / "execution.lock"):
            status, answer = _cli(["bookkeeping", "abandon", key, "--reason-file", str(reason)], capsys)
            assert status == 5 and "journal_lock_held" in json.dumps(answer)
        _bind(env.store, 4)
        monkeypatch.setenv("CC_CONTEXT_EXECUTION_ID", "cc-conductor")
        before = _snapshot(env.store)
        for words in (["bookkeeping", "ack-handoff", P, "--reason-file", str(reason)],
                      ["bookkeeping", "abandon", key, "--reason-file", str(reason)]):
            status, answer = _cli(words, capsys)
            assert status == 5 and not answer["ok"], answer
        assert _snapshot(env.store) == before


class TestP4SagaAndReads:
    @pytest.mark.parametrize("command", ["step", "handoff"])
    def test_pre_migration_oc_step_oc_handoff_exit_75(self, tmp_path, monkeypatch, capsys, command):
        env = _world(tmp_path, monkeypatch, migrated=False)
        import oc_seal
        adapter = importlib.import_module("oc_" + command)
        monkeypatch.setattr(oc_seal, "SealClient", lambda: env.wf)
        monkeypatch.setattr(adapter, "BookkeepingRuntime", lambda wf: env.runtime)
        if command == "step":
            _install_step(env)
            words = [PAGE, "--json"]
        else:
            path = tmp_path / "handoff.yaml"
            # No state read is needed to author a pre-cutover refusal fixture.
            request = {
                "schema_version": 1, "id": "Pre-cutover handoff", "session_number": 3, "occasion": "handoff",
                "reason": "Context target reached.", "stopped_at": "The preceding leg returned.",
                "next_step": "Collect the worker.", "next_reads": [], "waits": [], "unhandled_returns": [],
                "chat_only_notes": [], "tidy": {"inventory": {}, "keep": [], "retire": []},
                "report": {"summary": "The work is recorded.", "observed_state": "in_progress",
                           "deliverables": [], "evidence": [], "direct_worker_steers": [],
                           "allocator_lines": [], "human": "The successor continues."},
                "tethers": [], "development_artifacts": [], "card": {"progress": "Continue."},
            }
            path.write_text(yaml.safe_dump({"handoff_request": request}), encoding="utf-8")
            words = [P, "--file", str(path), "--json"]
        env.wf.calls.clear()
        before = _snapshot(env.store)
        assert adapter.main(words) == 75
        output = capsys.readouterr()
        assert "bookkeeping_migration_pending" in output.out + output.err
        assert env.wf.calls == [] and env.wf.writes == [] and _snapshot(env.store) == before

    def test_o1_startup_and_scoped_reads_zero_history_children_read(self, tmp_path, monkeypatch):
        measured = {}
        for count in (20, 2000):
            env = _world(tmp_path / str(count), monkeypatch, history_count=count)
            light = _required(env.cb, "_light_context")
            assert not hasattr(env.cb.BookkeepingRuntime, "inventory"), "The uncapped inventory must be deleted."
            _required(env.cb.BookkeepingRuntime, "scope_inventory")
            _install_step(env)
            request = _request(env)
            operations = {
                "startup": lambda: light(P, env.runtime),
                "handoff plan": lambda: env.cb.plan_handoff(P, request, runtime=env.runtime),
                "step plan": lambda: env.cb.plan_step(PAGE, runtime=env.runtime),
                "scope inventory": lambda: env.runtime.scope_inventory(
                    P, scope_handles=(UNIT,), exclude_docks=(HISTORY, ARCHIVE)),
            }
            for name, operation in operations.items():
                env.wf.reset_counts()
                before = len(env.wf.writes)
                result = asyncio.run(operation())
                assert result is not None
                assert env.wf.history_dock_children_read == 0
                assert not any(h in env.wf.reads for h in ("[ap:OLDSESSION]", "[ap:FROZENCHILD]"))
                assert len(env.wf.writes) == before
                measured[count, name] = env.wf.nodes_read, env.wf.note_bytes_read
                if name == "startup":
                    assert env.wf.note_bytes_read < 32 * 1024
                    assert {"program", "root", "state", "policy", "registry", "root_children"} <= set(result)
                    assert result["state"]["version"] == 1 and result["state"]["history_dock_ap"] == HISTORY
                if name == "scope inventory":
                    assert OLD in {r.get("ap_id") or r["id"] for r in result["nodes"]}
            env.store.close()
        for name in ("startup", "handoff plan", "step plan", "scope inventory"):
            assert measured[20, name] == measured[2000, name], (name, measured)

    @pytest.mark.parametrize("shape,assignment,policy,status,permitted", [
        ({}, {"scope": "[ap:PAST]"}, {}, "owed", False),
        ({}, {"scope": "[ap:PAST]", "role": "CONSOLIDATOR"}, {}, "owed", True),
        ({"advanced": True}, {"scope": "[ap:LATER]"}, {}, "history_invalid", False),
        ({"pending": True}, {"scope": "[ap:PAST]"}, {}, "pending PREFIX", False),
        ({"pending": True, "running": True}, {"scope": "[ap:PAST]", "role": "IMPLEMENTER"},
         {"running_prefix": "on"}, "pending PREFIX", True),
        ({"pending": True, "running": True}, {"scope": "[ap:PAST]", "role": "CONSOLIDATOR", "kind": "FINAL"},
         {"running_prefix": "on"}, "pending PREFIX", False),
        ({"advanced": True}, {"scope": "[ap:LATER]"},
         {"independence": {"source": "[ap:BRIEF]", "predecessors": [], "symbol_note": "[ap:SYMBOLS]"}},
         "history_invalid", False),
    ])
    def test_derive_inputs_golden_fixture_parity(self, tmp_path, monkeypatch, shape, assignment, policy,
                                               status, permitted):
        env = _world(tmp_path, monkeypatch)
        # This is the existing pure golden builder, not its obsolete Runtime.inventory
        # adapter. The pinned status/permitted assertions above are independent oracles.
        from test_conductor_bookkeeping_history import barrier_tree
        full = barrier_tree(**shape)
        with env.store.write("prog") as tx:
            tx.execute("UPDATE prog_conductor_items SET item_key=?, payload_json=? WHERE item_kind='scope_entry'",
                       (assignment["scope"], json.dumps({"handle": assignment["scope"]})))
        env.wf.rows.clear()
        for row in full["nodes"]:
            identifier = row["id"]
            parent = row.get("parent_id", row.get("parent"))
            env.wf.put(identifier, row["name"], parent, row.get("note") or "",
                       completed=row.get("completed", False))
        env.wf.put(HISTORY, "📁 Conductor history · [ap:PROG] #wfy-ns--local #pinned", P)
        for i in range(2000):
            env.wf.put(f"[ap:GOLDENHIST{i}]", f"Conductor run · Historic operation {i} #frozen", HISTORY,
                       "A retained operation receipt. " + "x" * 2200)
        full["nodes"] += [copy.deepcopy(r) for h, r in env.wf.rows.items()
                          if h == HISTORY or env.wf.below(h, HISTORY)]
        expected = env.cb.derive_inputs(full, assignment, policy)
        assert expected["history_status"] == status and expected["permitted"] is permitted
        env.wf.reset_counts()
        requested = (assignment["scope"], "[ap:PAST]") if shape.get("advanced") else (assignment["scope"],)
        scoped = asyncio.run(env.runtime.scope_inventory(
            P, scope_handles=requested, exclude_docks=(HISTORY, ARCHIVE)))
        actual = env.cb.derive_inputs(scoped, assignment, policy)
        fields = ("inputs", "frontier", "history_status", "diagnostics", "permitted", "placement")
        assert json.dumps({k: actual.get(k) for k in fields}, sort_keys=True, ensure_ascii=False) == json.dumps(
            {k: expected.get(k) for k in fields}, sort_keys=True, ensure_ascii=False)
        assert env.wf.history_dock_children_read == 0

    @pytest.mark.parametrize("kind", ["step", "handoff"])
    @pytest.mark.parametrize("crash", [False, True])
    def test_phase0_to_4_saga_end_to_end(self, tmp_path, monkeypatch, kind, crash):
        env = _world(tmp_path, monkeypatch, history=False)
        _install_step(env)
        request = _request(env) if kind == "handoff" else None
        if crash:
            _crash_after_phase2(monkeypatch, env, kind)
            with pytest.raises(SimulatedCrash):
                _execute(env, kind, request)
            row = _one(env.store, "prog_operation_journals")
            assert row["phase2_committed_at"] is not None and row["phase2_state_version"] > 1
            assert row["outcome"] == "in_progress" and row["finished_at"] is None
            assert (Path(row["journal_dir"]) / "input.json").is_file()
            if row["receipt_ap"]:
                assert "#frozen" not in env.wf.rows[row["receipt_ap"]]["tags"]
        result = _execute(env, kind, request)
        assert result["outcome"] == "completed", result
        row = _one(env.store, "prog_operation_journals")
        assert row["outcome"] == "completed" and row["finished_at"] is not None
        state = _one(env.store, "prog_conductor_state")
        assert row["phase2_state_version"] == state["version"] > 1
        history = state["history_dock_ap"]
        assert history and env.wf.rows[history]["parent_id"] == P
        assert "#pinned" in env.wf.rows[history]["tags"]
        assert len([w for w in env.wf.writes if w[1] == "dock.create"]) == 1
        pins = [w for w in env.wf.writes if w[1] == "pin"]
        assert pins and pins[0][2]["reason"] == HISTORY_REASON
        captures = [w for w in env.wf.writes if w[1] == "point.capture"]
        assert captures and all(w[2]["parent_handle"] == history for w in captures
                                if w[2]["name"].startswith(("Conductor log ·", "Conductor Report ·", "Conductor run ·")))
        receipt = row["receipt_ap"]
        assert receipt and env.wf.rows[receipt]["parent_id"] == history
        assert "#frozen" in env.wf.rows[receipt]["tags"]
        before, writes = _snapshot(env.store), len(env.wf.writes)
        again = _execute(env, kind, request)
        assert again["produce"] == result["produce"]
        assert len(env.wf.writes) == writes and _snapshot(env.store) == before

    def test_ab_crash_recovery_interleave_and_monotonic_mirror(self, tmp_path, monkeypatch):
        env = _world(tmp_path, monkeypatch)
        request_a = _request(env, "A", number=3, next_step="A next step.")
        _crash_after_phase2(monkeypatch, env, "handoff")
        with pytest.raises(SimulatedCrash):
            _execute(env, "handoff", request_a)
        assert _journal_rows(env)["A"]["phase2_state_version"] == 2
        # The replacement binding is a real W4-A bind, not a second registry.
        _bind(env.store, 4)
        request_b = _request(env, "B", number=4, next_step="B current state wins.")
        result_b = _execute(env, "handoff", request_b)
        assert result_b["outcome"] == "completed", result_b
        current = _one(env.store, "prog_conductor_state")
        assert current["version"] == 3 and current["next_step"] == "B current state wins."
        assert _decode(env.wf.rows[STATE]["note"])["version"] == 3
        report_b = result_b["produce"]["report"]
        from engine.seats import tenures
        tenure_b_before = tenures.get(env.store, f"program:{P}", "conductor", 4)
        result_a = _execute(env, "handoff", request_a)
        assert result_a["outcome"] == "completed", result_a
        final = _one(env.store, "prog_conductor_state")
        assert final["version"] == 3 and final["next_step"] == "B current state wins."
        mirror = _decode(env.wf.rows[STATE]["note"])
        assert mirror["version"] == 3 and mirror["next_step"] == "B current state wins."
        assert final["last_rendered_sha256"] == _sha(env.wf.rows[STATE]["note"])
        a = tenures.get(env.store, f"program:{P}", "conductor", 3)
        bb = tenures.get(env.store, f"program:{P}", "conductor", 4)
        assert a.report_ap == result_a["produce"]["report"] and bb.report_ap == report_b
        assert bb.version == tenure_b_before.version
        names = Counter(r["name"].split(" #", 1)[0] for r in env.wf.rows.values())
        assert all(count == 1 for name, count in names.items() if "Conductor Report ·" in name)
        journals = _journal_rows(env)
        assert journals["A"]["phase2_state_version"] == 2 and journals["B"]["phase2_state_version"] == 3
        assert journals["A"]["outcome"] == journals["B"]["outcome"] == "completed"

    def test_report_continuation_and_cas_set_report(self, tmp_path, monkeypatch):
        env = _world(tmp_path, monkeypatch)
        from engine.seats import tenures
        _required(tenures, "set_report")
        existing = "[ap:EXISTINGREPORT]"
        env.wf.put(existing, "Conductor Report · 003 #prog-report", HISTORY, _fenced({
            "conductor_report": {"schema_version": 1, "program": P, "session_number": 3,
                                 "summary": "The existing Report.", "occasion": "handoff"},
        }))
        tenure = tenures.get(env.store, f"program:{P}", "conductor", 3)
        tenures.set_report(env.store, f"program:{P}", "conductor", 3, existing,
                           expected_version=tenure.version)
        original, calls = tenures.set_report, []

        def spy(*args, **kwargs):
            calls.append((args, kwargs))
            return original(*args, **kwargs)

        monkeypatch.setattr(tenures, "set_report", spy)
        result = _execute(env, "handoff", _request(env))
        assert result["outcome"] == "completed" and result["produce"]["report"] == existing
        assert not any(w[1] == "point.capture" and w[2]["name"].startswith("Conductor Report · 003")
                       for w in env.wf.writes)
        assert tenures.get(env.store, f"program:{P}", "conductor", 3).report_ap == existing
        # A fresh Report must take the real CAS seam, including the observed version.
        result = _execute(env, "handoff", _request(env, "Next handoff", number=4))
        assert result["outcome"] == "completed", result
        assert any(args[1:4] == (f"program:{P}", "conductor", 4) and kwargs.get("expected_version") is not None
                   for args, kwargs in calls)
        latest = tenures.get(env.store, f"program:{P}", "conductor", 4)
        with pytest.raises(tenures.TenureConflict):
            original(env.store, f"program:{P}", "conductor", 4, "[ap:WRONGREPORT]",
                     expected_version=latest.version - 1)
        assert tenures.get(env.store, f"program:{P}", "conductor", 4).report_ap == result["produce"]["report"]

    def test_logs_reports_receipts_under_history_dock_and_bounded_mirror(self, tmp_path, monkeypatch):
        env = _world(tmp_path, monkeypatch)
        root_before = {h for h, r in env.wf.rows.items() if r.get("parent_id") == P}
        state_children = {h for h, r in env.wf.rows.items() if r.get("parent_id") == STATE}
        for number in (3, 4, 5):
            result = _execute(env, "handoff", _request(
                env, f"Handoff {number}", number=number,
                next_step="Preserve the durable next step. 漢字 " * 800))
            assert result["outcome"] == "completed", result
            for kind in ("log", "report", "receipt"):
                row = env.wf.rows[result["produce"][kind]]
                assert row["parent_id"] == HISTORY
                if kind == "receipt":
                    assert len(row["note"].encode("utf-8")) <= 2048
                    assert "## Submitted input" not in row["note"]
                    assert "## Submitted classifications" not in row["note"]
                    receipt = _decode(row["note"], "conductor_run")
                    assert {"identity", "operation_id", "kind", "outcome", "input_sha256", "input_bytes",
                            "phase2_state_version", "produced_handles", "journal_path"} <= set(receipt)
                    assert receipt["phase2_state_version"] == number - 1
                    assert receipt["produced_handles"]["history_dock"] == HISTORY
            assert len(env.wf.rows[STATE]["note"].encode("utf-8")) <= 8192
            assert _decode(env.wf.rows[STATE]["note"])["version"] == number - 1
        assert {h for h, r in env.wf.rows.items() if r.get("parent_id") == P} == root_before
        assert {h for h, r in env.wf.rows.items() if r.get("parent_id") == STATE} == state_children
        assert "#pinned" in env.wf.rows[HISTORY]["tags"]

    def test_mirror_drift_detected_on_stray_direct_mcp_edit(self, tmp_path, monkeypatch):
        env = _world(tmp_path, monkeypatch)
        value = _decode(env.wf.rows[STATE]["note"])
        value["next_step"] = "Never ingest these stray YAML words."
        asyncio.run(env.wf.call("node", "edit", {"node_handle": STATE, "note": _fenced({"conductor_state": value})}))
        drift = env.b.Bookkeeping.check_mirror_drift(env.store, P, env.wf.rows[STATE]["note"])
        assert drift["drifted"] and drift["code"] == "mirror_drift_detected"
        _install_step(env, next_step="The SQLite-backed operation wins.")
        result = _execute(env, "step")
        assert result["outcome"] == "completed", result
        row = _one(env.store, "prog_operation_journals")
        assert "mirror_drift_detected" in row["summary_json"]
        assert "mirror_drift_detected" in env.wf.rows[result["produce"]["receipt"]]["note"]
        assert _one(env.store, "prog_conductor_state")["next_step"] == "The SQLite-backed operation wins."
        assert _decode(env.wf.rows[STATE]["note"])["next_step"] == "The SQLite-backed operation wins."

    def test_still_running_outcome_maps_to_in_progress(self, tmp_path, monkeypatch):
        env = _world(tmp_path, monkeypatch)
        _install_step(env, start=True)
        env.runtime.wait_code = 2
        result = _execute(env, "step")
        assert result["outcome"] == "still running", result
        row = _one(env.store, "prog_operation_journals")
        assert row["outcome"] == "in_progress" and row["finished_at"] is None
        assert json.loads(row["summary_json"])["outcome"] == "still running"
        receipt = result["produce"]["receipt"]
        assert "#frozen" not in env.wf.rows[receipt]["tags"]
        env.bk.prune_journals_step(NOW + 200 * DAY)
        assert _one(env.store, "prog_operation_journals")["journal_key"] == row["journal_key"]


def _assert_migration_pending_call(call, b):
    """The contract permits propagation of the typed exception or an exit-75 receipt."""
    try:
        result = call()
    except b.ProgNotMigrated as error:
        assert "bookkeeping_migration_pending" in str(error)
        return
    text = json.dumps(result, default=str)
    assert "bookkeeping_migration_pending" in text and re.search(r"\b75\b", text), result
    assert '"outcome": "unknown"' not in text, result


class TestP5Callers:
    def test_startup_and_switchboard_light_context_and_exit_75(self, tmp_path, monkeypatch):
        env = _world(tmp_path, monkeypatch, history_count=2000)
        light = _required(env.cb, "_light_context")
        assert light is not None
        import conductor_loads
        import oc_seal
        from engine.switchboard import Switchboard, actions
        from engine.switchboard import conductor_forks as forks, return_lanes as lanes

        async def retired_context(*args, **kwargs):
            raise AssertionError("A migrated caller used the retired whole-tree context.")

        monkeypatch.setattr(env.cb, "_context", retired_context)
        monkeypatch.setattr(env.cb, "BookkeepingRuntime", lambda wf: env.runtime)
        monkeypatch.setattr(oc_seal, "SealClient", lambda: env.wf)
        monkeypatch.setattr(lanes, "POLICY_READER", None)
        monkeypatch.setattr(forks, "STATE_READER", None)
        board = Switchboard(env.store)
        lane = forks.ForkLane(board)
        reads = (
            lambda: asyncio.run(conductor_loads.program_pointers(P, env.wf)),
            lambda: lanes._policy_map(P),
            lambda: lane._state(P),
        )
        for read in reads:
            env.wf.reset_counts()
            result = read()
            assert result is not None
            assert env.wf.history_dock_children_read == 0 and env.wf.note_bytes_read < 32 * 1024
        assert not any("ConductorState" in str(row.get("name")) for row in env.wf.rows.values()
                       if row["id"] in env.wf.reads and row["id"] != STATE)

        # The actual Switchboard entry points must encounter the real SQLite gate;
        # no mocked execute_step exception and no replacement YAML reader is used.
        with env.store.write("prog") as tx:
            tx.execute("DELETE FROM prog_bookkeeping_meta WHERE key='migrated_at'")
        env.wf.calls.clear()
        before, changes = _snapshot(env.store), env.store.db.total_changes
        _assert_migration_pending_call(lambda: lanes._invoke_operation(env.store, PAGE, {}), env.b)
        assert env.wf.calls == [] and _snapshot(env.store) == before
        assert env.store.db.total_changes == changes
        row = actions.intend(env.store, forks.KIND, event=None, rule="w4d-gate", program=P,
                             evidence={"page": PAGE, "phase": "execute", "executions": 0, "returns": []}, now=NOW)
        assert row is not None
        before, changes = _snapshot(env.store, all_tables=True), env.store.db.total_changes
        with env.store.once(row["key"]) as act:
            _assert_migration_pending_call(lambda: lane._phase_execute(row, act), env.b)
        assert env.wf.calls == [] and _snapshot(env.store, all_tables=True) == before
        assert env.store.db.total_changes == changes
        guards = importlib.import_module("test_engine_guards")
        assert guards.ALLOWED["switchboard"] == (
            "engine.store", "engine.door", "engine.seats", "engine.meta", "engine.switchboard")
        assert guards.engine_imports_beyond(SCRIPTS / "engine", "switchboard") == []

    def test_handoff_facts_pointer_only_under_512_bytes(self):
        _b()
        import conductor_handoff_facts as facts
        slim = {
            "schema_version": 1, "program": P,
            "state": {"handle": STATE, "version": 12, "updated": _iso()},
            "predecessor": {"number": 3, "session_id": "cc-conductor"}, "successor_number": 4,
        }
        legacy = {
            **slim, "next_step": "The long legacy next step. 漢字 " * 500,
            "active_scopes": [f"[ap:SCOPE{i}]" for i in range(50)],
            "unresolved": [{"socket": f"[ap:SOCKET{i}]", "session_id": f"cc-worker-{i}", "status": "running"}
                           for i in range(60)],
            "return_observations": {"path": "/fixture/PROG/returns.jsonl", "carried_ids": ["a" * 64] * 20},
            "unreviewed_arrivals": [f"Arrival {i}" for i in range(50)],
        }
        for payload in (slim, legacy):
            parsed = facts.parse_handoff_facts(json.dumps(payload, ensure_ascii=False))
            block = facts.render_handoff_facts(parsed)
            assert len(block.encode("utf-8")) <= 512
            assert block.startswith("Handoff facts\nRead state live; this is not a reading set.\n")
            assert f'oc.sh room program "{P}" --baton' in block
            assert f"state: {STATE} · version 12" in block
            assert all(s not in block for s in (
                "next step:", "active scopes:", "unresolved rows:", "carried:", "unreviewed arrivals:"))
            assert not re.search(r"\b[0-9a-f]{64}\b", block)
        assert facts.attach_handoff_facts("The unchanged ignition.", None) == "The unchanged ignition."

    @pytest.mark.parametrize("migrated", [False, True])
    def test_oc_launch_retarget_handoff_never_blocks_launch(self, tmp_path, monkeypatch, capsys, migrated):
        env = _world(tmp_path, monkeypatch, migrated=migrated)
        from engine.seats import Seats, tenures
        import oc_common
        import oc_launch
        import oc_allocator_queue
        from engine.switchboard import digest

        _bind(env.store, 4, session="ses_dead4")
        tenures.end(env.store, Seats(env.store).roles, scope=f"program:{P}", role="conductor",
                    expect=4, ending="ended", now=NOW + 5)
        # Launch still numbers successors from the root registry, not the tenure rows.
        interface = _decode(env.wf.rows[P]["note"], "program_interface")
        interface["sessions_archive_version"] = 1
        interface["sessions"] = [
            {"number": 3, "opencode_session_id": "cc-conductor", "state": "stopped"},
            {"number": 4, "opencode_session_id": "ses_dead4", "state": "stopped"},
        ]
        env.wf.rows[P]["note"] = _fenced({"program_interface": interface})
        env.wf.rows[ARCHIVE]["note"] = _fenced({
            "conductor_sessions_archive": {"schema_version": 1, "program": P, "sessions": []},
        })
        with env.store.write("prog") as tx:
            tx.execute("UPDATE prog_conductor_state SET handoff_active=1, handoff_successor_n=4, "
                       "handoff_reason='An undelivered baton.' WHERE program=?", (P,))
        env.wf.put("[ap:AUTH]", "The Manager's authority", P, "Launch the next Conductor.")
        created, retargeted = [], []
        original = env.b.Bookkeeping.retarget_handoff

        def retarget(self, program, *, successor_n, **kwargs):
            retargeted.append((program, successor_n))
            return original(self, program, successor_n=successor_n, **kwargs)

        def create(**kwargs):
            row = {"id": "ses_successor5", **kwargs}
            created.append(row)
            return 200, row

        def request(method, path, *args, **kwargs):
            assert method == "GET" and path.endswith("/ses_successor5")
            return 200, created[-1]

        async def allocator_event(*args, **kwargs):
            return None

        monkeypatch.setattr(env.b.Bookkeeping, "retarget_handoff", retarget)
        monkeypatch.setattr(oc_launch, "Workflowy", lambda: env.wf)
        monkeypatch.setattr(oc_common, "Workflowy", lambda: env.wf)
        monkeypatch.setattr(oc_common, "WorkflowyHTTP", lambda: env.wf)
        monkeypatch.setattr(oc_launch, "oc_sessions", lambda: [])
        monkeypatch.setattr(oc_common, "oc_sessions", lambda **kwargs: [])
        monkeypatch.setattr(oc_launch, "oc_status", lambda: (True, {}))
        monkeypatch.setattr(oc_launch, "oc_create_session", create)
        monkeypatch.setattr(oc_launch, "oc_request", request)
        monkeypatch.setattr(oc_launch, "oc_prompt", lambda *args, **kwargs: (200, {"id": "msg_ignition"}))
        monkeypatch.setattr(oc_launch, "confirm_prompt", lambda *args: ("delivered", "The ignition was accepted."))
        monkeypatch.setattr(oc_launch, "claude_records", lambda *args, **kwargs: (None, {}, None))
        monkeypatch.setattr(oc_launch, "agy_records", lambda *args, **kwargs: (None, {}, None))
        monkeypatch.setattr(oc_launch, "resume_card", lambda *args, **kwargs: None)
        monkeypatch.setattr(oc_launch, "seed_allocator_policy", lambda *args, **kwargs: None)
        monkeypatch.setattr(oc_allocator_queue, "event", allocator_event)
        monkeypatch.setattr(digest, "attach", lambda target, text, **kwargs: (text, lambda *args, **kw: None))
        args = SimpleNamespace(
            program=P, seeded=False, resume=True, brief=[], authority="[ap:AUTH]",
            model="openai/gpt-6.1-sol", variant="high", self_resume=False, target=None,
            quick=False, human_present=False, name=None, force=False, dry_run=False,
            purpose=None, owed=None, handoff_facts_file=None, json=True,
        )
        assert asyncio.run(oc_launch.run(args)) == 0
        capsys.readouterr()
        assert len(created) == 1 and retargeted == [(P, 5)]
        current = tenures.get(env.store, f"program:{P}", "conductor", 5)
        assert current.session == "ses_successor5"
        state = _one(env.store, "prog_conductor_state")
        assert state["handoff_active"] == 1 and state["next_step"] == "Collect the worker."
        assert state["handoff_successor_n"] == (5 if migrated else 4)
        assert not any(w[1] == "edit" and w[2].get("node_handle") == STATE for w in env.wf.writes)


ARCHIVE_NOW = 1_795_600_000.0
ARCHIVE_STAMP = datetime(2026, 11, 20, 12, tzinfo=timezone.utc).timestamp()
ARCHIVE_DAYS = ["2026-11-21", "2026-11-23", "2026-11-24"]


def _archive_facts(frozen, *, pinned=(HISTORY,)):
    return {
        "freeze": {
            "readable": True, "problems": [],
            "status": {"success": True, "register": {"readable": True, "malformed": 0},
                       "settings": {"freeze_tag": "frozen", "pin_tag": "pinned"},
                       "enclosing_frozen_roots": []},
            "roots": [
                {"root": h, "handle": h, "status": "frozen", "registered": True, "marked": True,
                 "contested": False, "frozen_at": "2026-11-20T12:00:00Z", "basis": "write_once", "by": "fixture"}
                for h in frozen
            ],
            "pins": [{"node": h} for h in pinned], "release": None,
            "work": {"days": ARCHIVE_DAYS, "counted": 3, "excluded": {}, "lines": 3,
                     "last": None, "last_unknown": None, "untimed": 0},
            "settings": {"window_work_days": 2, "day_zone": "America/New_York",
                         "release_grace_days": 2, "idle_release_after_days": 0},
        },
        "unavailable": None, "live": {"readable": True, "sessions": [], "notes": []},
        "sockets": {"ids": {}, "unresolved": []}, "verified": {h: "equal" for h in frozen},
        "verify_problem": None,
    }


def _archive_rows(wf, *, report_frozen=True, legacy=False, dock_frozen=False):
    from oc_archive_inventory import inventory_row
    wf.put(HISTORY, "📁 Conductor history · [ap:PROG] #wfy-ns--local #pinned" +
           (" #frozen" if dock_frozen else ""), P, "Always writable.")
    wf.put("[ap:ARCHIVELOG]", "Conductor log · One operation #frozen", HISTORY, "An immutable log.")
    wf.put("[ap:ARCHIVEREPORT]", "Conductor Report · 003 #prog-report" +
           (" #frozen" if report_frozen else ""), HISTORY, _fenced({
               "conductor_report": {"schema_version": 1, "program": P, "session_number": 3,
                                    "occasion": "handoff", "summary": "The current Report."},
           }))
    wf.put("[ap:ARCHIVERUN]", "Conductor run · One operation #frozen", HISTORY, "An immutable receipt.")
    handles = [P, HISTORY, "[ap:ARCHIVELOG]", "[ap:ARCHIVEREPORT]", "[ap:ARCHIVERUN]"]
    if legacy:
        wf.put("[ap:LEGACYRUN]", "Conductor run · Pre-cutover operation #frozen", P,
               "Pre-cutover raw receipt.\n" + "x" * (7 * 1024 * 1024 + 300_000))
        handles.append("[ap:LEGACYRUN]")
    rows = []
    for order, handle in enumerate(handles):
        row = copy.deepcopy(wf.rows[handle])
        row.update(created_at=ARCHIVE_STAMP, modified_at=ARCHIVE_STAMP, order=order)
        rows.append(inventory_row(row, dock_tags=("wfy-ns",)))
    return rows[0], rows


class TestP6FreezeArchiveView:
    def test_pinned_history_dock_connective_and_archive_cut_descent(self, tmp_path, monkeypatch):
        env = _world(tmp_path, monkeypatch)
        import oc_archive_inventory as inventory
        import oc_archive_cut as cut
        import oc_freeze as freeze
        import oc_freeze_sweep as sweep
        _required(inventory, "is_conductor_history")
        root, rows = _archive_rows(env.wf, report_frozen=False)
        dock = next(r for r in rows if r["id"] == HISTORY)
        assert inventory.is_conductor_history(dock, P)
        assert inventory.CONDUCTOR_HISTORY == "📁 Conductor history"
        assert not inventory.is_conductor_history({**dock, "parent_id": UNIT}, P)
        assert not inventory.is_conductor_history(None, P)
        for name in ("📁 Conductor history ·", "📁 Conductor history elsewhere", "A Conductor history page"):
            other = inventory.inventory_row({**dock, "name": f"{HISTORY} {name}", "title": name})
            assert not inventory.is_conductor_history(other, P)
        assert freeze.fixture_marks(dock, P) == [("placement_fixture", "connective")]
        assert freeze.control_records(rows, P)[HISTORY] == "connective"
        assert asyncio.run(freeze.placement(env.wf, HISTORY)) == "Conductor history"
        refusal = asyncio.run(freeze.freeze(env.wf, HISTORY, basis="write_once"))
        assert not refusal["detail"]["frozen"] and refusal["detail"]["refused"]
        assert "#frozen" not in env.wf.rows[HISTORY]["tags"]
        facts = _archive_facts([])["freeze"]

        async def program_facts(*args, **kwargs):
            return copy.deepcopy(facts)

        monkeypatch.setattr(freeze, "program_facts", program_facts)
        monkeypatch.setattr(freeze, "live_sessions", lambda *args, **kwargs:
                            {"readable": True, "sessions": [], "notes": []})
        data = asyncio.run(sweep.sweep(
            env.wf, P, apply=True, now=ARCHIVE_NOW, inventory=(root, rows)))
        reports = [m for m in data["matches"] if m["row"]["id"] == "[ap:ARCHIVEREPORT]"]
        assert len(reports) == 1 and reports[0]["kind"] == "conductor_report" and reports[0]["gate"] is None
        sent = [p["handles"] for _, verb, p, _ in env.wf.writes if verb == "freeze"]
        assert ["[ap:ARCHIVEREPORT]"] in sent
        assert "#frozen" not in env.wf.rows[HISTORY]["tags"]
        # The real sweep gate holds the Dock as a control record and as a pin;
        # a parent pin must not hold its Report's own subtree.
        dock_match = {"row": dock, "kind": "placement_fixture", "members": {HISTORY},
                      "last": ARCHIVE_STAMP, "needs": 2}
        common = dict(rows=rows, root_id=P, pinned={HISTORY}, frozen=set(),
                      live={"readable": True}, sockets={"ids": {}, "unresolved": []},
                      facts=facts, zone="America/New_York", now=ARCHIVE_NOW)
        assert sweep.gate(dock_match, control={HISTORY: "connective"}, **common) == "control record"
        assert sweep.gate(dock_match, control={}, **common) == "pin"
        root, rows = _archive_rows(env.wf)
        before = copy.deepcopy(rows)
        plan = cut.plan_cut(root, rows, _archive_facts(
            ["[ap:ARCHIVELOG]", "[ap:ARCHIVEREPORT]", "[ap:ARCHIVERUN]"]), now=ARCHIVE_NOW)
        assert plan["holds"] == [] and plan["working"] == []
        assert {p["row"]["id"] for p in plan["program"]} == {
            "[ap:ARCHIVELOG]", "[ap:ARCHIVEREPORT]", "[ap:ARCHIVERUN]"}
        assert all(p["original_parent"] == HISTORY for p in plan["program"])
        assert HISTORY not in plan["candidates"] and rows == before

    def test_hand_typed_frozen_on_pinned_dock_stays_held(self, tmp_path, monkeypatch):
        env = _world(tmp_path, monkeypatch)
        import oc_archive_inventory as inventory
        import oc_archive_cut as cut
        _required(inventory, "is_conductor_history")
        root, rows = _archive_rows(env.wf, dock_frozen=True)
        plan = cut.plan_cut(root, rows, _archive_facts(
            ["[ap:ARCHIVELOG]", "[ap:ARCHIVEREPORT]", "[ap:ARCHIVERUN]"]), now=ARCHIVE_NOW)
        assert not plan["program"] and not plan["working"]
        held = next(p for p in plan["stays"] if p["row"]["id"] == HISTORY)
        assert {"not_registered", "pinned"} <= set(held["reason_codes"])
        assert held["original_parent"] == P

    def test_pre_cutover_frozen_root_receipts_and_dock_children_cut_cleanly(self, tmp_path, monkeypatch):
        env = _world(tmp_path, monkeypatch)
        import oc_archive_inventory as inventory
        import oc_archive_cut as cut
        _required(inventory, "is_conductor_history")
        root, rows = _archive_rows(env.wf, legacy=True)
        legacy_bytes = env.wf.rows["[ap:LEGACYRUN]"]["note"]
        ids = ["[ap:LEGACYRUN]", "[ap:ARCHIVELOG]", "[ap:ARCHIVEREPORT]", "[ap:ARCHIVERUN]"]
        # A-2 is exercised on the real pure planner, with no state mirror supplied.
        env.wf.calls.clear()
        plan = cut.plan_cut(root, rows, _archive_facts(ids), now=ARCHIVE_NOW)
        moved = {p["row"]["id"]: p for p in plan["program"]}
        assert set(moved) == set(ids) and not plan["holds"]
        assert moved["[ap:LEGACYRUN]"]["original_parent"] == P
        assert all(moved[h]["original_parent"] == HISTORY for h in ids if h != "[ap:LEGACYRUN]")
        assert env.wf.rows["[ap:LEGACYRUN]"]["note"] == legacy_bytes and env.wf.calls == []

    def test_oc_view_program_records_and_registry_history_dock(self, tmp_path, monkeypatch):
        env = _world(tmp_path, monkeypatch, migrated=False)
        import oc_registry
        import oc_view
        history_dock_handle = _required(oc_registry, "history_dock_handle")
        assert history_dock_handle(P, room=env.room) is None
        _mark(env.store)
        assert history_dock_handle(P, room=env.room) == HISTORY
        note = _fenced({"program_interface": {"schema_version": 1, "sessions": [], "seal": None}})
        expected = "records: SkyView none · Briefs none · StageConfiguration none · seal none"
        assert oc_view.program_records(note) == expected
        assert oc_view.program_records(note, history_dock=None, latest_report=None) == expected
        projected = oc_view.program_records(note, history_dock=HISTORY, latest_report="[ap:REPORT]")
        assert projected.startswith(expected) and f"history {HISTORY}" in projected
        assert "report [ap:REPORT]" in projected


W4D_GUARDS = (
    "test_w4d_no_uncapped_program_scry_in_bookkeeping_or_startup",
    "test_w4d_no_root_parent_conductor_log_or_report_capture",
    "test_w4d_no_raw_submitted_input_or_classifications_receipt_dump",
    "test_w4d_prog_bookkeeping_zero_json_extract_and_owners_prog",
    "test_w4d_no_keeper_disk_io_in_bookkeeping_retention",
    "test_w4d_handoff_facts_pointer_only_and_no_duplicate_baton_columns",
)


def _keeper(env, monkeypatch):
    from engine.keeper import Keeper
    keeper = Keeper(env.store, boot_at=None, clock=lambda: NOW, world={"meta": {"feeds": {}}})
    # Other modules' ingestion, native admission, and control are not under test.
    # The actual housekeeping scheduler, retention functions, Store, and heartbeat
    # remain untouched.
    monkeypatch.setattr(keeper, "_table", lambda: None)
    monkeypatch.setattr(keeper, "_settle", lambda now: [])
    monkeypatch.setattr(keeper.meta, "step", lambda now: {})
    monkeypatch.setattr(keeper.meta, "admit_holds", lambda now: {})
    monkeypatch.setattr(keeper, "_close_pass", lambda now: {})
    monkeypatch.setattr(keeper.switchboard, "step", lambda *args, **kwargs: {})
    monkeypatch.setattr(keeper, "_is_ready", lambda now: False)
    monkeypatch.setattr(keeper.seats, "step", lambda *args, **kwargs: {})
    expected = {"prog:bookkeeping_items", "prog:bookkeeping_journals"}
    slots = [slot for slot in keeper._hk_slots if slot.name in expected]
    assert {slot.name for slot in slots} == expected
    keeper._hk_slots, keeper._hk_cursor = slots, 0
    return keeper


def _insert_into_function(path, name, statement):
    text = path.read_text(encoding="utf-8")
    tree = ast.parse(text)
    target = next(n for n in ast.walk(tree) if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)) and n.name == name)
    first = target.body[0]
    lines = text.splitlines(keepends=True)
    indentation = " " * first.col_offset
    lines.insert(first.lineno - 1, "".join(indentation + line + "\n" for line in statement.splitlines()))
    path.write_text("".join(lines), encoding="utf-8")


def _guard_probe(root, name):
    result = subprocess.run(
        [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", "--tb=short",
         str(root / "scripts" / "test_engine_guards.py") + "::" + name],
        cwd=root, env={**os.environ, "PYTHONPATH": str(root / "scripts"), "PYTHONDONTWRITEBYTECODE": "1"},
        text=True, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=120,
    )
    assert "ERROR collecting" not in result.stdout and "ImportError" not in result.stdout, result.stdout
    assert "skipped" not in result.stdout.lower(), result.stdout
    return result


class TestP7Join:
    def test_prog_ensure_seal_hook_and_keeper_sqlite_only_slots(self, tmp_path, monkeypatch):
        b = _b()
        prog = _module("engine.prog")
        with Store.memory() as fresh:
            prog.ensure(fresh)
            names = {r["name"] for r in fresh.read("SELECT name FROM sqlite_master WHERE type='table'")}
            assert set(TABLES) | {"prog_records", "prog_meta"} <= names
            assert fresh.read("SELECT 1 FROM engine_schema WHERE name='prog.bookkeeping'")
        env = _world(tmp_path / "seal", monkeypatch)
        with env.store.write("prog") as tx:
            tx.execute("UPDATE prog_conductor_state SET handoff_active=1 WHERE program=?", (P,))
        original, authorities = env.store.write, []

        @contextmanager
        def observe(module):
            authorities.append(module)
            with original(module) as tx:
                yield tx

        monkeypatch.setattr(env.store, "write", observe)
        observed_hook = []

        def fault_after_default_hook(tx, program, ts):
            observed_hook.append((program, ts))
            assert tx.execute("SELECT handoff_active FROM prog_conductor_state WHERE program=?", (P,)).fetchone()[0] == 0
            assert tx.execute("SELECT COUNT(*) FROM prog_conductor_items WHERE status='open'").fetchone()[0] == 0
            raise RuntimeError("Injected failure after the default bookkeeping seal hook.")

        before = _snapshot(env.store, all_tables=True)
        records = prog.ProgRecords(env.store)
        with pytest.raises(RuntimeError, match="Injected failure"):
            records.seal(P, now=NOW, by="dan", on_seal=(fault_after_default_hook,))
        assert observed_hook == [(P, NOW)]
        assert _snapshot(env.store, all_tables=True) == before
        assert ("prog", "seats", "msg", "dk") in authorities
        records.seal(P, now=NOW, by="dan")
        assert _one(env.store, "prog_conductor_state")["handoff_active"] == 0
        assert not env.store.read("SELECT 1 FROM prog_conductor_items WHERE status='open'")
        assert {r["status"] for r in env.store.read("SELECT * FROM prog_conductor_items")} == {"retired"}

        pending = _world(tmp_path / "pending", monkeypatch, migrated=False)
        keeper = _keeper(pending, monkeypatch)
        before, changes = _snapshot(pending.store), pending.store.db.total_changes
        for slot in keeper._hk_slots:
            result = slot.run(NOW)
            assert not result["errors"] and not result["did"] and not slot.active
        assert _snapshot(pending.store) == before and pending.store.db.total_changes == changes
        assert not b.Bookkeeping.is_migrated(pending.store)

    @pytest.mark.exclusive
    def test_keeper_pass_under_5ms_with_slow_disk_injection(self, tmp_path, monkeypatch, record_property):
        env = _world(tmp_path, monkeypatch)
        _item(env.store, "An overdue settled item", status="settled", age=100)
        key = _record(env.bk, "An overdue terminal journal", outcome="completed", age=40, directory=env.base)
        journal_dir = Path(_one(env.store, "prog_operation_journals")["journal_dir"])
        keeper = _keeper(env, monkeypatch)
        disk_calls, children, elapsed = [], [], []
        real_flock, real_rmtree = fcntl.flock, shutil.rmtree

        def slow_flock(*args, **kwargs):
            disk_calls.append("flock")
            time.sleep(2.0)
            return real_flock(*args, **kwargs)

        def slow_rmtree(*args, **kwargs):
            disk_calls.append("rmtree")
            time.sleep(2.0)
            return real_rmtree(*args, **kwargs)

        class DetachedChild:
            pid = os.getpid()
            returncode = None

            def poll(self):
                return None

            def wait(self, *args, **kwargs):
                raise AssertionError("Keeper waited for its detached reclaim child.")

        def spawn(command, **kwargs):
            children.append((list(command), kwargs))
            return DetachedChild()

        monkeypatch.setattr(fcntl, "flock", slow_flock)
        monkeypatch.setattr(shutil, "rmtree", slow_rmtree)
        import engine.keeper as keeper_module
        monkeypatch.setattr(keeper_module.subprocess, "Popen", spawn)
        for _ in range(3):
            start = time.perf_counter()
            report = keeper.run_pass(NOW)
            elapsed.append(time.perf_counter() - start)
            assert not report["errors"], report
        record_property("bookkeeping_pass_seconds", json.dumps(elapsed))
        record_property("bookkeeping_target_seconds", 0.005)
        assert max(elapsed) < 0.050, elapsed
        assert disk_calls == [], disk_calls
        assert not env.store.read("SELECT 1 FROM prog_conductor_items WHERE item_key='An overdue settled item'")
        assert _one(env.store, "prog_bookkeeping_reclaim")["journal_key"] == key
        assert journal_dir.is_dir(), "Only the detached worker may delete journal directories."
        assert len(children) == 1
        command, kwargs = children[0]
        assert command[0] == "bash"
        assert command[2:] == ["room", "bookkeeping", "reclaim", "--limit", "32", "--budget-s", "10"]
        assert kwargs["start_new_session"] is True and kwargs["stdin"] == subprocess.DEVNULL
        assert kwargs["env"]["OC_ENGINE_DIR"] == str(env.path.parent)

    @pytest.mark.parametrize("guard,path,kind", [
        (W4D_GUARDS[0], "conductor_bookkeeping.py", "uncapped scry"),
        (W4D_GUARDS[1], "conductor_bookkeeping.py", "root capture"),
        (W4D_GUARDS[2], "conductor_bookkeeping.py", "raw receipt"),
        (W4D_GUARDS[3], "engine/prog/bookkeeping.py", "SQL JSON predicate"),
        (W4D_GUARDS[3], "engine/meta/feeds.py", "YAML authority"),
        (W4D_GUARDS[4], "engine/prog/bookkeeping.py", "inline disk deletion"),
        (W4D_GUARDS[5], "conductor_handoff_facts.py", "verbose handoff facts"),
        (W4D_GUARDS[5], "engine/prog/bookkeeping.py", "duplicate baton column"),
    ])
    def test_six_static_guards_reject_planted_violations(self, tmp_path_factory, guard, path, kind):
        guards = importlib.import_module("test_engine_guards")
        for name in W4D_GUARDS:
            _required(guards, name)
        assert guards.OWNERS["prog"] == "prog"
        # Use the prescribed guard tests as their real pytest entry points. No
        # scanner helper name or signature is invented for the P7 implementer.
        root = getattr(type(self), "_guard_copy", None)
        if root is None:
            root = tmp_path_factory.mktemp("w4d-guard-source")
            shutil.copytree(SCRIPTS, root / "scripts", ignore=shutil.ignore_patterns(
                "__pycache__", ".pytest_cache", ".venv*", "*.pyc", ".oc_config.json"))
            shutil.copytree(SCRIPTS.parent / "config", root / "config")
            type(self)._guard_copy = root
        clean = _guard_probe(root, guard)
        assert clean.returncode == 0, clean.stdout
        target = root / "scripts" / path
        original = target.read_text(encoding="utf-8")
        try:
            if kind == "uncapped scry":
                target.write_text(original + (
                    "\nasync def w4d_planted(runtime, program):\n"
                    "    return await runtime.wf.call('node', 'scry', "
                    "{'root_handle': program, 'size_limit': 0})\n"), encoding="utf-8")
            elif kind == "root capture":
                target.write_text(original + (
                    "\nasync def w4d_planted(journal, plan, runtime):\n"
                    "    return await capture_artifact(journal, 'planted log', runtime=runtime, "
                    "parent=plan['program'], title='Conductor log · Planted', content='A planted violation.')\n"
                ), encoding="utf-8")
            elif kind == "raw receipt":
                _insert_into_function(target, "_receipt_note", "return '## Submitted input\\nRaw submitted bytes.'")
            elif kind == "SQL JSON predicate":
                target.write_text(original + (
                    "\ndef w4d_planted(store):\n"
                    "    return store.read(\"SELECT json_extract(summary_json, '$.x') FROM prog_operation_journals\")\n"
                ), encoding="utf-8")
            elif kind == "YAML authority":
                target.write_text(original + (
                    "\nfrom conductor_bookkeeping import _record\n"
                    "def w4d_planted(note):\n"
                    "    return _record(note, 'conductor_state', required=True)\n"
                ), encoding="utf-8")
            elif kind == "inline disk deletion":
                _insert_into_function(target, "prune_items_step", "import shutil\nshutil.rmtree('/fixture/journal')")
            elif kind == "verbose handoff facts":
                _insert_into_function(target, "render_handoff_facts", "return 'unresolved rows:\\ncarried: raw hashes'")
            else:
                target.write_text(original + (
                    "\nW4D_PLANTED_SCHEMA = 'CREATE TABLE prog_conductor_state(last_operation_key TEXT)'\n"
                ), encoding="utf-8")
            ast.parse(target.read_text(encoding="utf-8"))
            bad = _guard_probe(root, guard)
            assert bad.returncode == 1 and "AssertionError" in bad.stdout, bad.stdout
            assert guard in bad.stdout and "ERROR" not in bad.stdout, bad.stdout
        finally:
            target.write_text(original, encoding="utf-8")
