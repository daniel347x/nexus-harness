"""Unit 6 6b part 1 (R6 (a), R6 (b), U6-P3): sealed-program invariants, hold lifts, and role:allocator authority."""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

from engine.alloc.store import Allocator, CoverageError  # noqa: E402
from engine.purge import schema as purge_schema  # noqa: E402
from engine.room import Room  # noqa: E402
from engine.state import StateRefused  # noqa: E402
from engine.state import schema as state_schema  # noqa: E402
from engine.store import Store  # noqa: E402


def _setup_store() -> Store:
    store = Store.memory()
    state_schema.ensure(store)
    # [ap:40QKKD] rev 5 §2.2: Room.program / Room.session read purges for purge_state.
    purge_schema.ensure(store)
    Allocator(store)
    with store.write("state") as tx:
        for pid, lifecycle in (
            ("[ap:PROG01]", "open"),
            ("[ap:BLK001]", "open"),
            ("[ap:BLK002]", "open"),
            ("[ap:SEAL01]", "sealed"),
            ("[ap:SEAL02]", "sealed"),
        ):
            sealed_at = 500.0 if lifecycle == "sealed" else None
            sealed_by = "ses_primary" if lifecycle == "sealed" else None
            tx.execute(
                """
                INSERT INTO programs (id, kind, title, lifecycle, sealed_at, sealed_by, excluded_families)
                VALUES (?, 'full', ?, ?, ?, ?, '[]')
                """,
                (pid, f"Program {pid}", lifecycle, sealed_at, sealed_by),
            )
        for sid, prog, role, seat in (
            ("ses_primary", None, "manager", "role:primary"),
            ("ses_alloc", None, "allocator", "role:allocator"),
            ("ses_cond_p1", "[ap:PROG01]", "conductor", "program:[ap:PROG01]"),
            ("ses_cond_b1", "[ap:BLK001]", "conductor", "program:[ap:BLK001]"),
            ("ses_cond_b2", "[ap:BLK002]", "conductor", "program:[ap:BLK002]"),
        ):
            tx.execute(
                """
                INSERT INTO sessions
                    (id, engine, program, role, seat, holds_seat, covered_seq, close_on_done)
                VALUES (?, 'opencode', ?, ?, ?, 1, 0, 0)
                """,
                (sid, prog, role, seat),
            )
    return store


def test_sealed_lift_reads_every_blocker_in_its_transaction():
    """on_program_sealed removes the sealed program's queue row and releases a sealed hold only when ALL blockers read sealed."""
    store = _setup_store()
    try:
        alloc = Allocator(store)
        env = {"OPENCODE_SESSION_ID": "ses_primary"}
        for pid in ("[ap:PROG01]", "[ap:BLK001]", "[ap:BLK002]"):
            alloc.create_queue_entry(
                row={"queue_key": pid, "program": pid, "class": "important", "care": "strict"},
                env=env,
            )
        alloc.create_hold(
            row={
                "hold_id": "h-multi",
                "queue_key": "[ap:PROG01]",
                "program": "[ap:PROG01]",
                "release_kind": "sealed",
                "reason_text": "wait for both blockers",
            },
            blockers=["[ap:BLK001]", "[ap:BLK002]"],
            env=env,
        )

        # Requires ('alloc', 'state') transaction
        with pytest.raises(StateRefused) as err:
            with store.write("alloc") as tx:
                Allocator.on_program_sealed(tx, "[ap:BLK001]", "ses_cond_b1")
        assert err.value.code == "missing_store_module"

        # Sealing BLK001 removes BLK001 from queue, keeps h-multi active while BLK002 is still open
        with store.write(("alloc", "state")) as tx:
            tx.execute(
                "UPDATE programs SET lifecycle='sealed', sealed_at=1000.0, sealed_by='ses_cond_b1' WHERE id='[ap:BLK001]'"
            )
            res1 = Allocator.on_program_sealed(tx, "[ap:BLK001]", "ses_cond_b1", now=1000.0)
        assert res1 == {"program": "[ap:BLK001]", "removed_queue": 1, "released_holds": []}
        assert store.read("SELECT * FROM alloc_queue WHERE program='[ap:BLK001]'") == []
        hold_mid = store.read("SELECT state, released_by FROM alloc_holds WHERE hold_id='h-multi'")[0]
        assert hold_mid["state"] == "active" and hold_mid["released_by"] is None

        # Sealing BLK002 removes BLK002 from queue AND releases h-multi atomically
        with store.write(("alloc", "state")) as tx:
            tx.execute(
                "UPDATE programs SET lifecycle='sealed', sealed_at=2000.0, sealed_by='ses_cond_b2' WHERE id='[ap:BLK002]'"
            )
            res2 = Allocator.on_program_sealed(tx, "[ap:BLK002]", "ses_cond_b2", now=2000.0)
        assert res2 == {"program": "[ap:BLK002]", "removed_queue": 1, "released_holds": ["h-multi"]}
        assert store.read("SELECT * FROM alloc_queue WHERE program='[ap:BLK002]'") == []
        hold_after = store.read("SELECT state, released_at, released_by, updated_by FROM alloc_holds WHERE hold_id='h-multi'")[0]
        assert hold_after["state"] == "released"
        assert hold_after["released_at"] == 2000.0
        assert hold_after["released_by"] == "ses_cond_b2"
        assert hold_after["updated_by"] == "ses_cond_b2"
    finally:
        store.close()


def test_unrecorded_blocker_keeps_the_hold():
    """A blocker absent from programs (Room.program -> not_found) is not sealed and keeps the hold active."""
    store = _setup_store()
    try:
        alloc = Allocator(store)
        env = {"OPENCODE_SESSION_ID": "ses_primary"}
        alloc.create_queue_entry(
            row={"queue_key": "[ap:PROG01]", "program": "[ap:PROG01]", "class": "important", "care": "strict"},
            env=env,
        )
        alloc.create_hold(
            row={
                "hold_id": "h-unrec",
                "queue_key": "[ap:PROG01]",
                "program": "[ap:PROG01]",
                "release_kind": "sealed",
                "reason_text": "wait for BLK001 and unrecorded UNREC1",
            },
            blockers=["[ap:BLK001]", "[ap:UNREC1]"],
            env=env,
        )
        with store.write(("alloc", "state")) as tx:
            tx.execute(
                "UPDATE programs SET lifecycle='sealed', sealed_at=1000.0, sealed_by='ses_cond_b1' WHERE id='[ap:BLK001]'"
            )
            res = Allocator.on_program_sealed(tx, "[ap:BLK001]", "ses_cond_b1", now=1000.0)
        assert res["released_holds"] == []
        assert store.read("SELECT state FROM alloc_holds WHERE hold_id='h-unrec'")[0]["state"] == "active"
    finally:
        store.close()


def test_no_blockers_refused():
    """A sealed hold with zero blockers refuses loudly in both create_hold and set_hold."""
    store = _setup_store()
    try:
        alloc = Allocator(store)
        env = {"OPENCODE_SESSION_ID": "ses_primary"}
        alloc.create_queue_entry(
            row={"queue_key": "[ap:PROG01]", "program": "[ap:PROG01]", "class": "important", "care": "strict"},
            env=env,
        )
        for bad_blockers in ((), [], None):
            with pytest.raises(ValueError, match="blocker"):
                alloc.create_hold(
                    row={
                        "hold_id": "h-noblock",
                        "queue_key": "[ap:PROG01]",
                        "program": "[ap:PROG01]",
                        "release_kind": "sealed",
                        "reason_text": "missing blockers",
                    },
                    blockers=bad_blockers,
                    env=env,
                )
        assert store.read("SELECT * FROM alloc_holds") == []

        alloc.create_hold(
            row={
                "hold_id": "h-man",
                "queue_key": "[ap:PROG01]",
                "program": "[ap:PROG01]",
                "release_kind": "manual",
                "reason_text": "manual",
            },
            env=env,
        )
        with pytest.raises(ValueError, match="blocker"):
            alloc.set_hold(hold_id="h-man", row={"release_kind": "sealed"}, blockers=[], expected_version=1, env=env)
    finally:
        store.close()


def test_lift_records_caller_session_not_job():
    """Manual lift_hold and seal on_program_sealed stamp the caller session id, never job:oc-allocator-loop."""
    store = _setup_store()
    try:
        alloc = Allocator(store)
        env = {"OPENCODE_SESSION_ID": "ses_primary"}
        alloc.create_queue_entry(
            row={"queue_key": "[ap:PROG01]", "program": "[ap:PROG01]", "class": "important", "care": "strict"},
            env=env,
        )
        alloc.create_hold(
            row={
                "hold_id": "h-lift",
                "queue_key": "[ap:PROG01]",
                "program": "[ap:PROG01]",
                "release_kind": "manual",
                "reason_text": "hold",
            },
            caller="ses_cond_p1",
            env={},
        )
        lifted = alloc.lift_hold(hold_id="h-lift", reason="ready", expected_version=1, caller="ses_alloc", env={})
        assert lifted["released_by"] == "ses_alloc"
        assert lifted["updated_by"] == "ses_alloc"
        assert "job:" not in lifted["released_by"]
    finally:
        store.close()


def test_allocator_holder_has_full_queue_authority():
    """The session holding role:allocator has full queue, hold, lift, and spike authority across programs."""
    store = _setup_store()
    try:
        alloc = Allocator(store)
        env = {"OPENCODE_SESSION_ID": "ses_alloc"}

        alloc.create_queue_entry(
            row={"queue_key": "[ap:PROG01]", "program": "[ap:PROG01]", "class": "important", "care": "strict"},
            env=env,
        )
        alloc.set_queue_entry(
            queue_key="[ap:PROG01]",
            row={"class": "critical", "care": "careful"},
            expected_version=1,
            env=env,
        )
        alloc.create_hold(
            row={
                "hold_id": "h-alloc",
                "queue_key": "[ap:PROG01]",
                "program": "[ap:PROG01]",
                "release_kind": "manual",
                "reason_text": "allocator hold",
            },
            env=env,
        )
        hrow = store.read("SELECT owner_seat, created_by FROM alloc_holds WHERE hold_id='h-alloc'")[0]
        assert hrow["owner_seat"] == "role:allocator" and hrow["created_by"] == "ses_alloc"
        alloc.set_hold(hold_id="h-alloc", row={"reason_text": "updated"}, expected_version=1, env=env)
        lifted = alloc.lift_hold(hold_id="h-alloc", reason="done", expected_version=2, env=env)
        assert lifted["released_by"] == "ses_alloc"
        alloc.create_spike(
            row={
                "spike_id": "spk-alloc",
                "label": "burst",
                "starts_at": 1000.0,
                "release_by": 2000.0,
                "pace": 0.7,
                "state": "pending",
            },
            programs=["[ap:PROG01]", "[ap:BLK001]"],
            families=["claude"],
            env=env,
        )
        alloc.set_spike(spike_id="spk-alloc", state="expired", cancelled_at=1500.0, expected_version=1, env=env)
        srow = store.read("SELECT cancelled_by, updated_by FROM alloc_spikes WHERE spike_id='spk-alloc'")[0]
        assert srow["cancelled_by"] == "ses_alloc" and srow["updated_by"] == "ses_alloc"
        alloc.remove_queue_entry(queue_key="[ap:PROG01]", expected_version=2, env=env)
        assert store.read("SELECT * FROM alloc_queue") == []
    finally:
        store.close()


def test_hold_on_already_sealed_blockers_refused():
    """R6 (b): create_hold and set_hold refuse all_blockers_already_sealed and program_already_sealed."""
    store = _setup_store()
    try:
        alloc = Allocator(store)
        env = {"OPENCODE_SESSION_ID": "ses_primary"}
        alloc.create_queue_entry(
            row={"queue_key": "[ap:PROG01]", "program": "[ap:PROG01]", "class": "important", "care": "strict"},
            env=env,
        )

        # All blockers sealed -> refused on create_hold
        with pytest.raises(StateRefused) as err:
            alloc.create_hold(
                row={
                    "hold_id": "h-all-sealed",
                    "queue_key": "[ap:PROG01]",
                    "program": "[ap:PROG01]",
                    "release_kind": "sealed",
                    "reason_text": "too late",
                },
                blockers=["[ap:SEAL01]", "[ap:SEAL02]"],
                env=env,
            )
        assert err.value.code == "all_blockers_already_sealed"
        assert store.read("SELECT * FROM alloc_holds") == []

        # Mix of sealed + open blocker is admitted
        alloc.create_hold(
            row={
                "hold_id": "h-mixed",
                "queue_key": "[ap:PROG01]",
                "program": "[ap:PROG01]",
                "release_kind": "sealed",
                "reason_text": "waiting on BLK001",
            },
            blockers=["[ap:SEAL01]", "[ap:BLK001]"],
            env=env,
        )

        # set_hold changing blockers to all-sealed -> refused
        with pytest.raises(StateRefused) as err:
            alloc.set_hold(
                hold_id="h-mixed",
                blockers=["[ap:SEAL01]", "[ap:SEAL02]"],
                expected_version=1,
                env=env,
            )
        assert err.value.code == "all_blockers_already_sealed"

        # Target program already sealed -> refused program_already_sealed
        with store.write("state") as tx:
            tx.execute("UPDATE programs SET lifecycle='sealed', sealed_at=900.0, sealed_by='ses_primary' WHERE id='[ap:PROG01]'")
        with pytest.raises(StateRefused) as err:
            alloc.set_hold(hold_id="h-mixed", row={"reason_text": "after seal"}, expected_version=1, env=env)
        assert err.value.code == "program_already_sealed"
        with pytest.raises(StateRefused) as err:
            alloc.create_hold(
                row={
                    "hold_id": "h-on-sealed",
                    "queue_key": "[ap:PROG01]",
                    "program": "[ap:PROG01]",
                    "release_kind": "manual",
                    "reason_text": "on sealed prog",
                },
                env=env,
            )
        assert err.value.code == "program_already_sealed"
    finally:
        store.close()


def test_queue_entry_for_sealed_program_refused():
    """R6 (b): create_queue_entry and set_queue_entry refuse program_already_sealed."""
    store = _setup_store()
    try:
        alloc = Allocator(store)
        env = {"OPENCODE_SESSION_ID": "ses_primary"}

        with pytest.raises(StateRefused) as err:
            alloc.create_queue_entry(
                row={"queue_key": "[ap:SEAL01]", "program": "[ap:SEAL01]", "class": "important", "care": "strict"},
                env=env,
            )
        assert err.value.code == "program_already_sealed"
        assert store.read("SELECT * FROM alloc_queue") == []

        alloc.create_queue_entry(
            row={"queue_key": "[ap:PROG01]", "program": "[ap:PROG01]", "class": "important", "care": "strict"},
            env=env,
        )
        with store.write("state") as tx:
            tx.execute("UPDATE programs SET lifecycle='sealed', sealed_at=900.0, sealed_by='ses_primary' WHERE id='[ap:PROG01]'")
        with pytest.raises(StateRefused) as err:
            alloc.set_queue_entry(queue_key="[ap:PROG01]", row={"class": "critical"}, expected_version=1, env=env)
        assert err.value.code == "program_already_sealed"
        assert store.read("SELECT class FROM alloc_queue WHERE queue_key='[ap:PROG01]'")[0]["class"] == "important"
    finally:
        store.close()


def test_seal_refuses_whole_on_blocker_read_error(monkeypatch):
    """Any Room.program error envelope on a blocker raises and rolls back the entire ('alloc', 'state') seal transaction."""
    store = _setup_store()
    try:
        alloc = Allocator(store)
        env = {"OPENCODE_SESSION_ID": "ses_primary"}
        for pid in ("[ap:PROG01]", "[ap:BLK001]"):
            alloc.create_queue_entry(
                row={"queue_key": pid, "program": pid, "class": "important", "care": "strict"},
                env=env,
            )
        alloc.create_hold(
            row={
                "hold_id": "h-err",
                "queue_key": "[ap:PROG01]",
                "program": "[ap:PROG01]",
                "release_kind": "sealed",
                "reason_text": "wait",
            },
            blockers=["[ap:BLK001]", "[ap:BLK002]"],
            env=env,
        )

        orig_program = Room.program

        def _failing_program(self, handle, *, tx=None, live=True):
            if handle == "[ap:BLK002]":
                return {"ok": False, "error": {"code": "store_error", "message": "injected blocker read failure"}}
            return orig_program(self, handle, tx=tx, live=live)

        monkeypatch.setattr(Room, "program", _failing_program)

        with pytest.raises(CoverageError, match="injected blocker read failure"):
            with store.write(("alloc", "state")) as tx:
                tx.execute(
                    "UPDATE programs SET lifecycle='sealed', sealed_at=1000.0, sealed_by='ses_cond_b1' WHERE id='[ap:BLK001]'"
                )
                Allocator.on_program_sealed(tx, "[ap:BLK001]", "ses_cond_b1", now=1000.0)

        # Entire transaction rolled back: BLK001 still open, still in queue, hold still active
        assert store.read("SELECT lifecycle FROM programs WHERE id='[ap:BLK001]'")[0]["lifecycle"] == "open"
        assert len(store.read("SELECT * FROM alloc_queue WHERE program='[ap:BLK001]'")) == 1
        assert store.read("SELECT state FROM alloc_holds WHERE hold_id='h-err'")[0]["state"] == "active"
    finally:
        store.close()


def test_seal_retry_finds_lift_committed():
    """Retrying on_program_sealed after a committed seal succeeds idempotently without disturbing the committed lift."""
    store = _setup_store()
    try:
        alloc = Allocator(store)
        env = {"OPENCODE_SESSION_ID": "ses_primary"}
        for pid in ("[ap:PROG01]", "[ap:BLK001]"):
            alloc.create_queue_entry(
                row={"queue_key": pid, "program": pid, "class": "important", "care": "strict"},
                env=env,
            )
        alloc.create_hold(
            row={
                "hold_id": "h-retry",
                "queue_key": "[ap:PROG01]",
                "program": "[ap:PROG01]",
                "release_kind": "sealed",
                "reason_text": "wait for BLK001",
            },
            blockers=["[ap:BLK001]"],
            env=env,
        )

        with store.write(("alloc", "state")) as tx:
            tx.execute(
                "UPDATE programs SET lifecycle='sealed', sealed_at=1000.0, sealed_by='ses_cond_b1' WHERE id='[ap:BLK001]'"
            )
            first = Allocator.on_program_sealed(tx, "[ap:BLK001]", "ses_cond_b1", now=1000.0)
        assert first == {"program": "[ap:BLK001]", "removed_queue": 1, "released_holds": ["h-retry"]}

        # Retry after commit finds queue already removed and hold already released
        with store.write(("alloc", "state")) as tx:
            retry = Allocator.on_program_sealed(tx, "[ap:BLK001]", "ses_primary", now=2000.0)
        assert retry == {"program": "[ap:BLK001]", "removed_queue": 0, "released_holds": []}

        hrow = store.read("SELECT state, released_at, released_by, version FROM alloc_holds WHERE hold_id='h-retry'")[0]
        assert (hrow["state"], hrow["released_at"], hrow["released_by"], hrow["version"]) == (
            "released",
            1000.0,
            "ses_cond_b1",
            2,
        )
    finally:
        store.close()


def test_resume_releases_resume_holds_unless_keep_hold():
    """R12: Allocator.release_on_resume releases active resume holds inside ('alloc', 'state'); --keep-hold keeps them and manual/sealed/at holds stay untouched."""
    store = _setup_store()
    try:
        alloc = Allocator(store)
        env = {"OPENCODE_SESSION_ID": "ses_primary"}
        for pid in ("[ap:PROG01]", "[ap:BLK001]", "[ap:BLK002]"):
            alloc.create_queue_entry(
                row={"queue_key": pid, "program": pid, "class": "important", "care": "strict"},
                env=env,
            )

        # Resume hold on PROG01; manual hold on BLK001; sealed hold on BLK002.
        alloc.create_hold(
            row={
                "hold_id": "h-resume-p1",
                "queue_key": "[ap:PROG01]",
                "program": "[ap:PROG01]",
                "release_kind": "resume",
                "reason_text": "paused until resumed",
            },
            env=env,
        )
        alloc.create_hold(
            row={
                "hold_id": "h-manual-b1",
                "queue_key": "[ap:BLK001]",
                "program": "[ap:BLK001]",
                "release_kind": "manual",
                "reason_text": "dan manual hold",
            },
            env=env,
        )
        alloc.create_hold(
            row={
                "hold_id": "h-sealed-b2",
                "queue_key": "[ap:BLK002]",
                "program": "[ap:BLK002]",
                "release_kind": "sealed",
                "reason_text": "waiting on PROG01",
            },
            blockers=["[ap:PROG01]"],
            env=env,
        )

        # Requires ('alloc', 'state') transaction and non-empty caller.
        with pytest.raises(StateRefused) as err:
            with store.write("alloc") as tx:
                Allocator.release_on_resume(tx, "[ap:PROG01]", "ses_primary")
        assert err.value.code == "missing_store_module"

        with pytest.raises(ValueError, match="caller"):
            with store.write(("alloc", "state")) as tx:
                Allocator.release_on_resume(tx, "[ap:PROG01]", "   ")

        # --keep-hold skips calling release_on_resume -> resume hold stays active.
        import argparse
        import oc_allocator_queue as queue

        ap = argparse.ArgumentParser()
        queue.queue_flags(ap, keep=True)
        keep_flags = queue.validate_queue_args(ap.parse_args(["--keep-hold"]))
        assert keep_flags["keep_hold"] is True
        with store.write(("alloc", "state")) as tx:
            if not keep_flags["keep_hold"]:
                Allocator.release_on_resume(tx, "[ap:PROG01]", "ses_primary", now=1000.0)
        assert store.read("SELECT state FROM alloc_holds WHERE hold_id='h-resume-p1'")[0]["state"] == "active"

        # Without --keep-hold: releases PROG01's active resume hold atomically.
        normal_flags = queue.validate_queue_args(ap.parse_args([]))
        assert normal_flags["keep_hold"] is False
        with store.write(("alloc", "state")) as tx:
            res = Allocator.release_on_resume(tx, "[ap:PROG01]", "ses_cond_p1", now=1500.0)
        assert res == {"program": "[ap:PROG01]", "released_holds": ["h-resume-p1"], "changed": True}
        row = dict(store.read(
            "SELECT state, released_at, released_by, version, updated_at, updated_by FROM alloc_holds WHERE hold_id='h-resume-p1'"
        )[0])
        assert row == {
            "state": "released",
            "released_at": 1500.0,
            "released_by": "ses_cond_p1",
            "version": 2,
            "updated_at": 1500.0,
            "updated_by": "ses_cond_p1",
        }

        # Second call is an idempotent no-op.
        with store.write(("alloc", "state")) as tx:
            again = Allocator.release_on_resume(tx, "[ap:PROG01]", "ses_cond_p1", now=1600.0)
        assert again == {"program": "[ap:PROG01]", "released_holds": [], "changed": False}

        # Manual and sealed holds are NEVER released by release_on_resume.
        with store.write(("alloc", "state")) as tx:
            res_man = Allocator.release_on_resume(tx, "[ap:BLK001]", "ses_cond_b1", now=1700.0)
            res_seal = Allocator.release_on_resume(tx, "[ap:BLK002]", "ses_cond_b2", now=1700.0)
        assert res_man == {"program": "[ap:BLK001]", "released_holds": [], "changed": False}
        assert res_seal == {"program": "[ap:BLK002]", "released_holds": [], "changed": False}
        assert store.read("SELECT state FROM alloc_holds WHERE hold_id='h-manual-b1'")[0]["state"] == "active"
        assert store.read("SELECT state FROM alloc_holds WHERE hold_id='h-sealed-b2'")[0]["state"] == "active"
    finally:
        store.close()


def test_create_hold_stamps_program_from_queue_row_and_refuses_mismatch():
    """Conductor -046 [ap:NX30FW]: create_hold stamps absent program from alloc_queue.program, refuses program_mismatch, keeps equal, and leaves NULL when queue row has NULL."""
    store = _setup_store()
    try:
        alloc = Allocator(store)
        env = {"OPENCODE_SESSION_ID": "ses_primary"}
        alloc.create_queue_entry(
            row={"queue_key": "q-prog1", "program": "[ap:PROG01]", "class": "important", "care": "strict"},
            env=env,
        )
        # Insert a queue row whose own program column is NULL even though queue_key looks like an AP handle.
        with store.write("alloc") as tx:
            tx.execute(
                """
                INSERT INTO alloc_queue (
                    queue_key, program, words, note, class, care, state, unlined,
                    audit_final, start_cmd_json, sort_order, version, updated_at, updated_by
                ) VALUES ('[ap:BLK001]', NULL, '', '', 'important', 'strict', 'active', 0, 0, '[]', 1, 1, 100.0, 'ses_primary')
                """
            )

        # Case 1: absent program is stamped from alloc_queue.program (not queue_key parsing) and released on resume.
        h1 = alloc.create_hold(
            row={"hold_id": "h-stamp", "queue_key": "q-prog1", "release_kind": "resume", "reason_text": "omitted program"},
            env=env,
        )
        assert h1["program"] == "[ap:PROG01]"
        assert store.read("SELECT program FROM alloc_holds WHERE hold_id='h-stamp'")[0]["program"] == "[ap:PROG01]"
        with store.write(("alloc", "state")) as tx:
            res = Allocator.release_on_resume(tx, "[ap:PROG01]", "ses_primary", now=1200.0)
        assert res == {"program": "[ap:PROG01]", "released_holds": ["h-stamp"], "changed": True}

        # Case 2: contradicting program refuses program_mismatch and writes nothing.
        with pytest.raises(StateRefused) as err:
            alloc.create_hold(
                row={
                    "hold_id": "h-bad-prog",
                    "queue_key": "q-prog1",
                    "program": "[ap:BLK001]",
                    "release_kind": "manual",
                    "reason_text": "wrong program",
                },
                env=env,
            )
        assert err.value.code == "program_mismatch"
        assert store.read("SELECT * FROM alloc_holds WHERE hold_id='h-bad-prog'") == []

        # Case 3: present and equal program is kept.
        h3 = alloc.create_hold(
            row={
                "hold_id": "h-equal",
                "queue_key": "q-prog1",
                "program": "[ap:PROG01]",
                "release_kind": "manual",
                "reason_text": "matching program",
            },
            env=env,
        )
        assert h3["program"] == "[ap:PROG01]"
        assert store.read("SELECT program FROM alloc_holds WHERE hold_id='h-equal'")[0]["program"] == "[ap:PROG01]"

        # Case 4: queue row with program=NULL leaves hold.program NULL even when queue_key looks like an AP handle.
        h4 = alloc.create_hold(
            row={"hold_id": "h-null-prog", "queue_key": "[ap:BLK001]", "release_kind": "manual", "reason_text": "non-program row"},
            env=env,
        )
        assert h4.get("program") is None
        assert store.read("SELECT program FROM alloc_holds WHERE hold_id='h-null-prog'")[0]["program"] is None
    finally:
        store.close()
