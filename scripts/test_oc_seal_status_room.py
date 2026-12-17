"""Unit 7 tests for U7-P7 Room-only oc_seal_status and cache-only read_root."""
from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any

import pytest

from engine.room import Room
from engine.state import schema as state_schema
from engine.store import Store
import oc_seal_status as S


def run(coro):
    return asyncio.run(coro)


def _open_store(tmp_path: Path) -> Store:
    store = Store.open(tmp_path / "engine.sqlite3", create=True)
    state_schema.ensure(store)
    return store


def _seed_program(
    store: Store,
    pid: str,
    *,
    title: str = "Demo Program",
    lifecycle: str | None = "open",
    sealed_at: float | None = None,
) -> None:
    with store.write("state") as tx:
        tx.execute(
            """INSERT INTO programs (
                id, kind, title, started_at, started_by, excluded_families,
                paused_until, stance, stance_note, stance_until, stance_at, stance_by,
                lifecycle, sealed_at, sealed_by, pause_why, pause_ref,
                notes_ap, skyview, brief, project_map
            ) VALUES (
                ?, 'full', ?, 100.0, 'ses_init', NULL,
                NULL, NULL, NULL, NULL, NULL, NULL,
                ?, ?, NULL, NULL, NULL,
                NULL, NULL, NULL, NULL
            )""",
            (pid, title, lifecycle, sealed_at),
        )


class FakeWorkflowy:
    """Cache-only node.scry fake returning configured node dicts or error replies."""

    def __init__(self, responses: dict[str, Any]) -> None:
        self.responses = responses
        self.calls: list[tuple[str, str, dict[str, Any]]] = []

    async def call(self, family: str, verb: str, params: dict[str, Any]) -> str:
        self.calls.append((family, verb, dict(params)))
        assert (family, verb) == ("node", "scry")
        handle = params["root_handle"]
        spec = self.responses.get(handle)
        if spec is None:
            return json.dumps({"success": False, "error": {"code": "not_found", "message": f"missing {handle}"}})
        if isinstance(spec, Exception):
            raise spec
        if callable(spec):
            spec = spec(params)
        return json.dumps(spec)


def test_sealed_now_reads_room_lifecycle_only(tmp_path: Path) -> None:
    store = _open_store(tmp_path)
    try:
        _seed_program(store, "[ap:SEAL01]", lifecycle="sealed", sealed_at=1700000000.0)
        _seed_program(store, "[ap:OPEN01]", lifecycle="open")
        _seed_program(store, "[ap:NULL01]", lifecycle=None)
        room = Room.over(store)

        # Even if legacy note prose claimed sealed or open, Room alone decides.
        state_sealed, detail_sealed = run(S.sealed_now("SEAL01", "program_seal:\n  state: open", None, room=room))
        assert state_sealed == "sealed"
        assert "1700000000" in detail_sealed

        state_open, _ = run(S.sealed_now("OPEN01", "program_seal:\n  state: sealed", None, room=room))
        assert state_open == "open"

        # NULL lifecycle -> unknown (never open).
        state_null, detail_null = run(S.sealed_now("NULL01", room=room))
        assert state_null == "unknown"
        assert "not recorded" in detail_null

        # Absent program -> unknown (never open).
        state_missing, _ = run(S.sealed_now("MISS01", room=room))
        assert state_missing == "unknown"
    finally:
        store.close()

    # Unreadable Room -> unknown (never open).
    class BrokenRoom:
        def program(self, handle: str, *, live: bool = True):
            raise RuntimeError("sqlite disk I/O error")

    state_err, detail_err = run(S.sealed_now("SEAL01", room=BrokenRoom()))
    assert state_err == "unknown"
    assert "sqlite disk I/O error" in detail_err


def test_ancestors_of_refuses_on_error_depth_limit_or_cycle_never_truncates() -> None:
    # 1) Read error raises AncestorReadError (never returns partial chain).
    wf_err = FakeWorkflowy({
        "n1": {"success": True, "root": {"id": "n1", "name": "N1", "note": "", "parent_id": "n_missing"}},
    })
    with pytest.raises(S.AncestorReadError, match="n_missing"):
        run(S.ancestors_of(wf_err, "n1"))

    # 2) Cycle raises AncestorCycleError.
    wf_cycle = FakeWorkflowy({
        "a": {"success": True, "root": {"id": "a", "name": "A", "note": "", "parent_id": "b"}},
        "b": {"success": True, "root": {"id": "b", "name": "B", "note": "", "parent_id": "a"}},
    })
    with pytest.raises(S.AncestorCycleError, match="a"):
        run(S.ancestors_of(wf_cycle, "a"))

    # 3) Depth limit overflow raises AncestorDepthLimitError instead of silently truncating.
    wf_deep = FakeWorkflowy({
        "c1": {"success": True, "root": {"id": "c1", "name": "C1", "note": "", "parent_id": "c2"}},
        "c2": {"success": True, "root": {"id": "c2", "name": "C2", "note": "", "parent_id": "c3"}},
        "c3": {"success": True, "root": {"id": "c3", "name": "C3", "note": "", "parent_id": "c4"}},
        "c4": {"success": True, "root": {"id": "c4", "name": "C4", "note": "", "parent_id": None}},
    })
    with pytest.raises(S.AncestorDepthLimitError, match="exceeded limit 2"):
        run(S.ancestors_of(wf_deep, "c1", limit=2))

    # Clean chain within limit succeeds in nearest-first order.
    assert run(S.ancestors_of(wf_deep, "c1", limit=10)) == ["c1", "c2", "c3", "c4"]


def test_unsealed_refuses_unreadable_under_and_seals_dock_never_empty_list(tmp_path: Path) -> None:
    store = _open_store(tmp_path)
    try:
        _seed_program(store, "[ap:OPEN01]", title="Alpha", lifecycle="open")
        room = Room.over(store)

        # 1) Unreadable --under refuses ok=False with under_handle_unreadable (never ok=True, programs=[]).
        wf_missing_under = FakeWorkflowy({
            "[ap:OPEN01]": {"success": True, "root": {"id": "u-open", "name": "Alpha", "note": "", "parent_id": "u-parent"}},
            "u-parent": {"success": True, "root": {"id": "u-parent", "name": "Parent", "note": "", "parent_id": None}},
        })
        res_under = run(S.unsealed(wf_missing_under, under=["u-missing"], room=room))
        assert res_under["ok"] is False
        assert res_under["error"] == "under_handle_unreadable"

        # 2) Unreadable seals_dock refuses ok=False with seals_dock_unreadable (never coerces chain=[]).
        wf_missing_seals = FakeWorkflowy({
            "[ap:OPEN01]": {"success": True, "root": {"id": "u-open", "name": "Alpha", "note": "", "parent_id": "u-parent"}},
            "u-parent": {"success": True, "root": {"id": "u-parent", "name": "Parent", "note": "", "parent_id": None}},
        })
        res_seals = run(S.unsealed(wf_missing_seals, under=["u-parent"], seals_dock="u-missing-seals", room=room))
        assert res_seals["ok"] is False
        assert res_seals["error"] == "seals_dock_unreadable"

        # 3) Readable --under and seals_dock inside --under emits warning and ok=True.
        wf_ok = FakeWorkflowy({
            "[ap:OPEN01]": {"success": True, "root": {"id": "u-open", "name": "Alpha", "note": "", "parent_id": "u-parent"}},
            "u-parent": {"success": True, "root": {"id": "u-parent", "name": "Parent", "note": "", "parent_id": None}},
            "u-seals": {"success": True, "root": {"id": "u-seals", "name": "Seals", "note": "", "parent_id": "u-parent"}},
        })
        res_ok = run(S.unsealed(wf_ok, under=["u-parent"], seals_dock="u-seals", room=room))
        assert res_ok["ok"] is True
        assert [p["core"] for p in res_ok["programs"]] == ["OPEN01"]
        assert any("Seals of archived programs" in w for w in res_ok["warnings"])
    finally:
        store.close()


def test_no_session_star_counts_or_root_cache() -> None:
    deleted_names = (
        "session_star_counts",
        "parse_root",
        "pause_hold",
        "record_finished",
        "seal_notes",
        "card_verdict",
        "status_word",
        "marked_quick",
        "_typed_pause_probe",
        "_extract_archive_provenance",
        "oc_seal_ledger",
    )
    for name in deleted_names:
        assert not hasattr(S, name), f"{name} must be deleted from oc_seal_status"
    import inspect

    sig = inspect.signature(S.unsealed)
    assert "changed_since" not in sig.parameters
    assert "root_cache" not in sig.parameters


def test_read_root_reports_archived_flag_without_ch_p_16_provenance() -> None:
    removed_keys = (
        "archive_file",
        "archive_root",
        "archive_handle",
        "archive_uuid",
        "archive_verification_error",
    )
    wf = FakeWorkflowy({
        # Standalone archived disclosure.
        "[ap:ARCH01]": {
            "success": True,
            "root": {"id": "uuid-arch-1", "name": "Standalone", "note": "", "parent_id": "p0"},
            "archived": [
                {
                    "handle": "[ap:ARCH01]",
                    "uuid": "uuid-arch-1",
                    "archive_file": "E:\\Library\\workflowy\\standalone.json",
                    "archive_root": "uuid-arch-1",
                }
            ],
        },
        # Archived disclosure flagged via archive_warning alone (no CH-P-16 archive_verification_error).
        "[ap:ARCH02]": {
            "success": True,
            "root": {"id": "uuid-arch-2", "name": "WarnOnly", "note": "", "parent_id": None},
            "archive_warning": "archived read-only",
        },
        # Live root.
        "[ap:LIVE01]": {
            "success": True,
            "root": {"id": "uuid-live-1", "name": "Live", "note": "hi", "parent_id": "p0"},
        },
        # Transient error.
        "[ap:TRAN01]": {
            "success": False,
            "error": {"code": "operation_failed", "message": "temporary daemon error"},
        },
    })

    standalone = run(S.read_root(wf, "[ap:ARCH01]"))
    assert standalone["error"] is None
    assert standalone["archived"] is True
    assert standalone["id"] == "uuid-arch-1"
    for key in removed_keys:
        assert key not in standalone

    warn_only = run(S.read_root(wf, "[ap:ARCH02]"))
    assert warn_only["error"] is None
    assert warn_only["archived"] is True
    assert warn_only["id"] == "uuid-arch-2"
    for key in removed_keys:
        assert key not in warn_only

    live = run(S.read_root(wf, "[ap:LIVE01]"))
    assert live["error"] is None
    assert live["archived"] is False
    for key in removed_keys:
        assert key not in live

    missing = run(S.read_root(wf, "[ap:MISS01]"))
    assert missing["error"] == "unreadable"
    assert missing["archived"] is None
    for key in removed_keys:
        assert key not in missing

    transient = run(S.read_root(wf, "[ap:TRAN01]"))
    assert transient["error"] == "transient"
    assert transient["archived"] is None
    for key in removed_keys:
        assert key not in transient
