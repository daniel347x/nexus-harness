"""Contract tests for Unit 6 WO-1: Room-backed allocator mirrors, loud error propagation, and strict roles_json."""
from __future__ import annotations

import asyncio
from pathlib import Path
import sys

import pytest

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

from engine.alloc import Allocator, CoverageError, render as alloc_render  # noqa: E402
from engine.room import Room  # noqa: E402
from engine.state import schema as state_schema  # noqa: E402
from engine.store import Store  # noqa: E402
import oc_room  # noqa: E402


P1 = "[ap:MIR001]"
P2 = "[ap:MIR002]"


class _StubWorkflowy:
    """In-memory Workflowy double capturing mirror edits without any network or daemon contact."""

    def __init__(self, *, fail: Exception | None = None):
        self.fail = fail
        self.edits: list[tuple[str, str]] = []
        self.entered = False

    async def __aenter__(self):
        self.entered = True
        return self

    async def __aexit__(self, *_):
        return False

    async def edit_note(self, handle: str, *, note: str):
        if self.fail is not None:
            raise self.fail
        self.edits.append((handle, note))
        return {"success": True}


class _RecordingRoom(Room):
    """Real Room subclass that records which Room.allocator_* methods were invoked (proving zero direct SQL)."""

    def __init__(self, store: Store, *, overrides: dict | None = None):
        super().__init__(store)
        self._overrides = dict(overrides or {})
        self.calls: list[tuple[str, dict]] = []

    def allocator_queue(self, **kwargs):
        self.calls.append(("allocator_queue", kwargs))
        if "allocator_queue" in self._overrides:
            return self._overrides["allocator_queue"]
        return super().allocator_queue(**kwargs)

    def allocator_holds(self, **kwargs):
        self.calls.append(("allocator_holds", kwargs))
        if "allocator_holds" in self._overrides:
            return self._overrides["allocator_holds"]
        return super().allocator_holds(**kwargs)

    def allocator_spikes(self, **kwargs):
        self.calls.append(("allocator_spikes", kwargs))
        if "allocator_spikes" in self._overrides:
            return self._overrides["allocator_spikes"]
        return super().allocator_spikes(**kwargs)

    def allocator_ladders(self, **kwargs):
        self.calls.append(("allocator_ladders", kwargs))
        if "allocator_ladders" in self._overrides:
            return self._overrides["allocator_ladders"]
        return super().allocator_ladders(**kwargs)


def _seed_store(store: Store) -> Allocator:
    state_schema.ensure(store)
    alloc = Allocator(store)
    with store.write("state") as tx:
        for pid in (P1, P2):
            tx.execute(
                "INSERT INTO programs (id, kind, title, lifecycle, excluded_families) "
                "VALUES (?, 'full', ?, 'open', '[]')",
                (pid, f"Program {pid}"),
            )
        tx.execute(
            "INSERT INTO sessions (id, engine, program, role, seat, holds_seat, covered_seq, close_on_done) "
            "VALUES ('ses_primary', 'opencode', NULL, 'manager', 'role:primary', 1, 0, 0)"
        )
    env = {"OPENCODE_SESSION_ID": "ses_primary"}
    alloc.create_queue_entry(
        row={"queue_key": P1, "program": P1, "words": "first", "class": "critical", "care": "strict", "sort_order": 0},
        env=env,
        now=1000.0,
    )
    alloc.create_queue_entry(
        row={
            "queue_key": P2,
            "program": P2,
            "words": "second",
            "class": "important",
            "care": "flexible",
            "unlined": 1,
            "audit_final": 0,
            "lines_fixed": 2,
            "demand_lines": 3,
            "share": 0.5,
            "sort_order": 1,
        },
        env=env,
        now=1001.0,
    )
    alloc.create_hold(
        row={
            "hold_id": "hold-mir-1",
            "queue_key": P1,
            "program": P1,
            "release_kind": "sealed",
            "reason_text": "waiting on P2",
        },
        blockers=[P2],
        env=env,
        now=1002.0,
    )
    alloc.create_spike(
        row={
            "spike_id": "spk-mir-1",
            "label": "wave burst",
            "starts_at": 1000.0,
            "release_by": 2000.0,
            "pace": 0.75,
            "state": "pending",
            "note": "heavy build",
        },
        programs=[P1],
        families=["claude"],
        env=env,
        now=1003.0,
    )
    alloc.create_ladder(
        row={
            "ladder_id": "global:core",
            "scope_kind": "global",
            "scope_key": "*",
            "ladder_name": "core",
            "roles_json": ["implementer", "auditor"],
            "enabled": 1,
            "pinned": 0,
        },
        rungs=[
            {"tier": "preferred", "ordinal": 0, "agent": "quick-neon-xhigh"},
            {"tier": "preferred", "ordinal": 1, "agent": "quick-banned", "banned": 1},
            {"tier": "acceptable", "ordinal": 0, "agent": "quick-sol61-high"},
        ],
        env=env,
        now=1004.0,
    )
    alloc.create_ladder(
        row={
            "ladder_id": "prog:p1:core",
            "scope_kind": "program",
            "scope_key": P1,
            "ladder_name": "core",
            "roles_json": ["implementer"],
            "enabled": 1,
            "pinned": 0,
        },
        rungs=[{"tier": "preferred", "ordinal": 0, "agent": "quick-opus55-high"}],
        env=env,
        now=1005.0,
    )
    return alloc


def test_mirrors_read_strictly_through_room():
    """queue_snapshot, ladders_snapshot, and sync_*_mirror take a Room directly and never query SQLite directly."""
    render_src = (HERE / "engine" / "alloc" / "render.py").read_text(encoding="utf-8")
    assert "store.read(" not in render_src
    assert "SELECT " not in render_src
    assert "_queue_snapshot" not in render_src
    assert "_ladders_snapshot" not in render_src
    assert "_as_room" not in render_src

    store = Store.memory()
    try:
        _seed_store(store)
        rec = _RecordingRoom(store)

        q_snap = alloc_render.queue_snapshot(rec)
        assert [name for name, _ in rec.calls] == ["allocator_queue", "allocator_holds", "allocator_spikes"]
        assert [row["program"] for row in q_snap["queue"]] == [P1, P2]
        assert q_snap["blockers"] == {"hold-mir-1": [P2]}
        assert q_snap["spike_programs"] == {"spk-mir-1": [P1]}
        assert q_snap["spike_families"] == {"spk-mir-1": ["claude"]}

        q_yaml = alloc_render.render_queue_mirror(q_snap)
        assert f'program: "{P1}"' in q_yaml
        assert "unlined: not recorded" in q_yaml
        assert "audit_final: not recorded" in q_yaml
        assert "lines_fixed: not recorded" in q_yaml
        assert "demand_lines: not recorded" in q_yaml
        assert "share: not recorded" in q_yaml
        assert f'release: "sealed {P2}"' in q_yaml
        # P2 explicitly recorded values:
        assert "unlined: true" in q_yaml
        assert "audit_final: false" in q_yaml
        assert "lines_fixed: 2" in q_yaml
        assert "demand_lines: 3" in q_yaml
        assert "share: 0.5" in q_yaml

        rec.calls.clear()
        l_snap = alloc_render.ladders_snapshot(rec)
        assert [name for name, _ in rec.calls] == ["allocator_ladders"]
        # Global ladders only (program-scoped ladder excluded from global mirror).
        assert [row["ladder_id"] for row in l_snap["ladders"]] == ["global:core"]
        l_yaml = alloc_render.render_ladders_mirror(l_snap)
        assert "core:" in l_yaml
        assert 'roles: ["implementer", "auditor"]' in l_yaml
        assert 'preferred: ["quick-neon-xhigh"]' in l_yaml
        assert "quick-banned" not in l_yaml
        assert 'acceptable: ["quick-sol61-high"]' in l_yaml

        # sync_queue_mirror & sync_ladders_mirror take a Room directly (callers holding a Store call Room.over).
        wf = _StubWorkflowy()
        res_q = asyncio.run(alloc_render.sync_queue_mirror(rec, wf))
        res_l = asyncio.run(alloc_render.sync_ladders_mirror(Room.over(store), wf))
        assert res_q["mirror_synced"] is True and res_q["handle"] == alloc_render.MIRROR_HANDLES["queue"]
        assert res_l["mirror_synced"] is True and res_l["handle"] == alloc_render.MIRROR_HANDLES["ladders"]
        assert len(wf.edits) == 2

        # A raw Store is never silently duck-typed or wrapped into a Room.
        with pytest.raises(AttributeError):
            alloc_render.queue_snapshot(store)
        with pytest.raises(AttributeError):
            alloc_render.ladders_snapshot(store)
        with pytest.raises(AttributeError):
            asyncio.run(alloc_render.sync_queue_mirror(store, wf))
        with pytest.raises(AttributeError):
            asyncio.run(alloc_render.sync_ladders_mirror(store, wf))
        assert len(wf.edits) == 2
    finally:
        store.close()


def test_room_error_envelopes_fail_loudly_without_pushing():
    """Any Room error envelope (e.g. unknown_coverage) raises CoverageError loudly and never calls Workflowy."""
    store = Store.memory()
    try:
        _seed_store(store)
        err_env = {
            "ok": False,
            "code": "unknown_coverage",
            "message": "alloc tables unreadable",
            "error": {"code": "unknown_coverage", "message": "alloc tables unreadable"},
        }
        for failing_method in ("allocator_queue", "allocator_holds", "allocator_spikes"):
            rec = _RecordingRoom(store, overrides={failing_method: err_env})
            wf = _StubWorkflowy()
            with pytest.raises(CoverageError, match="unknown_coverage"):
                asyncio.run(alloc_render.sync_queue_mirror(rec, wf))
            assert wf.edits == []

        rec_l = _RecordingRoom(store, overrides={"allocator_ladders": err_env})
        wf_l = _StubWorkflowy()
        with pytest.raises(CoverageError, match="unknown_coverage"):
            asyncio.run(alloc_render.sync_ladders_mirror(rec_l, wf_l))
        assert wf_l.edits == []
    finally:
        store.close()


def test_missing_alloc_tables_fail_closed_through_room():
    """An uninitialized store without alloc_* tables fails loudly through Room's unknown_coverage envelope."""
    store = Store.memory()
    try:
        room = Room.over(store)
        wf = _StubWorkflowy()
        with pytest.raises(CoverageError, match="unknown_coverage"):
            alloc_render.queue_snapshot(room)
        with pytest.raises(CoverageError, match="unknown_coverage"):
            alloc_render.ladders_snapshot(room)
        with pytest.raises(CoverageError, match="unknown_coverage"):
            asyncio.run(alloc_render.sync_queue_mirror(room, wf))
        assert wf.edits == []
    finally:
        store.close()


def test_render_ladders_mirror_refuses_malformed_roles_json():
    """Malformed or missing roles_json raises loudly instead of silently becoming []."""
    for bad_ladder in (
        {"ladder_id": "global:bad", "ladder_name": "bad", "roles_json": "{not-json", "version": 1},
        {"ladder_id": "global:empty", "ladder_name": "empty", "roles_json": "", "version": 1},
        {"ladder_id": "global:obj", "ladder_name": "obj", "roles_json": "{}", "version": 1},
        {"ladder_id": "global:missing", "ladder_name": "missing", "version": 1},
    ):
        with pytest.raises(ValueError, match="roles_json"):
            alloc_render.render_ladders_mirror({"ladders": [bad_ladder], "rungs": []})


def test_sync_refuses_inside_open_sqlite_transaction():
    """HTTP mirror sync never executes inside an open SQLite write transaction."""
    store = Store.memory()
    try:
        _seed_store(store)
        room = Room.over(store)
        wf = _StubWorkflowy()
        with store.write("alloc"):
            with pytest.raises(RuntimeError, match="SQLite transaction"):
                asyncio.run(alloc_render.sync_queue_mirror(room, wf))
        assert wf.edits == []
    finally:
        store.close()


def test_oc_room_export_mirrors_uses_room_and_propagates_errors():
    """oc_room._export_mirrors covers dry-run, Room-backed sync, Room unknown_coverage, and Workflowy push errors."""
    store = Store.memory()
    try:
        _seed_store(store)
        room = Room.over(store)

        dry = oc_room._export_mirrors(room, {"page": "both", "dry_run": True})
        assert dry["ok"] is True
        assert dry["data"]["dry_run"] is True
        assert dry["data"]["pages"] == ["queue", "ladders"]
        assert "allocator_queue:" in dry["data"]["texts"]["queue"]
        assert "seat_ladders:" in dry["data"]["texts"]["ladders"]

        wf = _StubWorkflowy()
        res = oc_room._export_mirrors(room, {"page": "both"}, wf_factory=lambda: wf)
        assert res["ok"] is True
        assert wf.entered is True
        assert [h for h, _ in wf.edits] == [
            alloc_render.MIRROR_HANDLES["queue"],
            alloc_render.MIRROR_HANDLES["ladders"],
        ]

        # Workflowy push failure reports mirror_sync_failed loudly.
        wf_fail = _StubWorkflowy(fail=RuntimeError("wf offline"))
        res_fail = oc_room._export_mirrors(room, {"page": "queue"}, wf_factory=lambda: wf_fail)
        assert res_fail["ok"] is False
        assert res_fail["code"] == "mirror_sync_failed"
        assert "wf offline" in res_fail["message"]
    finally:
        store.close()

    # Missing alloc tables propagate unknown_coverage without opening wf_factory.
    bare = Store.memory()
    try:
        bare_room = Room.over(bare)
        opened = False

        def _never_open():
            nonlocal opened
            opened = True
            return _StubWorkflowy()

        dry_err = oc_room._export_mirrors(bare_room, {"page": "both", "dry_run": True})
        assert dry_err["ok"] is False
        assert dry_err["code"] == "unknown_coverage"

        sync_err = oc_room._export_mirrors(bare_room, {"page": "both"}, wf_factory=_never_open)
        assert sync_err["ok"] is False
        assert sync_err["code"] == "unknown_coverage"
        assert opened is False
    finally:
        bare.close()
