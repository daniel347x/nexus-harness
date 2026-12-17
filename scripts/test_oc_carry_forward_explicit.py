"""Unit 7 checkpoint 7c+7d tests for U7-P6 explicit Room-backed oc_carry_forward."""
from __future__ import annotations

import asyncio
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
from typing import Any

import pytest

from engine.mark import schema as mark_schema
from engine.room import Room
from engine.state import schema as state_schema
from engine.store import Store
import oc_carry_forward as CF
import oc_export


def run(coro):
    return asyncio.run(coro)


def _open_store(tmp_path: Path) -> Store:
    store = Store.open(tmp_path / "engine.sqlite3", create=True)
    state_schema.ensure(store)
    mark_schema.ensure(store)
    return store


def _seed_program(
    store: Store,
    pid: str,
    *,
    title: str = "Prog",
    lifecycle: str | None = "open",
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
                ?, NULL, NULL, NULL, NULL,
                NULL, NULL, NULL, NULL
            )""",
            (pid, title, lifecycle),
        )


def _seed_mark(store: Store, subject: str, *, kind: str = "keep") -> None:
    with store.write("mark") as tx:
        tx.execute(
            "INSERT INTO mark_marks(subject, kind, value, meta_json, set_at, cleared_at, version) "
            "VALUES (?, ?, '', '{}', 100.0, NULL, 1)",
            (subject, kind),
        )


def _seed_primary(store: Store, sid: str = "cc-44444444-4444-4444-4444-444444444441") -> dict[str, str]:
    secret = "carry-secret"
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
        if isinstance(spec, str):
            return spec
        return json.dumps(spec if spec is not None else {"success": True})


def _tree_handlers(
    nodes: dict[str, tuple[str, str | None]],
    chains: dict[str, list[str]],
    *,
    freeze_status_fn=None,
    freeze_verify_fn=None,
    dock_create=None,
    export_fn=None,
    delete_fn=None,
) -> dict[tuple[str, str], Any]:
    def _scry(params: dict[str, Any]):
        h = params["root_handle"]
        if h not in nodes:
            return {"success": False, "error": {"code": "not_found", "message": f"missing {h}"}}
        uid, parent = nodes[h]
        return {"success": True, "root": {"id": uid, "name": h, "note": "", "parent_id": parent}}

    def _anc(params: dict[str, Any]):
        h = params["node_handle"]
        chain = chains.get(h)
        if not chain:
            return {"success": False, "error": {"code": "not_found", "message": f"missing {h}"}}
        return {"success": True, "rows": [{"id": x, "name": x} for x in chain]}

    handlers: dict[tuple[str, str], Any] = {
        ("system", "cache.refresh"): {"success": True, "deduplicated": False},
        ("system", "ping"): {
            "ok": True,
            "capabilities": {
                "node.delete.verified_export": {
                    "version": 1,
                    "unconditional": True,
                    "rules": ["pinned_target", "export_mismatch"],
                }
            },
        },
        ("system", "archives.list"): {"success": True, "files": []},
        ("node", "scry"): _scry,
        ("node", "ancestors"): _anc,
        ("node", "freeze.status"): freeze_status_fn or {
            "success": True,
            "register": {"readable": True},
            "enclosing_frozen_roots": [],
            "pins": [],
            "registered_without_mark": [],
            "frozen_roots": [],
        },
        ("node", "freeze.verify"): freeze_verify_fn or (
            lambda p: {"success": True, "results": [{"root": h, "answer": "equal"} for h in p["handles"]]}
        ),
        ("anchor", "dock.create"): dock_create or {"success": True, "detail": {"uuid": "u-box", "ap_id": "[ap:BOX001]"}},
        ("node", "move"): {"success": True},
    }
    if export_fn is not None:
        handlers[("node", "export")] = export_fn
    if delete_fn is not None:
        handlers[("node", "delete")] = delete_fn
    return handlers


def _make_export_handler(from_id: str, node_rows: list[dict[str, Any]]):
    def _handle(params: dict[str, Any]):
        out_path = Path(str(params["output_file"]).replace("\\", "/"))
        payload = {"archive": {"root_id": from_id, "format_version": 1}, "nodes": node_rows}
        raw = json.dumps(payload).encode("utf-8")
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_bytes(raw)
        return {
            "success": True,
            "verified": True,
            "node_id": from_id,
            "node_count": len(node_rows),
            "bytes_written": len(raw),
            "nodes_sha256": hashlib.sha256(raw).hexdigest(),
        }

    return _handle


def test_dry_run_lists_room_programs_lifecycle_and_program_keep_marks_only(tmp_path: Path) -> None:
    store = _open_store(tmp_path)
    try:
        _seed_program(store, "[ap:OPEN01]", title="OpenP", lifecycle="open")
        _seed_program(store, "[ap:SEAL01]", title="SealedKept", lifecycle="sealed")
        _seed_program(store, "[ap:NULL01]", title="NullLife", lifecycle=None)
        _seed_mark(store, "program:[ap:SEAL01]", kind="keep")
        # Non-program keep subjects must be ignored (never guessed into Workflowy handles).
        _seed_mark(store, "session:ses_abc123", kind="keep")
        _seed_mark(store, "view:vw_deadbeef", kind="keep")

        env = _seed_primary(store)
        room = Room.over(store)

        nodes = {
            "u-from": ("u-from", "u-ms"),
            "u-to": ("u-to", "u-ms"),
            "[ap:OPEN01]": ("u-open", "u-from"),
            "[ap:SEAL01]": ("u-seal", "u-from"),
            "[ap:NULL01]": ("u-null", "u-from"),
        }
        chains = {
            "u-from": ["u-ms", "u-from"],
            "u-to": ["u-ms", "u-to"],
            "[ap:OPEN01]": ["u-ms", "u-from", "u-open"],
            "[ap:SEAL01]": ["u-ms", "u-from", "u-seal"],
            "[ap:NULL01]": ["u-ms", "u-from", "u-null"],
        }
        wf = FakeWF(_tree_handlers(nodes, chains))
        res = run(CF.carry(
            wf, source="u-from", to="u-to", apply=False,
            room=room, store=store, env=env, carry_dir=tmp_path / "carry",
        ))
        assert res["outcome"] == "planned"
        inv_by_prog = {row["program"]: row for row in res["inventory"]}
        assert inv_by_prog["[ap:OPEN01]"]["lifecycle"] == "open"
        assert inv_by_prog["[ap:SEAL01]"]["keep"] is True
        assert inv_by_prog["[ap:NULL01]"]["lifecycle"] == "not recorded"
        assert {m["handle"] for m in res["maximal"]} == {"[ap:OPEN01]", "[ap:SEAL01]"}
    finally:
        store.close()


def test_default_carry_collapses_nested_open_and_kept_programs_to_maximal_roots(tmp_path: Path) -> None:
    store = _open_store(tmp_path)
    try:
        _seed_program(store, "[ap:OUTR01]", title="OuterOpen", lifecycle="open")
        _seed_program(store, "[ap:INNR01]", title="InnerKept", lifecycle="sealed")
        _seed_mark(store, "program:[ap:INNR01]", kind="keep")
        env = _seed_primary(store)
        room = Room.over(store)

        nodes = {
            "u-from": ("u-from", "u-ms"),
            "u-to": ("u-to", "u-ms"),
            "[ap:OUTR01]": ("u-outer", "u-from"),
            "[ap:INNR01]": ("u-inner", "u-outer"),
        }
        chains = {
            "u-from": ["u-ms", "u-from"],
            "u-to": ["u-ms", "u-to"],
            "[ap:OUTR01]": ["u-ms", "u-from", "u-outer"],
            "[ap:INNR01]": ["u-ms", "u-from", "u-outer", "u-inner"],
        }
        wf = FakeWF(_tree_handlers(nodes, chains))
        res = run(CF.carry(
            wf, source="u-from", to="u-to", apply=False,
            room=room, store=store, env=env, carry_dir=tmp_path / "carry",
        ))
        assert [m["handle"] for m in res["maximal"]] == ["[ap:OUTR01]"]
        assert len(res["subsumed"]) == 1
        assert res["subsumed"][0]["handle"] == "[ap:INNR01]"
        assert res["subsumed"][0]["subsumed_under"] == "[ap:OUTR01]"
    finally:
        store.close()


def test_explicit_handles_overlap_refuses_overlapping_carry_handles_zero_moves(tmp_path: Path) -> None:
    store = _open_store(tmp_path)
    try:
        env = _seed_primary(store)
        room = Room.over(store)
        nodes = {
            "u-from": ("u-from", "u-ms"),
            "u-to": ("u-to", "u-ms"),
            "[ap:H10001]": ("u-h1", "u-from"),
            "[ap:H20001]": ("u-h2", "u-h1"),
        }
        chains = {
            "u-from": ["u-ms", "u-from"],
            "u-to": ["u-ms", "u-to"],
            "[ap:H10001]": ["u-ms", "u-from", "u-h1"],
            "[ap:H20001]": ["u-ms", "u-from", "u-h1", "u-h2"],
        }
        wf = FakeWF(_tree_handlers(nodes, chains))
        with pytest.raises(CF.CarryRefused) as exc:
            run(CF.carry(
                wf, source="u-from", to="u-to", handles=["[ap:H10001]", "[ap:H20001]"],
                apply=True, room=room, store=store, env=env, carry_dir=tmp_path / "carry",
            ))
        assert exc.value.code == "overlapping_carry_handles"
        assert not any(verb in ("dock.create", "move") for _, verb, _ in wf.calls)
    finally:
        store.close()


def test_container_retry_requires_explicit_handles_or_handles_none(tmp_path: Path) -> None:
    store = _open_store(tmp_path)
    try:
        env = _seed_primary(store)
        room = Room.over(store)
        wf = FakeWF({})
        with pytest.raises(CF.CarryRefused) as exc:
            run(CF.carry(
                wf, source="u-from", container="u-box", apply=True,
                room=room, store=store, env=env,
            ))
        assert exc.value.code == "retry_requires_explicit_handles"
        assert wf.calls == []
    finally:
        store.close()


def test_topology_forbids_target_in_from_and_permits_ancestor_of_from(tmp_path: Path) -> None:
    store = _open_store(tmp_path)
    try:
        env = _seed_primary(store)
        room = Room.over(store)
        nodes = {
            "u-ms": ("u-ms", None),
            "u-from": ("u-from", "u-ms"),
            "u-inside": ("u-inside", "u-from"),
        }
        chains = {
            "u-ms": ["u-ms"],
            "u-from": ["u-ms", "u-from"],
            "u-inside": ["u-ms", "u-from", "u-inside"],
        }
        # --to inside --from -> refused!
        wf1 = FakeWF(_tree_handlers(nodes, chains))
        with pytest.raises(CF.CarryRefused) as exc:
            run(CF.carry(
                wf1, source="u-from", to="u-inside", apply=False,
                room=room, store=store, env=env, carry_dir=tmp_path / "carry",
            ))
        assert exc.value.code == "invalid_carry_topology"

        # --to is an ancestor of --from (u-ms) -> structurally legal and permitted!
        wf2 = FakeWF(_tree_handlers(nodes, chains))
        res = run(CF.carry(
            wf2, source="u-from", to="u-ms", apply=False,
            room=room, store=store, env=env, carry_dir=tmp_path / "carry",
        ))
        assert res["outcome"] == "planned"
    finally:
        store.close()


def test_no_dry_run_clock_and_no_title_scraped_container(tmp_path: Path, monkeypatch) -> None:
    source = Path(CF.__file__).read_text(encoding="utf-8")
    for dead in ("DRY_RUN_HOURS", "newest_dry_run", "lock_paths", "cut_locks", "program_lock", "Carried forward from\" in"):
        assert dead not in source

    async def fake_checkpoint(wf, handle, *, archive=None, reason=None):
        return None

    monkeypatch.setattr(oc_export, "checkpoint", fake_checkpoint)

    store = _open_store(tmp_path)
    try:
        env = _seed_primary(store)
        room = Room.over(store)
        lib = tmp_path / "lib"
        nodes = {
            "u-from": ("u-from", "u-ms"),
            "u-to": ("u-to", "u-ms"),
            "[ap:H10001]": ("u-h1", "u-from"),
        }
        chains = {
            "u-from": ["u-ms", "u-from"],
            "u-to": ["u-ms", "u-to"],
            "[ap:H10001]": ["u-ms", "u-from", "u-h1"],
        }
        rem_nodes = [{"id": "u-from", "parent_id": "u-ms", "name": "Old Block", "note": "", "modifiedAt": 100}]
        wf = FakeWF(_tree_handlers(
            nodes, chains,
            export_fn=_make_export_handler("u-from", rem_nodes),
            delete_fn={"success": True, "detail": {"deleted_id": "u-from"}},
        ))
        # Direct --apply with ZERO prior dry run succeeds and creates one fresh Dock without listing --to children!
        res = run(CF.carry(
            wf, source="u-from", to="u-to", handles=["[ap:H10001]"], apply=True,
            room=room, store=store, env=env, library_dir=lib, carry_dir=tmp_path / "carry",
        ))
        assert res["outcome"] == "archived"
        assert not any(verb == "children" for _, verb, _ in wf.calls)
        assert any((fam, verb) == ("anchor", "dock.create") for fam, verb, _ in wf.calls)
    finally:
        store.close()


def test_lost_container_create_reply_refuses_zero_moves(tmp_path: Path) -> None:
    store = _open_store(tmp_path)
    try:
        env = _seed_primary(store)
        room = Room.over(store)
        nodes = {"u-from": ("u-from", "u-ms"), "u-to": ("u-to", "u-ms"), "[ap:H10001]": ("u-h1", "u-from")}
        chains = {
            "u-from": ["u-ms", "u-from"],
            "u-to": ["u-ms", "u-to"],
            "[ap:H10001]": ["u-ms", "u-from", "u-h1"],
        }
        wf = FakeWF(_tree_handlers(nodes, chains, dock_create=ConnectionError("lost reply")))
        with pytest.raises(CF.CarryRefused) as exc:
            run(CF.carry(
                wf, source="u-from", to="u-to", handles=["[ap:H10001]"], apply=True,
                room=room, store=store, env=env, carry_dir=tmp_path / "carry",
            ))
        assert exc.value.code == "container_create_uncertain"
        assert not any(verb in ("move", "delete") for _, verb, _ in wf.calls)
    finally:
        store.close()


def test_carry_refuses_enclosed_frozen_handle_zero_moves(tmp_path: Path) -> None:
    store = _open_store(tmp_path)
    try:
        env = _seed_primary(store)
        room = Room.over(store)
        nodes = {"u-from": ("u-from", "u-ms"), "u-to": ("u-to", "u-ms"), "[ap:H10001]": ("u-h1", "u-from")}
        chains = {
            "u-from": ["u-ms", "u-from"],
            "u-to": ["u-ms", "u-to"],
            "[ap:H10001]": ["u-ms", "u-from", "u-h1"],
        }
        wf = FakeWF(_tree_handlers(
            nodes, chains,
            freeze_status_fn={
                "success": True,
                "register": {"readable": True},
                "enclosing_frozen_roots": ["u-enclosing"],
                "pins": [],
                "registered_without_mark": [],
                "frozen_roots": [],
            },
        ))
        with pytest.raises(CF.CarryRefused) as exc:
            run(CF.carry(
                wf, source="u-from", to="u-to", handles=["[ap:H10001]"], apply=True,
                room=room, store=store, env=env, carry_dir=tmp_path / "carry",
            ))
        assert exc.value.code == "enclosed_by_frozen_root"
        assert not any(verb in ("dock.create", "move", "delete") for _, verb, _ in wf.calls)
    finally:
        store.close()


def test_carry_accepts_pinned_handle_and_uncontested_frozen_root_refuses_contested(tmp_path: Path) -> None:
    store = _open_store(tmp_path)
    try:
        env = _seed_primary(store)
        room = Room.over(store)
        nodes = {
            "u-from": ("u-from", "u-ms"),
            "u-to": ("u-to", "u-ms"),
            "[ap:PIN001]": ("u-pin", "u-from"),
            "[ap:FRZ001]": ("u-frz", "u-from"),
            "[ap:BAD001]": ("u-bad", "u-from"),
        }
        chains = {
            "u-from": ["u-ms", "u-from"],
            "u-to": ["u-ms", "u-to"],
            "[ap:PIN001]": ["u-ms", "u-from", "u-pin"],
            "[ap:FRZ001]": ["u-ms", "u-from", "u-frz"],
            "[ap:BAD001]": ["u-ms", "u-from", "u-bad"],
        }

        def fstatus(params: dict[str, Any]):
            h = params["handle"]
            if h == "u-pin":
                return {
                    "success": True, "register": {"readable": True},
                    "enclosing_frozen_roots": [], "pins": [{"node": "u-pin"}],
                    "registered_without_mark": [], "frozen_roots": [],
                }
            return {
                "success": True, "register": {"readable": True},
                "enclosing_frozen_roots": [], "pins": [],
                "registered_without_mark": [], "frozen_roots": [{"root": h}],
            }

        def fverify(params: dict[str, Any]):
            return {
                "success": True,
                "results": [
                    {"root": h, "answer": "changed" if h == "u-bad" else "equal"}
                    for h in params["handles"]
                ],
            }

        # Pinned handle + uncontested standalone frozen root -> both accepted!
        wf_ok = FakeWF(_tree_handlers(nodes, chains, freeze_status_fn=fstatus, freeze_verify_fn=fverify))
        res = run(CF.carry(
            wf_ok, source="u-from", to="u-to", handles=["[ap:PIN001]", "[ap:FRZ001]"], apply=False,
            room=room, store=store, env=env, carry_dir=tmp_path / "carry",
        ))
        assert res["outcome"] == "planned"
        assert [m["handle"] for m in res["maximal"]] == ["[ap:PIN001]", "[ap:FRZ001]"]

        # Contested standalone frozen root -> refused with zero creates/moves!
        wf_bad = FakeWF(_tree_handlers(nodes, chains, freeze_status_fn=fstatus, freeze_verify_fn=fverify))
        with pytest.raises(CF.CarryRefused) as exc:
            run(CF.carry(
                wf_bad, source="u-from", to="u-to", handles=["[ap:BAD001]"], apply=True,
                room=room, store=store, env=env, carry_dir=tmp_path / "carry",
            ))
        assert exc.value.code == "contested_frozen_carry_handle"
        assert not any(verb in ("dock.create", "move") for _, verb, _ in wf_bad.calls)
    finally:
        store.close()


def test_partial_move_retry_with_non_dedup_refresh_already_in_container(tmp_path: Path, monkeypatch) -> None:
    async def fake_checkpoint(wf, handle, *, archive=None, reason=None):
        return None

    monkeypatch.setattr(oc_export, "checkpoint", fake_checkpoint)

    store = _open_store(tmp_path)
    try:
        env = _seed_primary(store)
        room = Room.over(store)
        nodes = {
            "u-from": ("u-from", "u-ms"),
            "u-box": ("u-box", "u-to"),
            "[ap:H10001]": ("u-h1", "u-box"),   # already moved on attempt 1
            "[ap:H20001]": ("u-h2", "u-from"),  # still in --from
        }
        chains = {
            "u-from": ["u-ms", "u-from"],
            "u-box": ["u-ms", "u-to", "u-box"],
            "[ap:H10001]": ["u-ms", "u-to", "u-box", "u-h1"],
            "[ap:H20001]": ["u-ms", "u-from", "u-h2"],
        }
        rem_nodes = [{"id": "u-from", "parent_id": "u-ms", "name": "Old Block", "note": "", "modifiedAt": 100}]
        wf = FakeWF(_tree_handlers(
            nodes, chains,
            export_fn=_make_export_handler("u-from", rem_nodes),
            delete_fn={"success": True, "detail": {"deleted_id": "u-from"}},
        ))
        res = run(CF.carry(
            wf, source="u-from", container="u-box", handles=["[ap:H10001]", "[ap:H20001]"], apply=True,
            room=room, store=store, env=env, library_dir=tmp_path / "lib", carry_dir=tmp_path / "carry",
        ))
        assert res["outcome"] == "archived"
        assert [m["outcome"] for m in res["moves"]] == ["already_in_container", "moved"]
        moves = [p["node_handle"] for _, verb, p in wf.calls if verb == "move"]
        assert moves == ["u-h2"]
    finally:
        store.close()


def test_unreadable_not_found_refuses_never_already_archived(tmp_path: Path) -> None:
    store = _open_store(tmp_path)
    try:
        env = _seed_primary(store)
        room = Room.over(store)
        wf = FakeWF({
            ("system", "cache.refresh"): {"success": True, "deduplicated": False},
            ("node", "scry"): {"success": False, "error": {"code": "not_found", "message": "gone"}},
        })
        with pytest.raises(CF.CarryRefused) as exc:
            run(CF.carry(
                wf, source="u-gone", container="u-box", handles_none=True, apply=True,
                room=room, store=store, env=env,
            ))
        assert exc.value.code == "source_not_found"
    finally:
        store.close()


def test_positive_archived_true_with_required_handles_in_container_exits_zero(tmp_path: Path) -> None:
    store = _open_store(tmp_path)
    try:
        env = _seed_primary(store)
        room = Room.over(store)

        def scry(params: dict[str, Any]):
            h = params["root_handle"]
            if h == "u-from":
                return {
                    "success": True,
                    "root": {"id": "u-from", "name": "Old Block", "note": "", "parent_id": "u-ms"},
                    "archived": [{
                        "handle": "u-from",
                        "uuid": "u-from",
                        "archive_file": "E:\\Library\\workflowy\\old-block.json",
                        "archive_root": "u-from",
                    }],
                }
            if h == "u-box":
                return {"success": True, "root": {"id": "u-box", "name": "Box", "note": "", "parent_id": "u-to"}}
            if h == "[ap:H10001]":
                return {"success": True, "root": {"id": "u-h1", "name": "H1", "note": "", "parent_id": "u-box"}}
            return {"success": False, "error": {"code": "not_found", "message": "missing"}}

        wf = FakeWF({
            ("system", "cache.refresh"): {"success": True, "deduplicated": False},
            ("node", "scry"): scry,
            ("node", "ancestors"): lambda p: {
                "success": True,
                "rows": (
                    [{"id": "u-ms"}, {"id": "u-to"}, {"id": "u-box"}]
                    if p["node_handle"] == "u-box"
                    else [{"id": "u-ms"}, {"id": "u-to"}, {"id": "u-box"}, {"id": "u-h1"}]
                ),
            },
        })
        res = run(CF.carry(
            wf, source="u-from", container="u-box", handles=["[ap:H10001]"], apply=True,
            room=room, store=store, env=env, carry_dir=tmp_path / "carry",
        ))
        assert res["outcome"] == "already_archived"
        assert len(res["verified_handles"]) == 1
    finally:
        store.close()


def test_lost_delete_reply_keeps_export_and_retries_with_retry_n(tmp_path: Path, monkeypatch) -> None:
    async def fake_checkpoint(wf, handle, *, archive=None, reason=None):
        return None

    monkeypatch.setattr(oc_export, "checkpoint", fake_checkpoint)

    store = _open_store(tmp_path)
    try:
        env = _seed_primary(store)
        room = Room.over(store)
        lib = tmp_path / "lib"
        nodes = {"u-from": ("u-from", "u-ms"), "u-box": ("u-box", "u-to")}
        chains = {"u-from": ["u-ms", "u-from"], "u-box": ["u-ms", "u-to", "u-box"]}
        rem_nodes = [{"id": "u-from", "parent_id": "u-ms", "name": "Old Block", "note": "", "modifiedAt": 100}]

        # Attempt 1: delete raises lost reply -> export file is KEPT untouched!
        wf1 = FakeWF(_tree_handlers(
            nodes, chains,
            export_fn=_make_export_handler("u-from", rem_nodes),
            delete_fn=ConnectionError("connection dropped during delete"),
        ))
        with pytest.raises(CF.CarryRefused) as exc:
            run(CF.carry(
                wf1, source="u-from", container="u-box", handles_none=True, apply=True,
                room=room, store=store, env=env, library_dir=lib, carry_dir=tmp_path / "carry",
            ))
        assert exc.value.code == "exported_not_deleted"
        exports_after_1 = sorted((lib / "workflowy").glob("*.json"))
        assert len(exports_after_1) == 1
        first_export = exports_after_1[0]
        first_bytes = first_export.read_bytes()

        # Attempt 2: writes -retry-1 without touching or unlinking first export!
        wf2 = FakeWF(_tree_handlers(
            nodes, chains,
            export_fn=_make_export_handler("u-from", rem_nodes),
            delete_fn={"success": True, "detail": {"deleted_id": "u-from"}},
        ))
        res2 = run(CF.carry(
            wf2, source="u-from", container="u-box", handles_none=True, apply=True,
            room=room, store=store, env=env, library_dir=lib, carry_dir=tmp_path / "carry",
        ))
        assert res2["outcome"] == "archived"
        assert "-retry-1.json" in res2["archive"]["local_file"]
        assert first_export.read_bytes() == first_bytes
        assert len(list((lib / "workflowy").glob("*.json"))) == 2
    finally:
        store.close()


def test_unsealed_or_kept_remainder_refuses(tmp_path: Path) -> None:
    store = _open_store(tmp_path)
    try:
        # Program with lifecycle=None sits inside --from (not open, not kept, not sealed) -> remainder MUST refuse!
        _seed_program(store, "[ap:NULL01]", title="UnrecordedLife", lifecycle=None)
        env = _seed_primary(store)
        room = Room.over(store)
        nodes = {
            "u-from": ("u-from", "u-ms"),
            "u-to": ("u-to", "u-ms"),
            "[ap:NULL01]": ("u-null", "u-from"),
        }
        chains = {
            "u-from": ["u-ms", "u-from"],
            "u-to": ["u-ms", "u-to"],
            "[ap:NULL01]": ["u-ms", "u-from", "u-null"],
        }
        wf = FakeWF(_tree_handlers(nodes, chains))
        with pytest.raises(CF.CarryRefused) as exc:
            run(CF.carry(
                wf, source="u-from", to="u-to", apply=True,
                room=room, store=store, env=env, library_dir=tmp_path / "lib", carry_dir=tmp_path / "carry",
            ))
        assert exc.value.code == "unsealed_remainder_program"
        assert not any(verb in ("export", "delete") for _, verb, _ in wf.calls)
    finally:
        store.close()


def test_carry_to_passes_no_kind_parameter(tmp_path: Path, monkeypatch) -> None:
    async def fake_checkpoint(wf, handle, *, archive=None, reason=None):
        return None

    monkeypatch.setattr(oc_export, "checkpoint", fake_checkpoint)

    store = _open_store(tmp_path)
    try:
        env = _seed_primary(store)
        room = Room.over(store)
        nodes = {"u-from": ("u-from", "u-ms"), "u-to": ("u-to", "u-ms"), "[ap:H10001]": ("u-h1", "u-from")}
        chains = {
            "u-from": ["u-ms", "u-from"],
            "u-to": ["u-ms", "u-to"],
            "[ap:H10001]": ["u-ms", "u-from", "u-h1"],
        }
        rem_nodes = [{"id": "u-from", "parent_id": "u-ms", "name": "Old Block", "note": "", "modifiedAt": 100}]
        wf = FakeWF(_tree_handlers(
            nodes, chains,
            export_fn=_make_export_handler("u-from", rem_nodes),
            delete_fn={"success": True, "detail": {"deleted_id": "u-from"}},
        ))
        run(CF.carry(
            wf, source="u-from", to="u-to", handles=["[ap:H10001]"], apply=True,
            room=room, store=store, env=env, library_dir=tmp_path / "lib", carry_dir=tmp_path / "carry",
        ))
        creates = [p for fam, verb, p in wf.calls if (fam, verb) == ("anchor", "dock.create")]
        assert len(creates) == 1
        assert "record_kind" not in creates[0]
        assert "kind" not in creates[0]
        assert "refs" not in creates[0]
        assert creates[0]["ap_id"] == "auto"
        assert creates[0]["local"] is True
    finally:
        store.close()


def test_carry_receipts_count_retention_no_mtime_heuristic(tmp_path: Path) -> None:
    folder = tmp_path / "carry"
    folder.mkdir()
    names = [
        "carry-20261210T100000Z-dry.json",
        "carry-20261211T100000Z.json",
        "carry-20261212T100000Z-dry.json",
        "carry-20261213T100000Z.json",
    ]
    for idx, name in enumerate(names):
        p = folder / name
        p.write_text("{}", encoding="utf-8")
        inverted_ts = 1_700_000_000 + (len(names) - idx) * 1000
        os.utime(p, (inverted_ts, inverted_ts))

    started = datetime(2026, 12, 14, 10, 0, 0, tzinfo=timezone.utc)
    written, pruned = CF.write_receipt(started, {"apply": True}, folder=folder, keep=3)
    assert written.name == "carry-20261214T100000Z.json"
    assert pruned == ["carry-20261210T100000Z-dry.json", "carry-20261211T100000Z.json"]
    remaining = sorted(p.name for p in folder.iterdir())
    assert remaining == [
        "carry-20261212T100000Z-dry.json",
        "carry-20261213T100000Z.json",
        "carry-20261214T100000Z.json",
    ]
