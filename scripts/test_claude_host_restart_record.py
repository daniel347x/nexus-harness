"""Unit 3 3h+3i tests: restart_record sole SQL owner, simple restart lifecycle, and zero removed machinery."""
from __future__ import annotations

from pathlib import Path
import re
import sys

import pytest

_SCRIPTS = str(Path(__file__).resolve().parent)
if _SCRIPTS not in sys.path:
    sys.path.insert(0, _SCRIPTS)

from claude_headless import restart_record
from claude_headless.store import Store


def test_restart_record_writes_and_reads_in_order(tmp_path: Path) -> None:
    root = tmp_path / "host"
    assert restart_record.read_operations(root) == []
    assert restart_record.read_operations(root, "op-missing") is None
    assert restart_record.read_receipt(root, "op-missing") is None

    db_path = restart_record.ensure_schema(root)
    assert db_path == root / "host.sqlite3"
    assert db_path.exists()

    old_w = {"pid": 1111, "pid_start": 2222, "boot_id": "boot-a"}
    new_w = {"pid": 3333, "pid_start": 4444, "boot_id": "boot-a"}

    with Store(root) as store:
        rec = restart_record.RestartRecord(store)
        row = rec.create(
            operation_id="op-1",
            kind="warm",
            target_commit="a" * 40,
            old_host_witness=old_w,
            now=100.0,
        )
        assert row["phase"] == "planned"
        assert row["kind"] == "warm"
        assert row["old_host_pid"] == 1111
        assert row["old_host_drained"] == 0

        row = rec.set_phase("op-1", "stopping_old", now=101.0)
        assert row["phase"] == "stopping_old"
        assert row["updated_at"] == 101.0

        assert rec.mark_drained("op-1", old_host_witness=old_w, streams=[("cc-1", 1), ("agy-2", 3)], now=102.0) is True
        row = rec.set_phase("op-1", "old_stopped", now=103.0)
        assert row["phase"] == "old_stopped"
        assert row["old_host_drained"] == 1

        sw = rec.record_successor_witness("op-1", new_w, now=104.0)
        assert sw == {"operation_id": "op-1", "second_successor": False, "old_host_drained": 1}

        row = rec.set_phase("op-1", "completed", now=105.0)
        assert row["phase"] == "completed"
        assert row["new_host_pid"] == 3333
        assert rec.drained_streams("op-1") == [("agy-2", 3), ("cc-1", 1)]

        # Newer operation sorts first.
        rec.create(operation_id="op-2", kind="start", target_commit="b" * 40, now=200.0)
        rec.record_error("op-2", "ready_pipe_eof", now=201.0)
        listed = rec.list(limit=1)
        assert [r["operation_id"] for r in listed] == ["op-2"]
        assert listed[0]["phase"] == "failed_uncertain"
        assert listed[0]["error"] == "ready_pipe_eof"

        all_rows = rec.list()
        assert [r["operation_id"] for r in all_rows] == ["op-2", "op-1"]

    # Read-only helpers read the exact committed rows without mutating.
    ro_rows = restart_record.read_operations(root)
    assert isinstance(ro_rows, list)
    assert [r["operation_id"] for r in ro_rows] == ["op-2", "op-1"]
    receipt = restart_record.read_receipt(root, "op-1", public=True)
    assert receipt is not None
    assert receipt["operation_id"] == "op-1"
    assert receipt["phase"] == "completed"
    assert receipt["old_host_drained"] is True
    assert receipt["drained_streams"] == [
        {"session_id": "agy-2", "generation": 3},
        {"session_id": "cc-1", "generation": 1},
    ]
    assert "--status" in receipt["commands"]["status"]
    assert "recover" not in receipt["commands"]
    text = restart_record.warm_outcome_text(receipt)
    assert "Warm restart completed" in text
    assert "op-1" in text
    assert restart_record.public_value({"stdout": "secret", "msg": "at /home/dan/x"}) == {
        "msg": "at [private path]"
    }


def test_crashed_restart_is_rerun_as_new_operation(tmp_path: Path) -> None:
    """An earlier row left at any non-terminal phase never blocks or alters starting a new operation."""
    root = tmp_path / "host"
    restart_record.ensure_schema(root)
    with Store(root) as store:
        for idx, phase in enumerate(("planned", "stopping_old", "old_stopped", "compacting", "starting_new"), start=1):
            op_id = f"crashed-{idx}"
            restart_record.create_operation(
                store,
                operation_id=op_id,
                kind="warm",
                target_commit="1" * 40,
                now=10.0 + idx,
            )
            if phase != "planned":
                restart_record.set_phase(store, op_id, phase, now=20.0 + idx)

    with restart_record.restart_lock(root):
        restart_record.ensure_schema(root)
        with Store(root) as store:
            fresh = restart_record.create_operation(
                store,
                operation_id="rerun-fresh",
                kind="warm",
                target_commit="2" * 40,
                now=100.0,
            )
            assert fresh["operation_id"] == "rerun-fresh"
            assert fresh["phase"] == "planned"
            # Earlier crashed rows remain untouched history.
            earlier = restart_record.get_operation(store, "crashed-5")
            assert earlier is not None and earlier["phase"] == "starting_new"


def test_no_restart_control_flock_probe_or_sqlite_master() -> None:
    """restart_state.py is deleted and restart_record.py has no forbidden crash/poll/catalog tokens."""
    scripts_dir = Path(__file__).resolve().parent
    assert not (scripts_dir / "claude_headless" / "restart_state.py").exists()

    source = (scripts_dir / "claude_headless" / "restart_record.py").read_text(encoding="utf-8")
    forbidden = re.compile(
        r"RestartControl|poll_until|host-start-receipt|restart_state|lock_free|sqlite_master"
        r"|time\.sleep\(|timeout=|--recover|--abort|--stop-successor|not_started_by_a_driver"
        r"|go_fd|unfinished_restart_operation|DEFAULT_POLL_SECONDS|START_TIMEOUT_SECONDS"
        r"|list_all|--launch-manager|_worker|oc_restart|selector_snapshot|selection_truth|record_kind"
    )
    assert forbidden.search(source) is None
