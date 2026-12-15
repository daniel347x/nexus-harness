"""Unit 2 checkpoint 2c-hooks tests for X21 (X-13 halt-time delivery gate registration & Room.halt_recovery_session).

Private temporary / in-memory SQLite stores only.
"""
from __future__ import annotations

from pathlib import Path
import sys
import types
from typing import Any

import pytest

from engine import identity
from engine.room import Room
from engine.state import VALID_EXTENSION_INTERFACES, schema as state_schema, start_write_modules
from engine.store import Store


def _reg_mod(monkeypatch: pytest.MonkeyPatch, name: str, attrs: dict[str, Any]) -> None:
    mod = types.ModuleType(name)
    for k, v in attrs.items():
        setattr(mod, k, v)
    monkeypatch.setitem(sys.modules, name, mod)


def test_x21_admitted_in_valid_interfaces_and_load_extension_fillers(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """X21 is admitted in VALID_EXTENSION_INTERFACES, loaded via load_extension_fillers(), and start_write_modules() admits operations."""
    assert "X21" in VALID_EXTENSION_INTERFACES

    seen: list[str] = []

    def _x21(tx: Any, **kw: Any) -> bool:
        seen.append(kw.get("session_id", ""))
        return True

    mod_name = "_test_2ch_x21_f8"
    _reg_mod(
        monkeypatch,
        mod_name,
        {"make_f8": lambda ctx: {"X1": lambda tx, **kw: None, "X21": _x21}},
    )
    cfg = tmp_path / "x21.toml"
    cfg.write_text(
        "message_key_families = []\n\n"
        '[[extension_fillers]]\n'
        'piece = "F8"\n'
        f'factory = "{mod_name}:make_f8"\n'
        'interfaces = ["X1", "X21"]\n'
        'store_modules = ["operations"]\n',
        encoding="utf-8",
    )
    monkeypatch.setattr(identity, "DEFAULT_OWNERSHIP_CONFIG", cfg)

    exts = identity.load_extension_fillers()
    assert exts.get_hook("F8", "X21") is _x21
    assert exts.store_modules_for("F8", "X1") == frozenset({"operations"})
    assert exts.store_modules_for("F8", "X21") == frozenset({"operations"})
    hooks = exts.hooks_for("X21")
    assert len(hooks) == 1 and hooks[0][0] == "F8"
    assert hooks[0][1](None, session_id="ses_rec_1") is True
    assert seen == ["ses_rec_1"]

    # start_write_modules() admits 'operations' for F8's X1 halt_recovery_sessions write during sessions.start.
    assert start_write_modules() == ("operations", "state")


def test_room_halt_recovery_session_pk_lookup_validation_and_unknown_coverage(tmp_path: Path) -> None:
    """Room.halt_recovery_session returns unknown_coverage when absent, validates args, and reads PK rows cleanly."""
    store = Store.memory()
    state_schema.ensure(store)
    room = Room(store)
    try:
        # Absent table -> native unknown_coverage with zero _has_table probe.
        res_absent = room.halt_recovery_session("inc-001", "ses_rec_1")
        assert res_absent["ok"] is False
        assert res_absent["code"] == "unknown_coverage"

        # Argument validation fires before SQL.
        assert room.halt_recovery_session("", "ses_rec_1")["code"] == "invalid_argument"
        assert room.halt_recovery_session("inc-001", "")["code"] == "invalid_argument"
        assert room.halt_recovery_session("   ", "ses_rec_1")["code"] == "invalid_argument"
        assert room.halt_recovery_session("inc-001", None)["code"] == "invalid_argument"  # type: ignore[arg-type]

        # Seed halt_recovery_sessions in operations module.
        with store.write("operations") as tx:
            tx.execute(
                "CREATE TABLE halt_recovery_sessions ("
                "incident_id TEXT NOT NULL, "
                "session_id TEXT NOT NULL, "
                "granted_by TEXT NOT NULL, "
                "granted_at REAL NOT NULL, "
                "PRIMARY KEY(incident_id, session_id))"
            )
            tx.execute(
                "INSERT INTO halt_recovery_sessions(incident_id, session_id, granted_by, granted_at) "
                "VALUES ('inc-001', 'ses_rec_1', 'mgr_primary', 1234.5)"
            )

        hit = room.halt_recovery_session("inc-001", "ses_rec_1")
        assert hit["ok"] is True
        assert hit["data"] == {
            "incident_id": "inc-001",
            "session_id": "ses_rec_1",
            "granted_by": "mgr_primary",
            "granted_at": 1234.5,
        }

        miss = room.halt_recovery_session("inc-001", "ses_other")
        assert miss["ok"] is False
        assert miss["code"] == "not_found"

        # Works inside an open Store.write('state') tx via tx=tx.
        with store.write("state") as tx:
            in_tx = room.halt_recovery_session("inc-001", "ses_rec_1", tx=tx)
            assert in_tx["ok"] is True and in_tx["data"]["granted_by"] == "mgr_primary"
    finally:
        store.close()
