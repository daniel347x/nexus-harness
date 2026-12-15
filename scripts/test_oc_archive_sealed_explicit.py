"""Unit 7 checkpoint 7c+7d tests for U7-P4 explicit oc_archive_sealed."""
from __future__ import annotations

import asyncio
import hashlib
import json
from pathlib import Path
from typing import Any

import pytest

from engine.mark import schema as mark_schema
from engine.room import Room
from engine.state import schema as state_schema
from engine.store import Store
import oc_archive_sealed as S
import oc_export


PROG = "[ap:SEAL01]"


def run(coro):
    return asyncio.run(coro)


def _open_store(tmp_path: Path) -> Store:
    store = Store.open(tmp_path / "engine.sqlite3")
    state_schema.ensure(store)
    mark_schema.ensure(store)
    return store


def _seed_program(
    store: Store,
    pid: str = PROG,
    *,
    title: str = "Sealed Program",
    lifecycle: str | None = "sealed",
    sealed_at: float | None = 1700000000.0,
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
                ?, ?, 'ses_init', NULL, NULL,
                NULL, NULL, NULL, NULL
            )""",
            (pid, title, lifecycle, sealed_at),
        )


def _seed_keep_mark(store: Store, pid: str = PROG) -> None:
    with store.write("mark") as tx:
        tx.execute(
            "INSERT INTO mark_marks(subject, kind, value, meta_json, set_at, cleared_at, version) "
            "VALUES (?, 'keep', '', '{}', 100.0, NULL, 1)",
            (f"program:{pid}",),
        )


def _seed_primary(store: Store, sid: str = "cc-33333333-3333-3333-3333-333333333331") -> dict[str, str]:
    secret = "sealed-secret"
    sha = hashlib.sha256(secret.encode("utf-8")).hexdigest()
    with store.write("state") as tx:
        tx.execute(
            """INSERT INTO sessions (
                id, engine, program, socket, parent, role,
                model, requested_model, requested_ladder, requested_rung,
                generation, pid, pid_start, boot_id, binding_sha256,
                spool, read_offset, seat, seat_number, holds_seat, seat_input,
                covered_seq, stop_kind, stopped_at,
                context_tokens, context_window, context_at,
                started_at, started_by_job, close_requested_at, close_requested_by,
                engine_session_id, program_kind, transcript_path, run_dir, run_scope,
                drained_generation, close_on_done, label, excluded_families, prompt_source
            ) VALUES (
                ?, 'claude', NULL, NULL, NULL, 'manager',
                'm', NULL, NULL, NULL,
                1, 100, 200, 'boot-1', ?,
                NULL, NULL, 'role:primary', 1, 1, NULL,
                0, NULL, NULL,
                NULL, NULL, NULL,
                100.0, NULL, NULL, NULL,
                NULL, NULL, NULL, NULL, NULL,
                NULL, 0, NULL, NULL, NULL
            )""",
            (sid, sha),
        )
    return {
        "CC_CONTEXT_EXECUTION_ID": sid,
        "CC_CONTEXT_GENERATION": "1",
        "CC_CONTEXT_BINDING": secret,
    }


class FakeWF:
    def __init__(self, handlers: dict[tuple[str, str], Any]) -> None:
        self.handlers = handlers
        self.calls: list[tuple[str, str, dict[str, Any]]] = []

    async def call(self, family: str, verb: str, params: dict[str, Any]) -> str:
        self.calls.append((family, verb, dict(params)))
        spec = self.handlers.get((family, verb))
        if callable(spec):
            spec = spec(params)
        if isinstance(spec, Exception):
            raise spec
        return json.dumps(spec if spec is not None else {"success": True})


def _ping_ok() -> dict[str, Any]:
    return {
        "ok": True,
        "capabilities": {
            "node.delete.verified_export": {
                "version": 1,
                "unconditional": True,
                "rules": ["pinned_target", "export_mismatch"],
            }
        },
    }


def test_sealed_export_checks_room_lifecycle_keep_and_nexus_register_without_program_lock(
    tmp_path: Path, monkeypatch
) -> None:
    # Ensure oc_seal.program_lock is never referenced anywhere in oc_archive_sealed.
    source = Path(S.__file__).read_text(encoding="utf-8")
    assert "program_lock" not in source
    assert "self_seal" not in source

    async def fake_checkpoint(wf, handle, *, archive=None, reason=None):
        return None

    monkeypatch.setattr(oc_export, "checkpoint", fake_checkpoint)

    store = _open_store(tmp_path)
    try:
        _seed_program(store, PROG, lifecycle="sealed")
        env = _seed_primary(store)
        room = Room.over(store)

        lib = tmp_path / "lib"
        (lib / "workflowy").mkdir(parents=True)
        root_id = "u-sealed-root"
        tree_nodes = [
            {"id": root_id, "parent_id": "u-ms", "name": f"{PROG} Sealed Program", "note": "", "modifiedAt": 1700000100},
            {"id": "u-child-1", "parent_id": root_id, "name": "Child", "note": "body", "modifiedAt": 1700000101},
        ]

        def handle_export(params: dict[str, Any]) -> dict[str, Any]:
            if "output_file" not in params:
                return {"success": True, "nodes": tree_nodes}
            out_path = Path(str(params["output_file"]).replace("\\", "/"))
            payload = {"archive": {"root_id": root_id, "format_version": 1}, "nodes": tree_nodes}
            raw = json.dumps(payload).encode("utf-8")
            out_path.parent.mkdir(parents=True, exist_ok=True)
            out_path.write_bytes(raw)
            return {
                "success": True,
                "verified": True,
                "node_id": root_id,
                "node_count": len(tree_nodes),
                "bytes_written": len(raw),
                "nodes_sha256": hashlib.sha256(raw).hexdigest(),
            }

        wf = FakeWF({
            ("system", "cache.refresh"): {"success": True, "deduplicated": False},
            ("system", "ping"): _ping_ok(),
            ("system", "archives.list"): {"success": True, "files": []},
            ("node", "scry"): {
                "success": True,
                "root": {"id": root_id, "name": f"{PROG} Sealed Program", "note": "", "parent_id": "u-ms"},
            },
            ("node", "freeze.status"): {
                "success": True,
                "register": {"readable": True},
                "enclosing_frozen_roots": [],
                "pins": [],
                "registered_without_mark": [],
                "frozen_roots": [],
            },
            ("node", "export"): handle_export,
            ("node", "delete"): {"success": True, "detail": {"deleted_id": root_id}},
        })

        # Keep mark blocks archiving fail-closed before any NEXUS call.
        _seed_keep_mark(store, PROG)
        with pytest.raises(S.SealedArchiveRefused) as exc_keep:
            run(S.export_sealed_root(wf, PROG, apply=True, room=room, store=store, env=env, library_dir=lib))
        assert exc_keep.value.code == "program_kept"
        assert wf.calls == []

        # Remove keep mark -> full verified export + witness refresh + archive_delete succeeds!
        with store.write("mark") as tx:
            tx.execute("UPDATE mark_marks SET cleared_at = 200.0 WHERE subject = ?", (f"program:{PROG}",))

        res = run(S.export_sealed_root(wf, PROG, apply=True, room=room, store=store, env=env, library_dir=lib))
        assert res["outcome"] == "archived"
        assert Path(res["local_file"]).is_file()
        del_calls = [p for fam, verb, p in wf.calls if (fam, verb) == ("node", "delete")]
        assert len(del_calls) == 1
        assert del_calls[0]["node_handle"] == root_id
        assert del_calls[0]["verified_export"]
    finally:
        store.close()


def test_unsealed_or_not_recorded_refuses(tmp_path: Path) -> None:
    store = _open_store(tmp_path)
    try:
        _seed_program(store, "[ap:OPEN01]", lifecycle="open", sealed_at=None)
        _seed_program(store, "[ap:NULL01]", lifecycle=None, sealed_at=None)
        env = _seed_primary(store)
        room = Room.over(store)
        wf = FakeWF({})

        with pytest.raises(S.SealedArchiveRefused) as exc_open:
            run(S.export_sealed_root(wf, "[ap:OPEN01]", apply=True, room=room, store=store, env=env))
        assert exc_open.value.code == "program_not_sealed"

        with pytest.raises(S.SealedArchiveRefused) as exc_null:
            run(S.export_sealed_root(wf, "[ap:NULL01]", apply=True, room=room, store=store, env=env))
        assert exc_null.value.code == "not_recorded"

        with pytest.raises(S.SealedArchiveRefused) as exc_missing:
            run(S.export_sealed_root(wf, "[ap:MISS01]", apply=True, room=room, store=store, env=env))
        assert exc_missing.value.code == "not_found"
        assert wf.calls == []
    finally:
        store.close()


def test_unreadable_not_found_refuses_never_already_archived(tmp_path: Path) -> None:
    store = _open_store(tmp_path)
    try:
        _seed_program(store, PROG, lifecycle="sealed")
        env = _seed_primary(store)
        room = Room.over(store)
        wf = FakeWF({
            ("system", "cache.refresh"): {"success": True, "deduplicated": False},
            ("node", "scry"): {"success": False, "error": {"code": "not_found", "message": "not found"}},
        })
        with pytest.raises(S.SealedArchiveRefused) as exc:
            run(S.export_sealed_root(wf, PROG, apply=True, room=room, store=store, env=env))
        assert exc.value.code == "source_not_found"
    finally:
        store.close()


def test_positive_archived_true_exits_zero(tmp_path: Path) -> None:
    store = _open_store(tmp_path)
    try:
        _seed_program(store, PROG, lifecycle="sealed")
        env = _seed_primary(store)
        room = Room.over(store)
        wf = FakeWF({
            ("system", "cache.refresh"): {"success": True, "deduplicated": False},
            ("node", "scry"): {
                "success": True,
                "root": {"id": "u-arch-root", "name": f"{PROG} Sealed", "note": "", "parent_id": "u-ms"},
                "archived": [{
                    "handle": PROG,
                    "uuid": "u-arch-root",
                    "archive_file": "E:\\Library\\workflowy\\sealed-program.json",
                    "archive_root": "u-arch-root",
                }],
            },
        })
        res = run(S.export_sealed_root(wf, PROG, apply=True, room=room, store=store, env=env))
        assert res["outcome"] == "already_archived"
        assert "archive_file" not in res and "archive_root" not in res
    finally:
        store.close()


def _seed_program_session(
    store: Store,
    sid: str,
    *,
    program: str = PROG,
    engine: str = "opencode",
    socket: str | None = "[ap:SOCK99]",
    close_requested_at: float | None = None,
) -> None:
    with store.write("state") as tx:
        tx.execute(
            """INSERT INTO sessions (
                id, engine, program, socket, parent, role,
                model, requested_model, requested_ladder, requested_rung,
                generation, pid, pid_start, boot_id, binding_sha256,
                spool, read_offset, seat, seat_number, holds_seat, seat_input,
                covered_seq, stop_kind, stopped_at,
                context_tokens, context_window, context_at,
                started_at, started_by_job, close_requested_at, close_requested_by,
                engine_session_id, program_kind, transcript_path, run_dir, run_scope,
                drained_generation, close_on_done, label, excluded_families, prompt_source
            ) VALUES (
                ?, ?, ?, ?, NULL, 'worker',
                'm', NULL, NULL, NULL,
                1, NULL, NULL, NULL, NULL,
                NULL, NULL, NULL, NULL, 0, NULL,
                0, NULL, NULL,
                NULL, NULL, NULL,
                100.0, NULL, ?, NULL,
                NULL, NULL, NULL, NULL, NULL,
                NULL, 0, NULL, NULL, NULL
            )""",
            (sid, engine, program, socket, close_requested_at),
        )


def test_sealed_export_refuses_open_sessions_including_opencode_not_known_and_room_error(
    tmp_path: Path,
) -> None:
    """WO-15 (F9): _check_room_sealed_and_unkept enforces Room.open_sessions fail-closed."""
    store = _open_store(tmp_path)
    try:
        _seed_program(store, PROG, lifecycle="sealed")
        env = _seed_primary(store)
        _seed_program_session(
            store,
            "ses_oc_open_01",
            program=PROG,
            engine="opencode",
            close_requested_at=None,
        )
        room = Room.over(store)

        # Confirm the seeded OpenCode session is returned with process == "not known".
        probe = room.open_sessions(program=PROG, live=False)
        assert probe["ok"] is True
        assert len(probe["items"]) == 1
        assert probe["items"][0]["process"] == "not known"
        assert probe["items"][0]["close_requested_at"] is None

        wf = FakeWF({})
        with pytest.raises(S.SealedArchiveRefused) as exc_open:
            run(S.export_sealed_root(wf, PROG, apply=True, room=room, store=store, env=env))
        assert exc_open.value.code == "program_has_open_sessions"
        assert wf.calls == []

        # Closing the session clears the open_sessions hold.
        with store.write("state") as tx:
            tx.execute(
                "UPDATE sessions SET close_requested_at = 250.0, close_requested_by = 'ses_mgr' WHERE id = ?",
                ("ses_oc_open_01",),
            )
        pdata = S._check_room_sealed_and_unkept(PROG, room=room)
        assert pdata["id"] == PROG

        # Room.open_sessions returning a Room error fails closed before any NEXUS call.
        class ErrorOpenSessionsRoom:
            def program(self, handle, *, live=False):
                return room.program(handle, live=live)

            def marks(self, **kwargs):
                return room.marks(**kwargs)

            def open_sessions(self, **kwargs):
                return {"ok": False, "code": "unknown_coverage", "message": "coverage unavailable"}

        with pytest.raises(S.SealedArchiveRefused) as exc_err:
            run(S.export_sealed_root(wf, PROG, apply=True, room=ErrorOpenSessionsRoom(), store=store, env=env))
        assert exc_err.value.code == "unknown_coverage"
        assert wf.calls == []

        # Paginated Room.open_sessions pages to completion and catches an open session on page 2.
        seen_cursors: list[str | None] = []

        class PagedOpenSessionsRoom:
            def program(self, handle, *, live=False):
                return room.program(handle, live=live)

            def marks(self, **kwargs):
                return room.marks(**kwargs)

            def open_sessions(self, *, program=None, live=False, cursor=None):
                seen_cursors.append(cursor)
                if cursor is None:
                    return {"ok": True, "items": [], "has_more": True, "next_cursor": "page-2"}
                return {
                    "ok": True,
                    "items": [{"id": "ses_oc_page2", "engine": "opencode", "process": "not known", "close_requested_at": None}],
                    "has_more": False,
                }

        with pytest.raises(S.SealedArchiveRefused) as exc_paged:
            S._check_room_sealed_and_unkept(PROG, room=PagedOpenSessionsRoom())
        assert exc_paged.value.code == "program_has_open_sessions"
        assert seen_cursors == [None, "page-2"]

        # has_more without advancing next_cursor refuses fail-closed.
        class BrokenCursorRoom(PagedOpenSessionsRoom):
            def open_sessions(self, *, program=None, live=False, cursor=None):
                return {"ok": True, "items": [], "has_more": True, "next_cursor": None}

        with pytest.raises(S.SealedArchiveRefused) as exc_bad_cursor:
            S._check_room_sealed_and_unkept(PROG, room=BrokenCursorRoom())
        assert exc_bad_cursor.value.code == "open_sessions_unreadable"
    finally:
        store.close()
