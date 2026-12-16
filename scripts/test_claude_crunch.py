"""Unit 6 6f (U6-P12): rebuilt claude_crunch over Room.allocator_ladders with zero retired file and loud Room errors."""
from __future__ import annotations

import json
from pathlib import Path
import sys

import pytest

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

import claude_crunch  # noqa: E402
from engine.alloc import Allocator  # noqa: E402
from engine.room import Room  # noqa: E402
from engine.state import schema as state_schema  # noqa: E402
from engine.store import Store, StoreError  # noqa: E402

PAGE = {
    "boom_answerers": {"preferred": ["opus55-xhigh"], "acceptable": [], "last_resort": ["sol61-xhigh"]},
    "boom_gatherers": {
        "preferred": ["grok47sub-xhigh"],
        "acceptable": ["glm54sub-max"],
        "last_resort": [],
        "roles": ["gatherer"],
    },
    "helpers": {"preferred": ["ds41go-flash"]},
}
OVERLAY = {
    "boom_answerers": {"preferred": ["sol61-xhigh"]},
    "boom_gatherers": {
        "preferred": ["glm54sub-max"],
        "acceptable": ["ds41opendesign-flash", "ds41go-flash"],
    },
}


def _setup_store() -> Store:
    store = Store.memory()
    state_schema.ensure(store)
    Allocator(store)
    with store.write("state") as tx:
        tx.execute(
            """
            INSERT INTO sessions
                (id, engine, program, role, seat, holds_seat, generation, covered_seq, close_on_done)
            VALUES ('ses_primary', 'opencode', NULL, 'manager', 'role:primary', 1, 1, 0, 0)
            """
        )
    return store


def _seed_ladders(store: Store, ladders: dict, *, scope_kind: str = "crunch_overlay", scope_key: str = "boom", enabled: int = 1) -> None:
    alloc = Allocator(store)
    env = {"OPENCODE_SESSION_ID": "ses_primary"}
    for name, tiers in ladders.items():
        ladder_id = f"{scope_kind}:{scope_key}:{name}"
        rows = []
        for tier, seats in tiers.items():
            listed = [seats] if isinstance(seats, str) else list(seats)
            rows.extend(
                {"ladder_id": ladder_id, "tier": tier, "ordinal": ordinal, "agent": seat}
                for ordinal, seat in enumerate(listed)
            )
        alloc.create_ladder(
            row={
                "ladder_id": ladder_id,
                "scope_kind": scope_kind,
                "scope_key": scope_key,
                "ladder_name": name,
                "roles_json": ["implementer"],
                "enabled": enabled,
                "pinned": 0,
            },
            rungs=rows,
            env=env,
        )


def test_retired_file_not_read_and_boom_overlay_fails_loudly(tmp_path, monkeypatch):
    """Locked 6f: retired claude-crunch.json interface is deleted; store/Room failures raise loudly, never returning page."""
    # 1. Retired file attributes & functions are deleted whole.
    for retired in ("FILE", "SOURCE", "_published", "_read", "policy", "sealed_model", "desk_reports_auto", "source"):
        assert not hasattr(claude_crunch, retired), f"claude_crunch.{retired} must be deleted"

    # 2. A stray config/claude-crunch.json on disk is never read or applied.
    retired_file = tmp_path / "config" / "claude-crunch.json"
    retired_file.parent.mkdir(parents=True)
    retired_file.write_text(
        json.dumps({"seat_ladders": {"helpers": {"preferred": ["deprecated-file-rung"]}}, "desk_reports_auto": False}),
        encoding="utf-8",
    )

    store = _setup_store()
    try:
        out = claude_crunch.ladders(PAGE, room=Room.over(store))
        assert out == PAGE
        assert "deprecated-file-rung" not in json.dumps(out)
    finally:
        store.close()

    # 3. Uninitialized store (missing alloc_ladders table -> Room unknown_coverage) raises StoreError loudly.
    bare_store = Store.memory()
    try:
        with pytest.raises(StoreError, match="unknown_coverage"):
            claude_crunch.ladders(PAGE, room=Room.over(bare_store))
        with pytest.raises(StoreError, match="unknown_coverage"):
            claude_crunch._has_boom_overlay(room=Room.over(bare_store))
        with pytest.raises(StoreError, match="unknown_coverage"):
            claude_crunch._boom_ladders(room=Room.over(bare_store))
    finally:
        bare_store.close()

    # 4. Store open error propagates loudly (never swallowed into page, None, or False).
    def broken_open(*_args, **_kwargs):
        raise StoreError("store unavailable")

    monkeypatch.setattr(Room, "open", classmethod(broken_open))
    with pytest.raises(StoreError, match="store unavailable"):
        claude_crunch.ladders(PAGE)
    with pytest.raises(StoreError, match="store unavailable"):
        claude_crunch._has_boom_overlay()

    # 5. Error envelope on resolved=True raises loudly rather than returning page or None.
    class FailingResolvedRoom:
        def allocator_ladders(self, *, overlay_scope=None, resolved=False, **_kw):
            if not resolved:
                return {
                    "ok": True,
                    "items": [{"scope_kind": "crunch_overlay", "scope_key": "boom", "enabled": 1}],
                    "error": None,
                }
            return {
                "ok": False,
                "code": "unknown_coverage",
                "message": "boom resolve failed",
                "error": {"code": "unknown_coverage", "message": "boom resolve failed"},
            }

    with pytest.raises(StoreError, match="unknown_coverage"):
        claude_crunch.ladders(PAGE, room=FailingResolvedRoom())


def test_clean_ok_true_with_zero_enabled_boom_overlay_returns_page_unchanged():
    """Clean ok=True with zero enabled crunch_overlay:boom rows (including global or disabled boom rows) keeps page."""
    store = _setup_store()
    try:
        room = Room.over(store)
        assert claude_crunch.ladders(PAGE, room=room) == PAGE
        assert claude_crunch.ladders(None, room=room) == {}

        # Global ladder alone is not a boom overlay.
        _seed_ladders(store, {"helpers": {"preferred": ["sol61-xhigh"]}}, scope_kind="global", scope_key="*", enabled=1)
        assert claude_crunch.ladders(PAGE, room=room) == PAGE

        # Disabled crunch_overlay:boom row is not active.
        _seed_ladders(store, OVERLAY, scope_kind="crunch_overlay", scope_key="boom", enabled=0)
        assert claude_crunch._has_boom_overlay(room=room) is False
        assert claude_crunch.ladders(PAGE, room=room) == PAGE
    finally:
        store.close()


def test_enabled_boom_overlay_merges_three_tiers_only_without_company_facing():
    """Enabled crunch_overlay:boom replaces strictly preferred/acceptable/last_resort and emits zero company_facing tier."""
    store = _setup_store()
    try:
        _seed_ladders(store, OVERLAY, scope_kind="crunch_overlay", scope_key="boom", enabled=1)
        out = claude_crunch.ladders(PAGE, room=Room.over(store))

        assert out["boom_answerers"] == {"preferred": ["sol61-xhigh"], "acceptable": [], "last_resort": []}
        assert out["boom_gatherers"] == {
            "roles": ["gatherer"],
            "preferred": ["glm54sub-max"],
            "acceptable": ["ds41opendesign-flash", "ds41go-flash"],
            "last_resort": [],
        }
        assert "company_facing" not in out["boom_gatherers"]
        assert "company_facing" not in out["boom_answerers"]
        assert out["helpers"] == PAGE["helpers"]
        # Input page is never mutated.
        assert PAGE["boom_answerers"]["preferred"] == ["opus55-xhigh"]
    finally:
        store.close()


def test_ladders_default_room_open_and_close_on_private_store():
    """Default room=None opens private conftest Room.open(), reads enabled overlay, and closes cleanly."""
    with Store.open(create=True) as store:
        state_schema.ensure(store)
        Allocator(store)
        with store.write("state") as tx:
            tx.execute(
                """
                INSERT INTO sessions
                    (id, engine, program, role, seat, holds_seat, generation, covered_seq, close_on_done)
                VALUES ('ses_primary', 'opencode', NULL, 'manager', 'role:primary', 1, 1, 0, 0)
                """
            )
        _seed_ladders(store, OVERLAY, scope_kind="crunch_overlay", scope_key="boom", enabled=1)

    out = claude_crunch.ladders(PAGE)
    assert out["boom_answerers"]["preferred"] == ["sol61-xhigh"]
    assert out["boom_gatherers"]["preferred"] == ["glm54sub-max"]
