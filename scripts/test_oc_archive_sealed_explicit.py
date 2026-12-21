"""Unit 7 checkpoint 7c+7d tests for U7-P4 explicit oc_archive_sealed."""
from __future__ import annotations

import asyncio
import hashlib
import json
from pathlib import Path
from typing import Any

import pytest

from engine.mark import schema as mark_schema
from engine.operations import schema as operations_schema
from engine.room import Room
from engine.state import schema as state_schema
from engine.store import Store
import nexus_adapter
import oc_archive_cut as cut
import oc_archive_sealed as S
import oc_export
from workflowy_invocation import WorkflowyToolError


PROG = "[ap:SEAL01]"


def run(coro):
    return asyncio.run(coro)


def _open_store(tmp_path: Path) -> Store:
    store = Store.open(tmp_path / "engine.sqlite3", create=True)
    state_schema.ensure(store)
    from engine.purge import ensure as ensure_purge
    ensure_purge(store)
    mark_schema.ensure(store)
    operations_schema.ensure(store)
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
        tx.execute(
            "UPDATE sessions SET live_state=?, close_requested_at=NULL WHERE id=?",
            ("stopped" if close_requested_at is not None else "running", sid),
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
        probe = room.running_sessions(program=PROG, live=False)
        assert probe["ok"] is True
        assert len(probe["items"]) == 1
        assert probe["items"][0]["process"] == "not known"
        assert probe["items"][0]["live_state"] == "running"

        wf = FakeWF({})
        with pytest.raises(S.SealedArchiveRefused) as exc_open:
            run(S.export_sealed_root(wf, PROG, apply=True, room=room, store=store, env=env))
        assert exc_open.value.code == "program_has_open_sessions"
        assert wf.calls == []

        # Closing the session clears the open_sessions hold.
        with store.write("state") as tx:
            tx.execute(
                "UPDATE sessions SET live_state = 'stopped' WHERE id = ?",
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

            def running_sessions(self, **kwargs):
                return {"ok": False, "code": "unknown_coverage", "message": "coverage unavailable"}

        with pytest.raises(S.SealedArchiveRefused) as exc_err:
            run(S.export_sealed_root(wf, PROG, apply=True, room=ErrorOpenSessionsRoom(), store=store, env=env))
        assert exc_err.value.code == "unknown_coverage"
        assert wf.calls == []

        # Running inventory is one flat Room answer, not a historical keyset.
        seen_cursors: list[str | None] = []

        class PagedOpenSessionsRoom:
            def program(self, handle, *, live=False):
                return room.program(handle, live=live)

            def marks(self, **kwargs):
                return room.marks(**kwargs)

            def running_sessions(self, *, program=None, live=False, cursor=None):
                seen_cursors.append(cursor)
                return {
                    "ok": True,
                    "items": [{"id": "ses_oc_page2", "engine": "opencode", "process": "not known", "live_state": "running"}],
                    "has_more": False,
                }

        with pytest.raises(S.SealedArchiveRefused) as exc_paged:
            S._check_room_sealed_and_unkept(PROG, room=PagedOpenSessionsRoom())
        assert exc_paged.value.code == "program_has_open_sessions"
        assert seen_cursors == [None]

        # A malformed inventory still refuses before export.
        class BrokenCursorRoom(PagedOpenSessionsRoom):
            def running_sessions(self, *, program=None, live=False, cursor=None):
                return {"ok": True, "items": "invalid"}

        with pytest.raises(S.SealedArchiveRefused) as exc_bad_cursor:
            S._check_room_sealed_and_unkept(PROG, room=BrokenCursorRoom())
        assert exc_bad_cursor.value.code == "open_sessions_unreadable"
    finally:
        store.close()


def _seed_session_with_seat(
    store: Store,
    sid: str,
    *,
    seat: str | None,
    secret: str = "other-secret",
) -> dict[str, str]:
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
                ?, 'claude', NULL, NULL, NULL, 'worker',
                'm', NULL, NULL, NULL,
                1, 101, 201, 'boot-1', ?,
                NULL, NULL, ?, ?, ?, NULL,
                0, NULL, NULL,
                NULL, NULL, NULL,
                100.0, NULL, NULL, NULL,
                NULL, NULL, NULL, NULL, NULL,
                NULL, 0, NULL, NULL, NULL
            )""",
            (sid, sha, seat, 1 if seat else None, 1 if seat else 0),
        )
    return {
        "CC_CONTEXT_EXECUTION_ID": sid,
        "CC_CONTEXT_GENERATION": "1",
        "CC_CONTEXT_BINDING": secret,
    }


def _make_export_wf(
    prog_handle: str,
    root_id: str,
    *,
    delete_handler: Any = None,
    tx_probe_store: Store | None = None,
) -> FakeWF:
    tree_nodes = [
        {"id": root_id, "parent_id": "u-ms", "name": f"{prog_handle} Sealed Program", "note": "", "modifiedAt": 1700000100},
        {"id": f"{root_id}-child", "parent_id": root_id, "name": "Child", "note": "body", "modifiedAt": 1700000101},
    ]

    def handle_export(params: dict[str, Any]) -> dict[str, Any]:
        if tx_probe_store is not None:
            assert tx_probe_store._tx is None, "Store write tx must never span node.export"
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

    def handle_delete(params: dict[str, Any]) -> Any:
        if tx_probe_store is not None:
            assert tx_probe_store._tx is None, "Store write tx must never span node.delete"
        if delete_handler is not None:
            return delete_handler(params) if callable(delete_handler) else delete_handler
        return {"success": True, "detail": {"deleted_id": root_id}}

    return FakeWF({
        ("system", "cache.refresh"): {"success": True, "deduplicated": False},
        ("system", "ping"): _ping_ok(),
        ("system", "archives.list"): {"success": True, "files": []},
        ("node", "scry"): {
            "success": True,
            "root": {"id": root_id, "name": f"{prog_handle} Sealed Program", "note": "", "parent_id": "u-ms"},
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
        ("node", "delete"): handle_delete,
    })


def test_export_sealed_root_records_confirmed_delete_including_readonly_room(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """G1: confirmed archive_delete publishes operations.program_archives (basis='confirmed_delete',
    exact file SHA-256, readable via Room.program_archive) on both writable Store and read-only Store.reader room."""

    async def fake_checkpoint(wf, handle, *, archive=None, reason=None):
        return None

    monkeypatch.setattr(oc_export, "checkpoint", fake_checkpoint)

    # 1) Writable store path (asserting zero Store write tx spans NEXUS export/delete).
    store = _open_store(tmp_path)
    try:
        _seed_program(store, PROG, lifecycle="sealed")
        _seed_program(store, "[ap:SEALRO]", title="ReadOnly Room Sealed", lifecycle="sealed")
        env = _seed_primary(store)
        room = Room.over(store)
        lib = tmp_path / "lib"
        (lib / "workflowy").mkdir(parents=True)

        wf = _make_export_wf(PROG, "u-sealed-rw", tx_probe_store=store)
        res = run(S.export_sealed_root(
            wf, PROG, apply=True, room=room, store=store, env=env, library_dir=lib, now=1_800_000_111.0,
        ))
        expected_sha = hashlib.sha256(Path(res["local_file"]).read_bytes()).hexdigest()
        assert res["outcome"] == "archived"
        assert res["archive_sha256"] == expected_sha
        assert res["program_archive"]["basis"] == "confirmed_delete"
        assert res["program_archive"]["changed"] is True
        assert res["program_archive"]["archive_sha256"] == expected_sha
        assert res["program_archive"]["observed_by"] == env["CC_CONTEXT_EXECUTION_ID"]
        assert res["program_archive"]["observed_at"] == 1_800_000_111.0

        ans = room.program_archive(PROG)
        assert ans["ok"] is True
        assert ans["data"] == {
            "program": PROG,
            "archive_path": res["local_file"],
            "archive_sha256": expected_sha,
            "observed_by": env["CC_CONTEXT_EXECUTION_ID"],
            "observed_at": 1_800_000_111.0,
            "basis": "confirmed_delete",
        }
    finally:
        db_path = store.path
        store.close()

    # 2) Read-only room (Store.reader) with store=None must reopen a dedicated writable Store cleanly.
    ro_room = Room.open(db_path)
    try:
        assert ro_room.store.read_only is True
        wf_ro = _make_export_wf("[ap:SEALRO]", "u-sealed-ro")
        res_ro = run(S.export_sealed_root(
            wf_ro, "[ap:SEALRO]", apply=True, room=ro_room, store=None, env=env, library_dir=lib, now=1_800_000_222.0,
        ))
        expected_sha_ro = hashlib.sha256(Path(res_ro["local_file"]).read_bytes()).hexdigest()
        assert res_ro["outcome"] == "archived"
        assert res_ro["archive_sha256"] == expected_sha_ro
        assert res_ro["program_archive"]["basis"] == "confirmed_delete"
        assert res_ro["program_archive"]["changed"] is True

        ans_ro = ro_room.program_archive("[ap:SEALRO]")
        assert ans_ro["ok"] is True
        assert ans_ro["data"]["archive_path"] == res_ro["local_file"]
        assert ans_ro["data"]["archive_sha256"] == expected_sha_ro
        assert ans_ro["data"]["basis"] == "confirmed_delete"
        assert ans_ro["data"]["observed_by"] == env["CC_CONTEXT_EXECUTION_ID"]
        assert ans_ro["data"]["observed_at"] == 1_800_000_222.0
    finally:
        ro_room.store.close()


def test_dry_run_already_archived_and_delete_failures_write_zero_program_archives(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """G1: dry run, already_archived, ArchiveRefused, and lost/mismatched delete replies write ZERO
    program_archives rows, and failed deletes keep the verified export file untouched on disk."""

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

        # 1) Dry run writes nothing.
        wf_dry = _make_export_wf(PROG, "u-sealed-dry")
        dry = run(S.export_sealed_root(wf_dry, PROG, apply=False, room=room, store=store, env=env, library_dir=lib))
        assert dry["outcome"] == "would_archive"
        assert "program_archive" not in dry
        assert room.program_archive(PROG)["code"] == "not_found"
        assert list((lib / "workflowy").iterdir()) == []

        # 2) already_archived writes nothing.
        wf_already = FakeWF({
            ("system", "cache.refresh"): {"success": True, "deduplicated": False},
            ("node", "scry"): {
                "success": True,
                "root": {"id": "u-arch", "name": f"{PROG} Sealed", "note": "", "parent_id": "u-ms"},
                "archived": [{"handle": PROG, "uuid": "u-arch", "archive_file": "E:\\lib\\x.json", "archive_root": "u-arch"}],
            },
        })
        already = run(S.export_sealed_root(wf_already, PROG, apply=True, room=room, store=store, env=env, library_dir=lib))
        assert already["outcome"] == "already_archived"
        assert "program_archive" not in already
        assert room.program_archive(PROG)["code"] == "not_found"

        # 3) ArchiveRefused keeps verified export untouched and writes zero program_archives rows.
        wf_refused = _make_export_wf(
            PROG,
            "u-sealed-ref",
            delete_handler={"success": False, "error": {"code": "pinned_target", "message": "pinned"}},
        )
        with pytest.raises(S.SealedArchiveRefused) as exc_ref:
            run(S.export_sealed_root(wf_refused, PROG, apply=True, room=room, store=store, env=env, library_dir=lib))
        assert exc_ref.value.code == "exported_not_deleted"
        kept_files = sorted(p for p in (lib / "workflowy").iterdir() if p.suffix == ".json")
        assert len(kept_files) == 1
        kept_bytes = kept_files[0].read_bytes()
        assert room.program_archive(PROG)["code"] == "not_found"

        # 4) Lost delete reply (WorkflowyToolError) keeps verified export untouched and writes zero rows.
        wf_lost = _make_export_wf(
            PROG,
            "u-sealed-lost",
            delete_handler={"success": False, "error": "reply not confirmed"},
        )
        with pytest.raises(WorkflowyToolError):
            run(S.export_sealed_root(wf_lost, PROG, apply=True, room=room, store=store, env=env, library_dir=lib))
        assert kept_files[0].read_bytes() == kept_bytes
        assert len([p for p in (lib / "workflowy").iterdir() if p.suffix == ".json"]) == 2
        assert room.program_archive(PROG)["code"] == "not_found"

        # 5) Mismatched deleted_id receipt keeps verified export untouched and writes zero rows.
        wf_mismatch = _make_export_wf(
            PROG,
            "u-sealed-mis",
            delete_handler={"success": True, "detail": {"deleted_id": "u-someone-else"}},
        )
        with pytest.raises(S.SealedArchiveRefused) as exc_mis:
            run(S.export_sealed_root(wf_mismatch, PROG, apply=True, room=room, store=store, env=env, library_dir=lib))
        assert exc_mis.value.code == "exported_not_deleted"
        assert len([p for p in (lib / "workflowy").iterdir() if p.suffix == ".json"]) == 3
        assert room.program_archive(PROG)["code"] == "not_found"
    finally:
        store.close()


def test_record_sealed_receipt_api_and_cli_paths(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """G1: explicit primary --record-receipt FILE [--apply] verifies FILE outside SQLite, records
    basis='operator_observed' (idempotent on exact repeat, refuses already_archived on conflict),
    translates Windows paths via nexus_adapter.windows_to_wsl, and refuses open/kept/open-session/
    non-primary/missing/malformed inputs with zero writes."""
    import engine.store as store_mod

    export_payload = {
        "archive": {"root_id": "u-rec-root", "format_version": 1},
        "nodes": [
            {"id": "u-rec-root", "parent_id": "u-ms", "name": f"{PROG} Sealed Program", "note": ""},
            {"id": "u-rec-child", "parent_id": "u-rec-root", "name": "Child", "note": "content"},
        ],
    }
    export_file = tmp_path / "program-sealed-SEAL01.json"
    export_file.write_text(json.dumps(export_payload), encoding="utf-8")
    expected_sha = hashlib.sha256(export_file.read_bytes()).hexdigest()

    conflict_payload = {
        "archive": {"root_id": "u-rec-root", "format_version": 1},
        "nodes": [
            {"id": "u-rec-root", "parent_id": "u-ms", "name": f"{PROG} Different Snapshot", "note": "alt"},
        ],
    }
    conflict_file = tmp_path / "program-sealed-SEAL01-alt.json"
    conflict_file.write_text(json.dumps(conflict_payload), encoding="utf-8")

    malformed_file = tmp_path / "malformed.json"
    malformed_file.write_text("{not-json", encoding="utf-8")
    invalid_export_file = tmp_path / "invalid-export.json"
    invalid_export_file.write_text(json.dumps({"nodes": []}), encoding="utf-8")

    store = _open_store(tmp_path)
    try:
        _seed_program(store, PROG, lifecycle="sealed")
        _seed_program(store, "[ap:WIN001]", title="Windows Path Sealed", lifecycle="sealed")
        _seed_program(store, "[ap:CLIR01]", title="CLI Receipt Sealed", lifecycle="sealed")
        _seed_program(store, "[ap:OPEN02]", title="Open Prog", lifecycle="open", sealed_at=None)
        _seed_program(store, "[ap:KEEP02]", title="Kept Prog", lifecycle="sealed")
        _seed_keep_mark(store, "[ap:KEEP02]")
        _seed_program(store, "[ap:SESS02]", title="Open Session Prog", lifecycle="sealed")
        _seed_program_session(store, "ses_oc_still_open", program="[ap:SESS02]", engine="opencode")

        env = _seed_primary(store)
        non_primary_env = _seed_session_with_seat(
            store, "cc-44444444-4444-4444-4444-444444444441", seat="program:[ap:OPEN02]",
        )
        room = Room.over(store)

        # 1) Dry run verifies file and computes SHA-256 with ZERO store writes.
        dry = S.record_sealed_receipt(PROG, export_file, apply=False, room=room, store=store, env=env)
        assert dry == {
            "outcome": "would_record_receipt",
            "program": PROG,
            "core": "SEAL01",
            "local_file": str(export_file),
            "archive_sha256": expected_sha,
            "nodes": 2,
            "basis": "operator_observed",
            "by": env["CC_CONTEXT_EXECUTION_ID"],
        }
        assert room.program_archive(PROG)["code"] == "not_found"

        # 2) Apply writes basis='operator_observed'; exact repeat is idempotent (changed=False).
        rec1 = S.record_sealed_receipt(
            PROG, export_file, apply=True, room=room, store=store, env=env, now=1_800_000_500.0,
        )
        assert rec1["outcome"] == "recorded_receipt"
        assert rec1["basis"] == "operator_observed"
        assert rec1["archive_sha256"] == expected_sha
        assert rec1["nodes"] == 2
        assert rec1["program_archive"]["changed"] is True
        assert rec1["program_archive"]["observed_by"] == env["CC_CONTEXT_EXECUTION_ID"]
        assert rec1["program_archive"]["observed_at"] == 1_800_000_500.0
        assert room.program_archive(PROG)["data"]["archive_sha256"] == expected_sha

        rec2 = S.record_sealed_receipt(
            PROG, export_file, apply=True, room=room, store=store, env=env, now=1_800_000_600.0,
        )
        assert rec2["outcome"] == "recorded_receipt"
        assert rec2["program_archive"]["changed"] is False
        assert rec2["program_archive"]["observed_at"] == 1_800_000_500.0

        # 3) Conflicting file refuses already_archived and keeps original row untouched.
        with pytest.raises(S.SealedArchiveRefused) as exc_conf:
            S.record_sealed_receipt(
                PROG, conflict_file, apply=True, room=room, store=store, env=env, now=1_800_000_700.0,
            )
        assert exc_conf.value.code == "already_archived"
        assert room.program_archive(PROG)["data"]["archive_sha256"] == expected_sha

        # 4) Windows path translation via real nexus_adapter.windows_to_wsl.
        win_raw = r"E:\Library\workflowy\program-sealed-WIN001.json"
        orig_w2w = nexus_adapter.windows_to_wsl
        translated_seen: list[Path] = []

        def spy_windows_to_wsl(value: str | Path) -> Path:
            translated = orig_w2w(value)
            translated_seen.append(translated)
            if str(value) == win_raw:
                assert translated == Path("/mnt/e/Library/workflowy/program-sealed-WIN001.json")
                return export_file
            return translated

        monkeypatch.setattr(nexus_adapter, "windows_to_wsl", spy_windows_to_wsl)
        rec_win = S.record_sealed_receipt(
            "[ap:WIN001]", win_raw, apply=True, room=room, store=store, env=env, now=1_800_000_800.0,
        )
        assert translated_seen == [Path("/mnt/e/Library/workflowy/program-sealed-WIN001.json")]
        assert rec_win["outcome"] == "recorded_receipt"
        assert room.program_archive("[ap:WIN001]")["data"]["basis"] == "operator_observed"
        monkeypatch.setattr(nexus_adapter, "windows_to_wsl", orig_w2w)

        # 5) Refusals: open program, keep mark, open session, non-primary caller, missing/malformed files.
        with pytest.raises(S.SealedArchiveRefused) as exc_open:
            S.record_sealed_receipt("[ap:OPEN02]", export_file, apply=True, room=room, store=store, env=env)
        assert exc_open.value.code == "program_not_sealed"
        assert room.program_archive("[ap:OPEN02]")["code"] == "not_found"

        with pytest.raises(S.SealedArchiveRefused) as exc_keep:
            S.record_sealed_receipt("[ap:KEEP02]", export_file, apply=True, room=room, store=store, env=env)
        assert exc_keep.value.code == "program_kept"
        assert room.program_archive("[ap:KEEP02]")["code"] == "not_found"

        with pytest.raises(S.SealedArchiveRefused) as exc_sess:
            S.record_sealed_receipt("[ap:SESS02]", export_file, apply=True, room=room, store=store, env=env)
        assert exc_sess.value.code == "program_has_open_sessions"
        assert room.program_archive("[ap:SESS02]")["code"] == "not_found"

        with pytest.raises(cut.CutRefused) as exc_non_primary:
            S.record_sealed_receipt("[ap:CLIR01]", export_file, apply=True, room=room, store=store, env=non_primary_env)
        assert exc_non_primary.value.code == "seat_not_held"
        assert room.program_archive("[ap:CLIR01]")["code"] == "not_found"

        with pytest.raises(S.SealedArchiveRefused) as exc_missing:
            S.record_sealed_receipt("[ap:CLIR01]", tmp_path / "missing.json", apply=True, room=room, store=store, env=env)
        assert exc_missing.value.code == "missing"

        with pytest.raises(S.SealedArchiveRefused) as exc_malformed:
            S.record_sealed_receipt("[ap:CLIR01]", malformed_file, apply=True, room=room, store=store, env=env)
        assert exc_malformed.value.code == "malformed"

        with pytest.raises(S.SealedArchiveRefused) as exc_invalid:
            S.record_sealed_receipt("[ap:CLIR01]", invalid_export_file, apply=True, room=room, store=store, env=env)
        assert exc_invalid.value.code == "invalid_archive_export"
        assert room.program_archive("[ap:CLIR01]")["code"] == "not_found"
    finally:
        db_path = store.path
        store.close()

    # 6) CLI main(["[ap:CLIR01]", "--record-receipt", FILE, [--apply]]) with zero Workflowy client!
    monkeypatch.setattr(store_mod, "default_path", lambda: db_path)
    for k, v in env.items():
        monkeypatch.setenv(k, v)

    rc_dry = S.main(["[ap:CLIR01]", "--record-receipt", str(export_file)])
    assert rc_dry == 0
    out_dry = json.loads(capsys.readouterr().out)
    assert out_dry["outcome"] == "would_record_receipt"
    assert out_dry["archive_sha256"] == expected_sha

    verify_room = Room.open(db_path)
    try:
        assert verify_room.program_archive("[ap:CLIR01]")["code"] == "not_found"
    finally:
        verify_room.store.close()

    rc_apply = S.main(["[ap:CLIR01]", "--record-receipt", str(export_file), "--apply"])
    assert rc_apply == 0
    out_apply = json.loads(capsys.readouterr().out)
    assert out_apply["outcome"] == "recorded_receipt"
    assert out_apply["basis"] == "operator_observed"
    assert out_apply["program_archive"]["changed"] is True

    verify_room2 = Room.open(db_path)
    try:
        cli_row = verify_room2.program_archive("[ap:CLIR01]")
        assert cli_row["ok"] is True
        assert cli_row["data"]["archive_path"] == str(export_file)
        assert cli_row["data"]["archive_sha256"] == expected_sha
        assert cli_row["data"]["basis"] == "operator_observed"
        assert cli_row["data"]["observed_by"] == env["CC_CONTEXT_EXECUTION_ID"]
    finally:
        verify_room2.store.close()

    rc_bad = S.main(["[ap:CLIR01]", "--record-receipt", str(conflict_file), "--apply"])
    assert rc_bad == 1
    assert "already_archived" in capsys.readouterr().err
