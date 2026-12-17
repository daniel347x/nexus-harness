"""Contract tests for Unit 6 checkpoint 6a: allocator declared inputs and loud failures.

Covers U6-P1 (no silent defaults, 'ordinary' refused, old five-input compiler and demand priors deleted)
and U6-P2 (loud non-zero failures across oc_allocator_queue and oc_allocator_statements), entirely
offline against private tmp_path / Store.memory() stores.
"""
from __future__ import annotations

import argparse
import asyncio
from datetime import date, datetime, timezone
import sqlite3
from types import SimpleNamespace

import pytest

import conductor_fence
import oc_allocator_compile
import oc_allocator_queue
import oc_allocator_statements
import oc_posture
from engine.alloc.store import Allocator, ConductorRetiredError, ConflictError
from engine.room import Room
from engine.state import StateRefused, schema as state_schema
from engine.store import Store, StoreError


class _OfflineNoopWorkflowy:
    async def __aenter__(self):
        return None

    async def __aexit__(self, exc_type, exc, tb):
        return False


class _DummyStore:
    def close(self):
        pass


class _ErrorRoom:
    def __init__(self, envelope: dict):
        self._envelope = envelope
        self.store = _DummyStore()

    def allocator_queue(self, **kwargs):
        return self._envelope

    def allocator_holds(self, **kwargs):
        return self._envelope

    def allocator_spikes(self, **kwargs):
        return self._envelope

    def allocator_ladders(self, **kwargs):
        return self._envelope


def _seed_primary(store: Store, sid: str = "ses_primary") -> None:
    state_schema.ensure(store)
    Allocator(store)
    with store.write("state") as tx:
        tx.execute(
            """
            INSERT OR IGNORE INTO sessions
                (id, engine, program, role, seat, holds_seat, covered_seq, close_on_done)
            VALUES (?, 'opencode', NULL, 'manager', 'role:primary', 1, 0, 0)
            """,
            (sid,),
        )


@pytest.fixture(autouse=True)
def _isolate_allocator_tests(tmp_path, monkeypatch):
    """Keep all state paths and Workflowy clients strictly offline and test-private, with an attested primary session."""
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "xdg-state"))
    monkeypatch.setenv("OC_ENGINE_DIR", str(tmp_path / "engine"))
    monkeypatch.setenv("OPENCODE_SESSION_ID", "ses_primary")
    store = Store.open(create=True)
    try:
        _seed_primary(store)
    finally:
        store.close()
    monkeypatch.setattr(oc_allocator_queue, "WorkflowyHTTP", _OfflineNoopWorkflowy)
    monkeypatch.setattr(oc_allocator_statements, "Workflowy", _OfflineNoopWorkflowy)


def _queue_rows_in_default_store() -> list[dict]:
    store = Store.open()
    try:
        Allocator(store)
        return [dict(r) for r in store.read("SELECT * FROM alloc_queue ORDER BY sort_order, queue_key")]
    finally:
        store.close()


def test_ordinary_refused(capsys):
    """'ordinary' is removed from LANGUAGE['classes'] and refused across queue, statements, and Allocator."""
    assert set(oc_allocator_compile.LANGUAGE["classes"].keys()) == {"critical", "important", "background"}
    assert "ordinary" not in oc_allocator_compile.LANGUAGE["classes"]

    with pytest.raises(ValueError, match="ordinary"):
        oc_allocator_queue._queue_updates({"class": "ordinary"})

    rc = oc_allocator_queue.main(["add", "[ap:AAA111]", "--class", "ordinary", "--care", "strict"])
    err = capsys.readouterr().err
    assert rc == 2
    assert "ordinary" in err
    assert _queue_rows_in_default_store() == []

    with pytest.raises(ValueError, match="ordinary"):
        asyncio.run(oc_allocator_statements.set(None, "[ap:AAA111]", "class", "ordinary"))
    assert _queue_rows_in_default_store() == []

    store = Store.memory()
    try:
        _seed_primary(store)
        alloc = Allocator(store)
        with pytest.raises(ValueError, match="ordinary"):
            alloc.create_queue_entry(
                row={"queue_key": "[ap:AAA111]", "program": "[ap:AAA111]", "class": "ordinary", "care": "strict"}
            )
        assert store.read("SELECT * FROM alloc_queue") == []

        alloc.create_queue_entry(
            row={"queue_key": "[ap:AAA111]", "program": "[ap:AAA111]", "class": "important", "care": "strict"}
        )
        with pytest.raises(ValueError, match="ordinary"):
            alloc.set_queue_entry(queue_key="[ap:AAA111]", row={"class": "ordinary"})
    finally:
        store.close()


def test_unrecorded_input_refuses_the_act(capsys, monkeypatch):
    """Unrecorded inputs refuse loudly by name, with zero silent defaults or swallowed errors."""
    # --- U6-P1: _queue_updates validation and normalization ---
    for bad in (
        {"class": ""},
        {"class": None},
        {"care": ""},
        {"care": None},
        {"care": True},
        {"care": "unknown"},
        {"unlined": "bogus"},
        {"lines_fixed": True},
        {"lines_fixed": 1.5},
        {"lines_fixed": -1},
    ):
        with pytest.raises(ValueError):
            oc_allocator_queue._queue_updates(bad)

    assert oc_allocator_queue._queue_updates({"care": " STRICT "}) == {"care": "strict"}
    assert oc_allocator_queue._queue_updates({"care": "10"}) == {"care": "strict"}
    assert oc_allocator_queue._queue_updates({"lines_fixed": " 10 "}) == {"lines_fixed": 10}
    assert oc_allocator_queue._queue_updates({"unlined": True}) == {"unlined": 1}

    # --- U6-P1: CLI add without declared class/care & Allocator.create_queue_entry ---
    rc = oc_allocator_queue.main(["add", "[ap:AAA111]"])
    assert rc == 2
    assert "not recorded" in capsys.readouterr().err
    assert _queue_rows_in_default_store() == []

    mem = Store.memory()
    try:
        _seed_primary(mem)
        alloc = Allocator(mem)
        for missing_row in (
            {"queue_key": "[ap:AAA111]", "program": "[ap:AAA111]", "care": "strict"},
            {"queue_key": "[ap:AAA111]", "program": "[ap:AAA111]", "class": "important"},
            {"queue_key": "[ap:AAA111]", "program": "[ap:AAA111]", "class": "", "care": "strict"},
            {"queue_key": "[ap:AAA111]", "program": "[ap:AAA111]", "class": None, "care": "strict"},
            {"queue_key": "[ap:AAA111]", "program": "[ap:AAA111]", "class": "important", "care": ""},
            {"queue_key": "[ap:AAA111]", "program": "[ap:AAA111]", "class": "important", "care": None},
        ):
            with pytest.raises(ValueError, match="not recorded"):
                alloc.create_queue_entry(row=missing_row)
        assert mem.read("SELECT * FROM alloc_queue") == []

        # Kept Allocator mutators commit cleanly under I-3 attestation without retired fields or engine_events
        alloc.create_queue_entry(
            row={"queue_key": "[ap:BBB222]", "program": "[ap:BBB222]", "class": " IMPORTANT ", "care": " STRICT "}
        )
        alloc.set_queue_entry(queue_key="[ap:BBB222]", row={"class": "critical", "care": "careful"}, expected_version=1)
        alloc.create_hold(
            row={
                "hold_id": "hold-b1",
                "queue_key": "[ap:BBB222]",
                "program": "[ap:BBB222]",
                "state": "active",
                "held_at": 1000.0,
                "release_kind": "manual",
                "reason_text": "paused",
            }
        )
        alloc.set_hold(hold_id="hold-b1", row={"reason_text": "still paused"}, expected_version=1)
        alloc.lift_hold(hold_id="hold-b1", reason="done", expected_version=2)
        alloc.create_spike(
            row={
                "spike_id": "spk-1",
                "label": "burst",
                "starts_at": 1000.0,
                "release_by": 2000.0,
                "pace": 0.5,
                "state": "pending",
            },
            programs=["[ap:BBB222]"],
            families=["claude"],
        )
        alloc.set_spike(spike_id="spk-1", state="expired", expected_version=1)
        alloc.create_ladder(
            row={
                "ladder_id": "global:core",
                "scope_kind": "global",
                "scope_key": "*",
                "ladder_name": "core",
                "roles_json": ["implementer"],
                "enabled": 1,
                "pinned": 0,
            }
        )
        alloc.set_ladder(ladder_id="global:core", row={"pinned": 1}, expected_version=1)
        alloc.set_ladder_rungs(
            ladder_id="global:core",
            rungs=[{"ladder_id": "global:core", "tier": "preferred", "ordinal": 0, "agent": "quick-neon-xhigh"}],
            expected_version=2,
        )
        alloc.remove_ladder(ladder_id="global:core", expected_version=3)
        alloc.remove_queue_entry(queue_key="[ap:BBB222]", expected_version=2)
    finally:
        mem.close()

    # --- U6-P1: idempotent vs refusing absent-entry verbs ---
    assert oc_allocator_queue.main(["lift", "[ap:ABSENT]"]) == 0
    assert oc_allocator_queue.main(["remove", "[ap:ABSENT]"]) == 0
    assert _queue_rows_in_default_store() == []

    assert oc_allocator_queue.main(["set", "[ap:ABSENT]", "--class", "important"]) == 2
    assert oc_allocator_queue.main(["hold", "[ap:ABSENT]", "--why", "wait", "--release", "manual"]) == 2
    assert oc_allocator_queue.main(["move", "[ap:ABSENT]", "--before", "[ap:AAA111]"]) == 2
    capsys.readouterr()
    assert _queue_rows_in_default_store() == []

    # --- U6-P1: seed [ap:AAA111], then verify hold --release and set --release refusals ---
    assert oc_allocator_queue.main(["add", "[ap:AAA111]", "--class", "important", "--care", "strict"]) == 0
    capsys.readouterr()

    rc = oc_allocator_queue.main(["hold", "[ap:AAA111]", "--why", "wait"])
    assert isinstance(rc, int) and rc == 2
    assert "--release" in capsys.readouterr().err

    rc = oc_allocator_queue.main(["hold", "[ap:AAA111]", "--why", "wait", "--release", "bogus"])
    assert rc == 2
    assert "unknown --release" in capsys.readouterr().err

    rc = oc_allocator_queue.main(["hold", "[ap:AAA111]", "--why", "wait", "--release", "at not-a-date"])
    assert rc == 2
    assert "invalid --release timestamp" in capsys.readouterr().err

    rc = oc_allocator_queue.main(["set", "[ap:AAA111]", "--release", "bogus"])
    assert rc == 2
    assert "unknown --release" in capsys.readouterr().err

    rc = oc_allocator_queue.main(["set", "[ap:AAA111]", "--release", "manual"])
    assert rc == 2
    assert "requires an active hold" in capsys.readouterr().err

    # --- U6-P1: _queue_entries cap_unit=None, unlined=None, and require_cap_unit ---
    q_ans = {
        "ok": True,
        "data": {
            "items": [
                {
                    "program": "[ap:AAA111]",
                    "queue_key": "[ap:AAA111]",
                    "words": "test",
                    "class": "important",
                    "care": "strict",
                    "unlined": None,
                    "cap_kind": "fraction_of_limit",
                    "cap_value": 0.5,
                    "cap_unit": None,
                }
            ]
        },
    }
    h_ans = {"ok": True, "data": {"items": []}}
    entries = oc_allocator_statements._queue_entries(q_ans, h_ans)
    assert len(entries) == 1
    assert entries[0]["unlined"] is None
    assert entries[0]["bucket"]["cap"]["unit"] is None

    with pytest.raises(ValueError, match="cap_unit is not recorded"):
        oc_allocator_statements.require_cap_unit(entries[0]["bucket"]["cap"])
    with pytest.raises(ValueError, match="cap_unit is not recorded"):
        oc_allocator_statements.require_cap_unit(None)
    with pytest.raises(ValueError, match="cap_unit is not recorded"):
        oc_allocator_statements.require_cap_unit("   ")
    assert oc_allocator_statements.require_cap_unit({"unit": "percent"}) == "percent"

    # --- U6-P1: _ladder_block roles=None, non-dict ValueError, error envelopes ---
    raw_ok = {"ok": True, "data": {"items": []}}
    err_env = {"ok": False, "error": {"code": "unknown_coverage", "message": "boom"}}
    blk_absent = oc_allocator_statements._ladder_block(raw_ok, {"ok": True, "data": {}})
    assert blk_absent["roles"] is None
    blk_none = oc_allocator_statements._ladder_block(raw_ok, {"ok": True, "data": {"roles": None}})
    assert blk_none["roles"] is None
    with pytest.raises(ValueError, match="roles must be a mapping"):
        oc_allocator_statements._ladder_block(raw_ok, {"ok": True, "data": {"roles": ["bad"]}})
    with pytest.raises(RuntimeError, match="boom"):
        oc_allocator_statements._ladder_block(err_env, {"ok": True, "data": {}})
    with pytest.raises(RuntimeError, match="boom"):
        oc_allocator_statements._ladder_block(raw_ok, err_env)

    # --- U6-P1: ladder_policy drops retired cash_routes/no_chinese/company_facing, keeps roles=None / ValueError ---
    pol_absent = oc_allocator_compile.ladder_policy(
        {"seat_ladders": {"core": {"preferred": ["quick-neon-xhigh"]}}, "rules": {"cash_routes": ["quick-neon-xhigh"]}}
    )
    assert "cash_routes" not in pol_absent
    assert "no_chinese" not in pol_absent
    assert pol_absent["roles"] is None
    pol_none = oc_allocator_compile.ladder_policy({"seat_ladders": {}, "roles": None})
    assert pol_none["roles"] is None
    with pytest.raises(ValueError, match="roles must be a mapping"):
        oc_allocator_compile.ladder_policy({"seat_ladders": {}, "roles": "not-a-dict"})

    # --- U6-P1: _jsonable date/datetime serialization intact ---
    assert oc_allocator_compile._jsonable(
        {"d": date(2026, 12, 14), "dt": datetime(2026, 12, 14, 12, 0, tzinfo=timezone.utc)}
    ) == {"d": "2026-12-14", "dt": "2026-12-14T12:00:00+00:00"}

    # --- U6-P2: _items error envelopes refuse mutating paths ---
    with pytest.raises(RuntimeError, match="boom"):
        oc_allocator_queue._items(err_env)
    with pytest.raises(RuntimeError, match="boom"):
        oc_allocator_statements._items(err_env)

    with pytest.raises(RuntimeError, match="boom"):
        oc_allocator_queue._edit_queue(
            None, _ErrorRoom(err_env), "[ap:AAA111]", {"class": "important", "care": "strict"},
            remove=False, before=None, after=None, stamp_hold=True, resume_only=False, now=1000.0,
        )

    with monkeypatch.context() as mp:
        mp.setattr(Room, "allocator_queue", lambda self, **kw: err_env)
        with pytest.raises(RuntimeError, match="boom"):
            asyncio.run(oc_allocator_statements._write_queue(None, "[ap:AAA111]", {"class": "critical"}))

    with monkeypatch.context() as mp:
        mp.setattr(Room, "allocator_ladders", lambda self, **kw: err_env)
        with pytest.raises(RuntimeError, match="boom"):
            asyncio.run(oc_allocator_statements.pin(None, "[ap:AAA111]", "core"))

        class _StubCatalog:
            def __init__(self, directory=None):
                pass

            def resolve(self, entry, *, launch=None):
                return [{"seat": entry, "agent": entry}]

        mp.setattr(oc_allocator_statements, "SeatCatalog", _StubCatalog)
        with pytest.raises(RuntimeError, match="boom"):
            asyncio.run(oc_allocator_statements.never(None, "quick-neon-xhigh", "core"))

    # --- U6-P2: oc_allocator_queue.main loud non-zero exits & move preserves row ---
    rc = oc_allocator_queue.main(["set", "[ap:AAA111]", "--class", "bogus"])
    assert rc == 2 and "class:" in capsys.readouterr().err

    rc = oc_allocator_queue.main(["set", "[ap:AAA111]", "--unlined", "bogus"])
    assert isinstance(rc, int) and rc == 2 and "invalid boolean" in capsys.readouterr().err

    rc = oc_allocator_queue.main(["move", "[ap:AAA111]", "--before", "[ap:MISSING]"])
    assert rc == 2 and "was not found" in capsys.readouterr().err
    # Existing seeded row must still be present (in-place move did not delete first!)
    rows_after_failed_move = _queue_rows_in_default_store()
    assert [r["queue_key"] for r in rows_after_failed_move] == ["[ap:AAA111]"]

    rc = oc_allocator_queue.main([
        "spike", "add", "--for", "[ap:AAA111]", "--from", "2026-12-15T00:00:00Z",
        "--release-by", "2026-12-15T01:00:00Z", "--pace", "not-a-num", "--why", "test",
    ])
    assert rc == 2 and "--pace" in capsys.readouterr().err

    rc = oc_allocator_queue.main([
        "spike", "add", "--for", "[ap:AAA111]", "--from", "bad-ts",
        "--release-by", "2026-12-15T01:00:00Z", "--pace", "0.5", "--why", "test",
    ])
    assert rc == 2 and "--from" in capsys.readouterr().err

    rc = oc_allocator_queue.main([
        "spike", "add", "--for", "[ap:AAA111]", "--from", "2026-12-15T02:00:00Z",
        "--release-by", "2026-12-15T01:00:00Z", "--pace", "0.5", "--why", "test",
    ])
    assert rc == 2 and "strictly after" in capsys.readouterr().err

    rc = oc_allocator_queue.main(["spike", "remove", "99"])
    assert rc == 2 and "not found" in capsys.readouterr().err

    # --- U6-P2: _desired_order dual-anchor and self-anchor ---
    sample_rows = [{"queue_key": "[ap:AAA111]"}, {"queue_key": "[ap:BBB222]"}]
    with pytest.raises(ValueError, match="only one of before or after"):
        oc_allocator_queue._desired_order(sample_rows, "[ap:AAA111]", "[ap:BBB222]", "[ap:BBB222]")
    with pytest.raises(ValueError, match="relative to itself"):
        oc_allocator_queue._desired_order(sample_rows, "[ap:AAA111]", "[ap:AAA111]", None)

    # --- U6-P2: _edit_spikes direct validation edge cases ---
    ok_spikes_room = _ErrorRoom({"ok": True, "data": {"items": []}})
    with pytest.raises(ValueError, match="--from"):
        oc_allocator_queue._edit_spikes(
            None, ok_spikes_room, None,
            {"from": True, "release_by": "2026-12-15T01:00:00Z", "pace": 0.5, "for": ["[ap:AAA111]"]},
            remove=False, now=1000.0,
        )
    with pytest.raises(ValueError, match="--from"):
        oc_allocator_queue._edit_spikes(
            None, ok_spikes_room, None,
            {"from": "not-iso", "release_by": "2026-12-15T01:00:00Z", "pace": 0.5, "for": ["[ap:AAA111]"]},
            remove=False, now=1000.0,
        )
    with pytest.raises(ValueError, match="strictly after"):
        oc_allocator_queue._edit_spikes(
            None, ok_spikes_room, None,
            {"from": "2026-12-15T02:00:00Z", "release_by": "2026-12-15T02:00:00Z", "pace": 0.5, "for": ["[ap:AAA111]"]},
            remove=False, now=1000.0,
        )
    for bad_pace in (True, 0.0, -0.2, 1.5, float("nan"), None):
        with pytest.raises(ValueError, match="--pace"):
            oc_allocator_queue._edit_spikes(
                None, ok_spikes_room, None,
                {"from": "2026-12-15T01:00:00Z", "release_by": "2026-12-15T02:00:00Z",
                 "pace": bad_pace, "for": ["[ap:AAA111]"]},
                remove=False, now=1000.0,
            )
    for bad_idx in (99, 0, True, 1.5, None):
        with pytest.raises(ValueError, match="not found"):
            oc_allocator_queue._edit_spikes(None, ok_spikes_room, bad_idx, {}, remove=True, now=1000.0)

    # --- U6-P2: _show unreadable queue -> exit 2 ---
    with monkeypatch.context() as mp:
        mp.setattr(oc_posture, "read_queue_from_room", lambda: (None, "engine.sqlite3", "boom"))
        args = argparse.Namespace(program=None, json=False, verbose=False)
        assert oc_allocator_queue._show(args) == 2
        assert "boom" in capsys.readouterr().err

    # --- U6-P1: _entry_line shows 'not recorded' rather than defaulting class/care/release_kind ---
    unrecorded_line = oc_allocator_queue._entry_line(
        {"program": "[ap:AAA111]", "rank": 1, "held": True, "hold": "paused"}, 1
    )
    assert "not recorded/not recorded" in unrecorded_line
    assert "held (not recorded: paused)" in unrecorded_line

    # --- U6-P2: oc_allocator_queue.edit propagates all refusals loudly ---
    for exc_to_raise in (
        StateRefused("no_authority", "not holder"),
        ConductorRetiredError("retired"),
        RuntimeError("room boom"),
    ):
        with monkeypatch.context() as mp:
            def _boom(*a, _e=exc_to_raise, **kw):
                raise _e

            mp.setattr(oc_allocator_queue, "_open_alloc", lambda: (_DummyStore(), object(), object()))
            mp.setattr(oc_allocator_queue, "_edit_queue", _boom)
            with pytest.raises(type(exc_to_raise)):
                asyncio.run(oc_allocator_queue.edit(None, "[ap:AAA111]", {"class": "important"}))

    # --- U6-P2: oc_allocator_statements.main flag / StoreError / sqlite3.Error / StateRefused / ConductorRetiredError ---
    rc = oc_allocator_statements.main(["--bogus-flag"])
    assert isinstance(rc, int) and rc == 2
    capsys.readouterr()

    for exc, expected_rc in (
        (StoreError("store boom"), 2),
        (ConflictError("stale version"), 2),
        (sqlite3.OperationalError("db locked"), 2),
        (StateRefused("no_authority", "not holder"), 5),
        (ConductorRetiredError("retired conductor"), 5),
    ):
        with monkeypatch.context() as mp:
            async def _fail_run(_args, _e=exc):
                raise _e

            mp.setattr(oc_allocator_statements, "_run", _fail_run)
            got = oc_allocator_statements.main(["read"])
            assert got == expected_rc
            assert str(exc) in capsys.readouterr().err


def test_five_inputs_cut():
    """LANGUAGE holds only classes/care; the five-input compiler and demand priors are deleted."""
    assert set(oc_allocator_compile.LANGUAGE.keys()) == {"classes", "care"}
    for removed in ("defaults", "tiers", "audit_levels", "audit_add_on"):
        assert removed not in oc_allocator_compile.LANGUAGE
    for deleted_symbol in (
        "DEMAND_LANGUAGE",
        "resolve_demand",
        "compile_programs",
        "compile_from_room",
        "main",
        "rating_tier",
    ):
        assert not hasattr(oc_allocator_compile, deleted_symbol), f"{deleted_symbol} should be deleted"


def test_no_ddl_defaults():
    """Every kept alloc_* table has zero DDL DEFAULT clauses and no inert source columns (honest-pending 6c)."""
    kept_alloc_tables = (
        "alloc_program_policy",
        "alloc_queue",
        "alloc_holds",
        "alloc_hold_blockers",
        "alloc_spikes",
        "alloc_spike_programs",
        "alloc_spike_families",
        "alloc_ladders",
        "alloc_ladder_rungs",
        "alloc_directives",
        "alloc_directive_seats",
        "alloc_global_closures",
    )
    v3_kept_tables = kept_alloc_tables[:-1]

    store = Store.memory()
    try:
        Allocator(store)
        existing = {
            row["name"]
            for row in store.read("SELECT name FROM sqlite_master WHERE type='table' AND name LIKE 'alloc_%'")
        }
        missing = [t for t in v3_kept_tables if t not in existing]
        assert not missing, f"Missing kept v3 alloc_* tables: {missing}"

        ddl_defaults = []
        source_columns = []
        for table in kept_alloc_tables:
            if table not in existing:
                continue
            cols = store.read(f"PRAGMA table_info({table})")
            for col in cols:
                if col["dflt_value"] is not None:
                    ddl_defaults.append((table, col["name"], col["dflt_value"]))
                if table in ("alloc_queue", "alloc_ladders") and col["name"] == "source":
                    source_columns.append((table, col["name"]))

        assert not ddl_defaults, f"Kept alloc_* tables still declare DDL DEFAULT clauses: {ddl_defaults}"
        assert not source_columns, f"Inert source columns still present: {source_columns}"

        # WO-4: unlined and audit_final are nullable in step-4 alloc_queue DDL.
        q_info = {col["name"]: col for col in store.read("PRAGMA table_info(alloc_queue)")}
        assert q_info["unlined"]["notnull"] == 0
        assert q_info["audit_final"]["notnull"] == 0
    finally:
        store.close()


def test_omitted_audit_final_and_unlined_stay_null_and_render_not_recorded(capsys):
    """WO-4: adding a queue row with only --class and --care leaves audit_final/unlined NULL and renders not recorded."""
    from engine.alloc.models import QueueEntry
    from engine.alloc.render import queue_snapshot, render_queue_mirror

    # Dataclass defaults are None (not 0).
    entry_obj = QueueEntry(queue_key="[ap:NUL001]", queue_class="important", care="flexible", state="active")
    assert entry_obj.unlined is None
    assert entry_obj.audit_final is None

    # CLI add with only --class and --care stores NULL in SQLite and Room.
    rc = oc_allocator_queue.main(["add", "[ap:NUL001]", "--class", "important", "--care", "flexible"])
    assert rc == 0
    capsys.readouterr()

    rows = _queue_rows_in_default_store()
    row = next(r for r in rows if r["program"] == "[ap:NUL001]")
    assert row["unlined"] is None
    assert row["audit_final"] is None

    # Explicit 0/1 values still persist as 0/1.
    store = Store.open()
    try:
        alloc = Allocator(store)
        alloc.create_queue_entry(
            row={
                "queue_key": "[ap:EXP001]",
                "program": "[ap:EXP001]",
                "class": "critical",
                "care": "strict",
                "unlined": 0,
                "audit_final": 1,
            }
        )
        room = Room.over(store)
        room_items = {item["program"]: item for item in room.allocator_queue()["items"]}
        assert room_items["[ap:NUL001]"]["unlined"] is None
        assert room_items["[ap:NUL001]"]["audit_final"] is None
        assert room_items["[ap:EXP001]"]["unlined"] == 0
        assert room_items["[ap:EXP001]"]["audit_final"] == 1

        mirror_yaml = render_queue_mirror(queue_snapshot(room))
        nul_block = mirror_yaml.split('program: "[ap:NUL001]"')[1].split("  - program:")[0]
        exp_block = mirror_yaml.split('program: "[ap:EXP001]"')[1].split("  - program:")[0]
        assert "unlined: not recorded" in nul_block
        assert "audit_final: not recorded" in nul_block
        assert "unlined: false" in exp_block
        assert "audit_final: true" in exp_block
    finally:
        store.close()

    # oc_allocator_queue show --verbose displays NULL honestly as not recorded.
    assert oc_allocator_queue.main(["show", "--verbose"]) == 0
    verbose_out = capsys.readouterr().out
    assert "unlined: not recorded" in verbose_out
    assert "audit_final: not recorded" in verbose_out
