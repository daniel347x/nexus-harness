"""Explicit sealed-root export, witness verification and archive-delete refusals on private tmp_path stores."""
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
import oc_archive_cut as cut
import oc_archive_sealed as S
from workflowy_invocation import WorkflowyToolError


PROG = "[ap:SEAL01]"
ROOT_ID = "u-sealed-root"
CHILD_ID = "u-child-1"


def run(coro):
    return asyncio.run(coro)


def _ping_reply() -> dict[str, Any]:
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


def _open_store(tmp_path: Path) -> Store:
    store = Store.open(tmp_path / "engine.sqlite3", create=True)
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
    return {"CC_CONTEXT_EXECUTION_ID": sid, "CC_CONTEXT_GENERATION": "1", "CC_CONTEXT_BINDING": secret}


class FakeWF:
    """Injected Workflowy collaborator: each (family, verb) replies with a dict, a reply list, or a callable."""

    def __init__(self, handlers: dict[tuple[str, str], Any]) -> None:
        self.handlers = handlers
        self.calls: list[tuple[str, str, dict[str, Any]]] = []

    def count(self, family: str, verb: str) -> int:
        return sum(1 for f, v, _ in self.calls if (f, v) == (family, verb))

    async def call(self, family: str, verb: str, params: dict[str, Any]) -> str:
        self.calls.append((family, verb, dict(params)))
        spec = self.handlers.get((family, verb))
        if isinstance(spec, list):
            spec = spec[min(self.count(family, verb) - 1, len(spec) - 1)]
        if callable(spec):
            spec = spec(params)
        if isinstance(spec, Exception):
            raise spec
        if spec is None:
            raise AssertionError(f"unexpected call {(family, verb)} {params}")
        return json.dumps(spec)


def _default_tree():
    return [
        {"id": ROOT_ID, "parent_id": "u-ms", "name": f"{PROG} Sealed Program", "note": "", "modifiedAt": 1700000100},
        {"id": CHILD_ID, "parent_id": ROOT_ID, "name": "Child", "note": "body", "modifiedAt": 1700000101},
    ]


def _world(tmp_path: Path, handlers: dict[tuple[str, str], Any] | None = None):
    """Private store + Room + library folder + injected Workflowy recording every call."""
    store = _open_store(tmp_path)
    _seed_program(store)
    env = _seed_primary(store)
    room = Room.over(store)
    lib = tmp_path / "lib"
    (lib / "workflowy").mkdir(parents=True)
    state: dict[str, Any] = {"nodes": _default_tree(), "after_export": None, "export_reply": None}

    def handle_export(params):
        if "output_file" not in params:
            return {"success": True, "nodes": state["nodes"]}
        out_path = Path(str(params["output_file"]).replace("\\", "/"))
        raw = json.dumps({"archive": {"root_id": ROOT_ID, "format_version": 1}, "nodes": state["nodes"]}).encode("utf-8")
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_bytes(raw)
        hook = state["after_export"]
        if hook is not None:
            state["after_export"] = None
            hook()
        if callable(state["export_reply"]):
            return state["export_reply"](raw)
        return state["export_reply"] or {
            "success": True,
            "verified": True,
            "node_id": ROOT_ID,
            "node_count": len(state["nodes"]),
            "bytes_written": len(raw),
            "nodes_sha256": hashlib.sha256(raw).hexdigest(),
        }

    base = {
        ("system", "cache.refresh"): lambda _p: {"success": True, "deduplicated": False},
        ("system", "ping"): lambda _p: _ping_reply(),
        ("system", "archives.list"): {"success": True, "files": []},
        ("node", "scry"): {"success": True,
                           "root": {"id": ROOT_ID, "name": f"{PROG} Sealed Program", "note": "",
                                    "parent_id": "u-ms"}},
        ("node", "freeze.status"): {"success": True, "register": {"readable": True},
                                    "enclosing_frozen_roots": [], "pins": [],
                                    "registered_without_mark": [], "frozen_roots": []},
        ("node", "export"): handle_export,
        ("node", "delete"): {"success": True, "detail": {"deleted_id": ROOT_ID}},
    }
    if handlers:
        base.update(handlers)
    wf = FakeWF(base)
    return store, env, room, lib, wf, state


def _files(lib: Path):
    return sorted(p.name for p in (lib / "workflowy").iterdir() if p.name.endswith(".json"))


def test_write_export_requires_verified_ack_and_never_overwrites_existing_local(tmp_path: Path):
    local = tmp_path / "export.json"
    calls: list[tuple[str, str, dict[str, Any]]] = []

    def writer(overrides=None, write=True):
        async def call(family, verb, params):
            calls.append((family, verb, dict(params)))
            if write:
                local.write_bytes(b"data")
            reply = {"success": True, "verified": True, "node_id": ROOT_ID,
                     "node_count": 2, "bytes_written": 4}
            reply.update(overrides or {})
            return json.dumps(reply)
        return call

    ok_wf = type("WF", (), {"call": staticmethod(writer())})()
    ack = run(S.write_export(ok_wf, ROOT_ID, "E:\\library\\workflowy\\x.json", local))
    assert ack["verified"] is True and calls[0][2]["node_handle"] == ROOT_ID

    for overrides in ({"verified": False}, {"node_id": "other"}, {"node_count": True},
                      {"node_count": "2"}, {"bytes_written": 3}):
        local.unlink()
        bad_wf = type("WF", (), {"call": staticmethod(writer(overrides))})()
        with pytest.raises(S.Hold):
            run(S.write_export(bad_wf, ROOT_ID, "E:\\library\\workflowy\\x.json", local))

    local.unlink()
    missing_wf = type("WF", (), {"call": staticmethod(writer(write=False))})()
    with pytest.raises(S.Hold):
        run(S.write_export(missing_wf, ROOT_ID, "E:\\library\\workflowy\\x.json", local))

    local.write_text("already here", encoding="utf-8")
    before_calls = len(calls)
    with pytest.raises(S.Hold, match="already exists"):
        run(S.write_export(ok_wf, ROOT_ID, "E:\\library\\workflowy\\x.json", local))
    assert len(calls) == before_calls and local.read_text(encoding="utf-8") == "already here"


@pytest.mark.parametrize("kind", ["unverified", "short"])
def test_short_or_unverified_export_never_installs_or_deletes(tmp_path: Path, kind):
    store, env, room, lib, wf, state = _world(tmp_path)
    try:
        def reply(raw):
            return {"success": True, "verified": kind != "unverified", "node_id": ROOT_ID,
                    "node_count": 1 if kind == "short" else len(state["nodes"]),
                    "bytes_written": len(raw)}
        state["export_reply"] = reply
        expected = S.Hold if kind == "unverified" else S.SealedArchiveRefused
        with pytest.raises(expected) as raised:
            run(S.export_sealed_root(wf, PROG, apply=True, room=room, store=store, env=env, library_dir=lib))
        if kind == "short":
            assert raised.value.code == "export_count_mismatch"
        assert not [1 for _, verb, _ in wf.calls if verb == "delete"]
        assert _files(lib) == []
    finally:
        store.close()


@pytest.mark.parametrize("stage", ["before_read", "witness"])
def test_no_delete_without_a_post_export_refresh(tmp_path: Path, stage):
    handlers = {}
    if stage == "before_read":
        handlers[("system", "cache.refresh")] = [{"success": False, "error": "unavailable"}]
    else:
        handlers[("system", "cache.refresh")] = [
            {"success": True, "deduplicated": False},
            {"success": True, "deduplicated": True},
        ]
    store, env, room, lib, wf, state = _world(tmp_path, handlers)
    try:
        expected = (WorkflowyToolError, cut.CutRefused) if stage == "before_read" else cut.CutRefused
        with pytest.raises(expected):
            run(S.export_sealed_root(wf, PROG, apply=True, room=room, store=store, env=env, library_dir=lib))
        assert wf.count("system", "cache.refresh") == (1 if stage == "before_read" else 2)
        assert not [1 for _, verb, _ in wf.calls if verb == "delete"]
        assert _files(lib) == []
    finally:
        store.close()


def test_intervening_edit_holds_and_removes_only_its_staged_export(tmp_path: Path):
    store, env, room, lib, wf, state = _world(tmp_path)
    try:
        older = lib / "workflowy" / "older.json"
        older.write_text("older archive", encoding="utf-8")

        def edit():
            state["nodes"][1]["note"] += " changed in the same second"

        state["after_export"] = edit
        with pytest.raises(S.SealedArchiveRefused) as raised:
            run(S.export_sealed_root(wf, PROG, apply=True, room=room, store=store, env=env, library_dir=lib))
        assert raised.value.code == "subtree_changed_after_export"
        assert not [1 for _, verb, _ in wf.calls if verb == "delete"]
        assert list((lib / "workflowy").iterdir()) == [older]
        assert older.read_text(encoding="utf-8") == "older archive"
    finally:
        store.close()


def test_destination_created_after_staging_is_not_overwritten_or_removed(tmp_path: Path, monkeypatch):
    store, env, room, lib, wf, state = _world(tmp_path)
    try:
        saved = S.os.link
        target = lib / "workflowy" / "program-sealed-program-SEAL01.json"

        def collide(source, destination):
            Path(destination).write_text("Somebody else's file", encoding="utf-8")
            return saved(source, destination)

        monkeypatch.setattr(S.os, "link", collide)
        with pytest.raises(FileExistsError):
            run(S.export_sealed_root(wf, PROG, apply=True, room=room, store=store, env=env, library_dir=lib))
        assert target.read_text(encoding="utf-8") == "Somebody else's file"
        assert not [1 for _, verb, _ in wf.calls if verb == "delete"]
    finally:
        store.close()


@pytest.mark.parametrize("mode,expected", [
    ("refusal", S.SealedArchiveRefused),
    ("unconfirmed", WorkflowyToolError),
])
def test_refused_or_uncertain_delete_keeps_verified_file_and_next_attempt_uses_a_retry_name(
    tmp_path: Path, mode, expected
):
    delete_reply = (
        {"success": False, "error": {"code": "forbidden_parameter", "message": "verified_export unsupported"}}
        if mode == "refusal" else {"success": False, "error": "reply not confirmed"}
    )
    handlers = {("node", "delete"): [delete_reply, {"success": True, "detail": {"deleted_id": ROOT_ID}}]}
    store, env, room, lib, wf, state = _world(tmp_path, handlers)
    try:
        with pytest.raises(expected) as raised:
            run(S.export_sealed_root(wf, PROG, apply=True, room=room, store=store, env=env, library_dir=lib))
        if mode == "refusal":
            assert raised.value.code == "exported_not_deleted"
            assert "verified export kept untouched" in str(raised.value)
        prior, = [p for p in (lib / "workflowy").iterdir() if p.name.startswith("program-")]
        before = prior.read_bytes()

        result = run(S.export_sealed_root(wf, PROG, apply=True, room=room, store=store, env=env, library_dir=lib))
        assert result["outcome"] == "archived"
        assert Path(result["local_file"]) != prior and Path(result["local_file"]).name.endswith("-retry-1.json")
        assert prior.read_bytes() == before
        assert len([p for p in (lib / "workflowy").iterdir() if p.name.startswith("program-")]) == 2
        deletes = [p for _, verb, p in wf.calls if verb == "delete"]
        assert all(p.get("verified_export") for p in deletes)
    finally:
        store.close()


def test_dry_run_previews_without_export_or_delete(tmp_path: Path):
    store, env, room, lib, wf, state = _world(tmp_path)
    try:
        result = run(S.export_sealed_root(wf, PROG, apply=False, room=room, store=store, env=env, library_dir=lib))
        assert result["outcome"] == "would_archive"
        assert result["program"] == PROG and result["core"] == "SEAL01"
        assert not [1 for _, verb, _ in wf.calls if verb in ("export", "delete")]
        assert _files(lib) == []
    finally:
        store.close()


def test_sealed_head_without_frozen_root_skips_verify_and_deletes_with_verified_export(tmp_path: Path):
    store, env, room, lib, wf, state = _world(tmp_path)
    try:
        result = run(S.export_sealed_root(wf, PROG, apply=True, room=room, store=store, env=env, library_dir=lib))
        assert result["outcome"] == "archived"
        assert not [1 for fam, verb, _ in wf.calls if (fam, verb) == ("node", "freeze.verify")]
        deletes = [p for _, verb, p in wf.calls if verb == "delete"]
        assert deletes == [{"node_handle": ROOT_ID, "verified_export": result["file"]}]
        assert Path(result["local_file"]).is_file()
    finally:
        store.close()


def test_sealed_head_holding_a_frozen_root_is_verified_then_deleted_naming_its_export(tmp_path: Path):
    handlers = {
        ("node", "freeze.status"): {"success": True, "register": {"readable": True},
                                    "enclosing_frozen_roots": [], "pins": [],
                                    "registered_without_mark": [],
                                    "frozen_roots": [{"root": CHILD_ID}]},
        ("node", "freeze.verify"): {"success": True,
                                    "results": [{"root": CHILD_ID, "answer": "equal"}]},
    }
    store, env, room, lib, wf, state = _world(tmp_path, handlers)
    try:
        result = run(S.export_sealed_root(wf, PROG, apply=True, room=room, store=store, env=env, library_dir=lib))
        assert result["outcome"] == "archived"
        verifies = [p for _, verb, p in wf.calls if verb == "freeze.verify"]
        assert verifies and all(p == {"handles": [CHILD_ID]} for p in verifies)
        verbs = [verb for _, verb, _ in wf.calls]
        assert max(i for i, v in enumerate(verbs) if v == "freeze.verify") < verbs.index("delete")
        assert [p for _, verb, p in wf.calls if verb == "delete"] == [
            {"node_handle": ROOT_ID, "verified_export": result["file"]}]
    finally:
        store.close()


@pytest.mark.parametrize("verify_reply", [
    {"success": True, "results": [{"root": CHILD_ID, "answer": "changed"}]},
    {"success": True, "results": [{"root": CHILD_ID, "answer": "unknown"}]},
    {"success": True, "results": []},
    {"success": False, "error": {"code": "unknown_operation", "message": "Unknown node operation"}},
])
def test_frozen_root_not_verifying_equal_keeps_the_sealed_head(tmp_path: Path, verify_reply):
    handlers = {
        ("node", "freeze.status"): {"success": True, "register": {"readable": True},
                                    "enclosing_frozen_roots": [], "pins": [],
                                    "registered_without_mark": [],
                                    "frozen_roots": [{"root": CHILD_ID}]},
        ("node", "freeze.verify"): verify_reply,
    }
    store, env, room, lib, wf, state = _world(tmp_path, handlers)
    try:
        with pytest.raises(S.SealedArchiveRefused) as raised:
            run(S.export_sealed_root(wf, PROG, apply=True, room=room, store=store, env=env, library_dir=lib))
        assert raised.value.code == "contested_or_unverified_frozen_root"
        assert not [1 for _, verb, _ in wf.calls if verb in ("delete",)]
        assert not [1 for _, verb, p in wf.calls if verb == "export" and "output_file" in p]
        assert _files(lib) == []
    finally:
        store.close()


def test_successful_delete_receipt_must_name_the_deleted_root(tmp_path: Path):
    handlers = {("node", "delete"): {"success": True, "detail": {"deleted_id": "someone-else"}}}
    store, env, room, lib, wf, state = _world(tmp_path, handlers)
    try:
        with pytest.raises(S.SealedArchiveRefused) as raised:
            run(S.export_sealed_root(wf, PROG, apply=True, room=room, store=store, env=env, library_dir=lib))
        assert raised.value.code == "exported_not_deleted"
        assert len([p for p in (lib / "workflowy").iterdir() if p.name.startswith("program-")]) == 1
    finally:
        store.close()


def test_pure_export_helpers_records_comparable_and_retry_path(tmp_path: Path):
    from oc_archive_cut import unix_time
    node = {"name": "[ap:PROG01] A &amp; B #tag", "note": ""}
    assert S.name_of(node) == "[ap:PROG01] A & B #tag"
    assert S.core_of(node) == "PROG01"
    assert S.title_of(node) == "A & B"
    assert S.parent_id({"parentId": "p"}) == "p" and S.parent_id({"parent_id": "q"}) == "q"
    line = S.error_line("  a\n   b  " + "x" * 600)
    assert line.startswith("a b ") and len(line) == 500

    path = tmp_path / "x.json"
    assert S.retry_path(path) == path
    path.write_text("1", encoding="utf-8")
    assert S.retry_path(path) == tmp_path / "x-retry-1.json"
    (tmp_path / "x-retry-1.json").write_text("2", encoding="utf-8")
    assert S.retry_path(path) == tmp_path / "x-retry-2.json"

    valid = {"success": True, "nodes": [
        {"id": "r", "parent_id": "outside", "name": "root", "modifiedAt": 10},
        {"id": "c", "parent_id": "r", "name": "child", "modifiedAt": 20},
    ]}
    records = S.records_of(valid, "r")
    assert set(records) == {"r", "c"}
    assert S.newest_modified(records) == 20.0
    with pytest.raises(S.Hold):
        S.records_of({"success": True, "nodes": [{"id": "c", "parent_id": "elsewhere"}]}, "r")
    with pytest.raises(S.Hold):
        S.records_of({"success": True, "nodes": [
            {"id": "r", "parent_id": "outside", "name": "root"},
            {"id": "c", "parent_id": "r", "name": "child"},
            {"id": "c", "parent_id": "r", "name": "duplicate"},
        ]}, "r")
    with pytest.raises(S.Hold):
        S.newest_modified({"r": {"id": "r"}})

    canonical = {"id": "a", "name": "N", "note": "T", "parent_id": "p", "completed": False,
                 "completedAt": None, "modifiedAt": 100, "children": []}
    aliased = {"id": "a", "nm": "N", "no": "T", "parentId": "p", "cp": False,
               "completed_flag": None, "modifiedAt": 100, "modified": 999, "ch": []}
    assert S.comparable({"a": aliased}) == S.comparable({"a": canonical})
    iso = {"r": {"id": "r", "modified": "2026-11-20T00:00:00Z"},
           "c": {"id": "c", "modifiedAt": 1}}
    assert S.newest_modified(iso) == unix_time("2026-11-20T00:00:00Z")
