"""Part C C08 and C09 carrier proofs. All stores and backups are private."""
from __future__ import annotations

from datetime import datetime, timezone
import io
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import tarfile

import pytest

from engine.operations import schema as operations_schema
from engine.state import schema
from engine.store import Store
from engine.supervision import schema as supervision_schema
from test_lifecycle_core import _message, _primary, _seed


BASE = "eb4f679db0b6c5330b2bb0065b784c43f244935b"
REPO = Path(__file__).resolve().parents[1]


def _v16(store):
    # The first sixteen steps must remain the genuine committed layout.
    old = subprocess.check_output(
        ["git", "show", f"{BASE}:scripts/engine/state/schema.py"], cwd=REPO, timeout=30,
    )
    current = (REPO / "scripts/engine/state/schema.py").read_bytes()
    boundary = b"\n\n# @beacon[\n#   id=engine.state.schema@ensure,"
    # Compare the original steps, allowing only their maintained beacon comment.
    old_steps = old[old.index(b"STATE_SCHEMA:"):old.index(boundary)]
    current_steps = current[current.index(b"STATE_SCHEMA:"):current.index(boundary)]
    assert current_steps.startswith(old_steps.rstrip())
    store.schema("state", schema.STATE_SCHEMA[:16], min_writer_version=16, min_reader_version=16)
    operations_schema.ensure(store)
    supervision_schema.ensure(store)


def _inventory(store):
    return [tuple(r) for r in store.read(
        "SELECT type, name, tbl_name, sql FROM sqlite_master "
        "WHERE NOT (type = 'table' AND name = 'sessions') ORDER BY type, name"
    )]


def _values_and_types(store, columns):
    names = ", ".join(f'"{c}"' for c in columns)
    types = ", ".join(f'typeof("{c}")' for c in columns)
    return [tuple(r) for r in store.read(f"SELECT {names}, {types} FROM sessions ORDER BY id")]


def test_c08_additive_migration_preserves_all_geometry_values_references_and_indexes():
    with Store.memory() as store:
        _v16(store)
        with store.write("state") as tx:
            _primary(tx)
            tx.execute("INSERT INTO programs(id, kind, lifecycle) VALUES ('[ap:PC001]', 'full', 'open')")
            for n in range(5000):
                _seed(tx, f"cc-history-{n:04d}", program="[ap:PC001]", live_state="stopped",
                      stop_act_generation=1, stop_kind=("partial", "waiting", "done")[n % 3],
                      stopped_at=20.25, stop_note=f"Retained covering note {n}.", covered_seq=n)
            mid = _message(tx, "migration:deadline", "role:inbox", kind="ring", wake="at:9999")
        with store.write("supervision") as tx:
            tx.execute("INSERT INTO session_supervision(session, deadline_n, deadline_id) VALUES (?, 1, ?)",
                       ("cc-history-0000", mid))
            tx.execute("INSERT INTO recovered_generations VALUES ('cc-history-0000', 2, 1)")
        with store.write("operations") as tx:
            tx.execute("INSERT INTO opencode_restart_requests(id, requested_by, requested_at, admission_state) "
                       "VALUES ('request', 'ses-primary', 30, 'waiting')")
            tx.execute("INSERT INTO standing_stand_downs VALUES ('role:inbox', 1, 30, 'ses-primary')")
            tx.execute("INSERT INTO program_waits VALUES ('[ap:PC001]', 30, 'ses-primary')")
            tx.execute("INSERT INTO delete_guard_mode VALUES (1, 'enforce', 1, 30, 'ses-primary')")
            tx.execute("INSERT INTO halt_recovery_sessions VALUES ('incident', 'cc-history-0000', 'ses-primary', 30)")
            tx.execute("INSERT INTO lifecycle_dispositions VALUES "
                       "('cc-history-0000', 1, 'kept', 'Retain this session.', 'ses-primary', 30)")
        geometry = [tuple(r) for r in store.read("PRAGMA table_xinfo(sessions)")]
        columns = [r[1] for r in geometry]
        assert len(columns) == 59
        before_programs_cols = [tuple(r) for r in store.read("PRAGMA table_xinfo(programs)")]
        inventory = _inventory(store)
        before_programs_sql = next(r[3] for r in inventory if r[0] == "table" and r[1] == "programs")
        assert sum(r[0] == "index" and r[2] == "sessions" and r[3] is not None for r in inventory) == 17
        values = _values_and_types(store, columns)
        children = {table: [tuple(r) for r in store.read(f"SELECT * FROM {table}")]
                    for table in ("session_supervision", "recovered_generations",
                                  "opencode_restart_requests", "standing_stand_downs", "program_waits",
                                  "delete_guard_mode", "halt_recovery_sessions", "lifecycle_dispositions")}
        assert schema.ensure(store) == 20
        assert tuple(store.read("SELECT version, min_writer_version, min_reader_version "
                                "FROM engine_schema WHERE name = 'state'")[0]) == (20, 20, 19)
        after = [tuple(r) for r in store.read("PRAGMA table_xinfo(sessions)")]
        assert after[:-1] == geometry
        assert after[-1] == (59, "explicit_closed", "INTEGER", 0, None, 0, 0)
        after_programs_cols = [tuple(r) for r in store.read("PRAGMA table_xinfo(programs)")]
        assert len(after_programs_cols) == 23
        assert after_programs_cols[:-1] == before_programs_cols
        assert after_programs_cols[-1] == (22, "folder_name", "TEXT", 0, None, 0, 0)
        after_inventory = _inventory(store)
        after_programs_sql = next(r[3] for r in after_inventory if r[0] == "table" and r[1] == "programs")
        assert after_programs_sql.startswith(before_programs_sql[:-1] + ", folder_name TEXT CHECK (")
        assert [
            r for r in after_inventory
            if r[2] != "session_stop_receipts" and not (r[0] == "table" and r[1] == "programs")
        ] == sorted(
            [r for r in inventory if not (r[0] == "table" and r[1] == "programs")]
            + [(
                "index",
                "idx_programs_folder_name",
                "programs",
                "CREATE UNIQUE INDEX idx_programs_folder_name ON programs(folder_name) WHERE folder_name IS NOT NULL",
            )]
        )
        assert {(r[0], r[1]) for r in after_inventory if r[2] == "session_stop_receipts"} == {
            ("table", "session_stop_receipts"),
            ("index", "sqlite_autoindex_session_stop_receipts_1"),
            ("index", "idx_session_stop_receipts_history"),
            ("index", "idx_session_stop_receipts_pending"),
        }
        assert store.read("SELECT count(*) FROM session_stop_receipts")[0][0] == 0
        assert _values_and_types(store, columns) == values
        assert store.read("SELECT count(*) FROM sessions WHERE explicit_closed IS NOT NULL")[0][0] == 0
        for table, rows in children.items():
            assert [tuple(r) for r in store.read(f"SELECT * FROM {table}")] == rows
        assert store._run("PRAGMA foreign_key_check").fetchall() == []
        assert store._run("PRAGMA integrity_check").fetchone()[0] == "ok"
        changes = store.read("SELECT total_changes()")[0][0]
        schema_row = tuple(store.read("SELECT * FROM engine_schema WHERE name = 'state'")[0])
        assert schema.ensure(store) == 20
        assert store.read("SELECT total_changes()")[0][0] == changes
        assert tuple(store.read("SELECT * FROM engine_schema WHERE name = 'state'")[0]) == schema_row


@pytest.mark.parametrize("value", [0, -1, 2, 1.25, "closed", "", b"1"])
def test_c08_close_check_rejects_other_stored_values(value):
    with Store.memory() as store:
        schema.ensure(store)
        with store.write("state") as tx:
            _primary(tx)
        with pytest.raises(sqlite3.IntegrityError):
            with store.write("state") as tx:
                tx.execute("UPDATE sessions SET explicit_closed = ? WHERE id = 'ses-primary'", (value,))


def test_c08_close_check_accepts_only_null_or_integer_one_after_affinity():
    with Store.memory() as store:
        schema.ensure(store)
        with store.write("state") as tx:
            _primary(tx)
            for value in (None, 1, "1", 1.0):
                tx.execute("UPDATE sessions SET explicit_closed = ? WHERE id = 'ses-primary'", (value,))
                row = tx.execute("SELECT explicit_closed, typeof(explicit_closed) FROM sessions").fetchone()
                assert tuple(row) == ((None, "null") if value is None else (1, "integer"))
        with pytest.raises(sqlite3.IntegrityError):
            with store.write("state") as tx:
                tx.execute("UPDATE sessions SET stop_kind = 'close'")


def test_c09_pinned_v16_readers_and_close_writer_refuse_migrated_floors(tmp_path):
    path = tmp_path / "private.sqlite3"
    with Store.open(path, create=True) as store:
        _v16(store)
        schema.ensure(store)
    old_root = tmp_path / "pinned"
    old_root.mkdir()
    archive = subprocess.check_output(["git", "archive", BASE, "scripts", "config"], cwd=REPO, timeout=30)
    with tarfile.open(fileobj=io.BytesIO(archive)) as tar:
        tar.extractall(old_root, filter="data")
    script = """
from engine.store import Store, StaleBuildError, SCHEMA_CODE_VERSIONS
from engine.room import Room
import oc_seat
import sys
assert SCHEMA_CODE_VERSIONS["state"] == (16, "kept")
path = sys.argv[1]
for call in (
    lambda: Room.over(Store.reader(path, raise_on_stale=True)).manager_pills(roles=("manager", "manager_sub"), live=False),
    lambda: oc_seat.stop_session("ses-primary", store=Store.open(path), env={}),
):
    try:
        call()
    except StaleBuildError:
        continue
    raise AssertionError("The pinned version 16 path did not refuse.")
print("Pinned version 16 pills and close paths refused migrated floors.")
"""
    env = dict(os.environ, PYTHONPATH=str(old_root / "scripts"), PYTHONDONTWRITEBYTECODE="1")
    result = subprocess.run([sys.executable, "-c", script, str(path)], cwd=old_root,
                            env=env, text=True, capture_output=True, timeout=60)
    assert result.returncode == 0, result.stdout + result.stderr


def test_c09_carrier_backup_verify_then_exclusive_schema_act_on_private_v16(tmp_path, monkeypatch, capsys):
    from backup.engine import run_tier, run_verify
    from test_backup_engine import _make_engine_fixture, _ports
    import engine.store as store_module
    import oc_engine

    cat, _cfg, home, _vault, _state, _dec = _make_engine_fixture(tmp_path)
    path = home / ".local/state/opencode-companion/engine/engine.sqlite3"
    # Replace only the test fixture's synthetic database, not any real store.
    path.unlink()
    with Store.open(path, create=True) as store:
        _v16(store)
        with store.write("state") as tx:
            _primary(tx)
    clock = datetime(2026, 12, 21, 12, 0, tzinfo=timezone.utc)
    ports = _ports(clock)
    code, receipt = run_tier(cat, "daily", ports)
    assert code == 0, receipt
    snapshot = next(s for s in receipt["snapshots"] if s.endswith("-engine"))
    code, verified = run_verify(cat, ports, snapshot=snapshot)
    assert code == 0, verified
    capsys.readouterr()
    monkeypatch.setattr(store_module, "default_path", lambda: path)
    assert oc_engine.cmd_schema_apply(as_json=True) == 0
    verdict = json.loads(capsys.readouterr().out)
    assert verdict["outcome"] == "v20"
    assert verdict["row"] == [20, 20, 19]
    assert verdict["foreign_keys"] == 1
    with Store.reader(path) as reader:
        assert reader.read("SELECT explicit_closed FROM sessions")[0][0] is None
