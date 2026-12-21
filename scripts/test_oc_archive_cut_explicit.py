"""Unit 7 checkpoint 7c+7d tests for U7-P3 explicit oc_archive_cut and reply-only ScryArtifacts."""
from __future__ import annotations

import asyncio
import hashlib
import json
from pathlib import Path
from typing import Any

import pytest

from engine.operations import schema as operations_schema
from engine.purge import schema as purge_schema
from engine.room import Room
from engine.state import schema as state_schema
from engine.store import Store
import oc_archive_cut as C
import oc_export


PROG = "[ap:PROG01]"


def run(coro):
    return asyncio.run(coro)


def _open_store(tmp_path: Path) -> Store:
    store = Store.open(tmp_path / "engine.sqlite3", create=True)
    state_schema.ensure(store)
    # [ap:40QKKD] rev 5 §2.2: Room.program reads purges via session projection.
    purge_schema.ensure(store)
    operations_schema.ensure(store)
    return store


def _seed_program(store: Store, pid: str = PROG, *, title: str = "Demo Program", lifecycle: str = "open") -> None:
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


def _seed_caller(
    store: Store,
    sid: str,
    *,
    seat: str,
    binding_secret: str = "secret-1",
) -> dict[str, str]:
    binding_sha = hashlib.sha256(binding_secret.encode("utf-8")).hexdigest()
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
                ?, 'claude', ?, NULL, NULL, 'conductor',
                'm', NULL, NULL, NULL,
                1, 100, 200, 'boot-1', ?,
                NULL, NULL, ?, 1, 1, NULL,
                0, NULL, NULL,
                NULL, NULL, NULL,
                100.0, NULL, NULL, NULL,
                NULL, ?, NULL, NULL, NULL,
                NULL, 0, NULL, NULL, NULL
            )""",
            (
                sid,
                PROG if seat.startswith("program:") else None,
                binding_sha,
                seat,
                "program" if seat.startswith("program:") else None,
            ),
        )
    return {
        "CC_CONTEXT_EXECUTION_ID": sid,
        "CC_CONTEXT_GENERATION": "1",
        "CC_CONTEXT_BINDING": binding_secret,
    }


class FakeWF:
    """Recorded NEXUS fake supporting refresh, scry, ancestors, freeze, dock.create, move, children, export, delete."""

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
        if spec is None:
            return json.dumps({"success": True})
        return json.dumps(spec)


def _children_daemon_contract(children: list[dict[str, Any]]):
    """node.children as the NEXUS daemon validates it (params_schema: root_handle required, no other key).

    The reply for a wrong key is the daemon's own live refusal (12-21: ``{"node_handle": ...}`` was refused
    with missing_parameter/forbidden_parameter), so a caller that drifts from the contract fails here as it
    fails live, instead of a params-blind fake returning children anyway.
    """

    def _handle(params: dict[str, Any]):
        extra = sorted(k for k in params if k != "root_handle")
        if "root_handle" not in params or extra:
            return {
                "success": False,
                "operation": "node.children",
                "error": {
                    "code": "missing_parameter" if "root_handle" not in params else "forbidden_parameter",
                    "message": f"missing required parameter 'root_handle'; forbidden parameter(s) {extra}; allowed parameters: ['root_handle']",
                },
            }
        return {"success": True, "cache_backed": True, "root": {"id": params["root_handle"], "name": "Cut Dock"},
                "child_count": len(children), "children": children}

    return _handle


def _scry_live(nodes: dict[str, tuple[str, str | None]]):
    def _handle(params: dict[str, Any]):
        h = params["root_handle"]
        if h not in nodes:
            return {"success": False, "error": {"code": "not_found", "message": f"missing {h}"}}
        uid, parent = nodes[h]
        return {"success": True, "root": {"id": uid, "name": h, "note": "", "parent_id": parent}}

    return _handle


def _ancestors_from_map(chains: dict[str, list[str]]):
    def _handle(params: dict[str, Any]):
        h = params["root_handle"] if "root_handle" in params else params["node_handle"]
        chain = chains.get(h)
        if not chain:
            return {"success": False, "error": {"code": "not_found", "message": f"missing {h}"}}
        return {"success": True, "rows": [{"id": x, "name": x} for x in chain]}

    return _handle


def test_cut_names_pages_and_target_and_validates_before_create(tmp_path: Path) -> None:
    store = _open_store(tmp_path)
    try:
        _seed_program(store)
        env = _seed_caller(store, "cc-11111111-1111-1111-1111-111111111111", seat=f"program:{PROG}")
        room = Room.over(store)
        ledger = tmp_path / "cuts.jsonl"

        nodes = {
            PROG: ("u-prog", "u-root"),
            "u-parent": ("u-parent", "u-root"),
            "[ap:PAG001]": ("u-p1", "u-prog"),
            "[ap:PAG002]": ("u-p2", "u-prog"),
        }
        chains = {
            PROG: ["u-root", "u-prog"],
            "u-parent": ["u-root", "u-parent"],
            "[ap:PAG001]": ["u-root", "u-prog", "u-p1"],
            "[ap:PAG002]": ["u-root", "u-prog", "u-p2"],
        }
        # PAG002 is NOT frozen -> must refuse BEFORE dock.create and BEFORE any node.move!
        wf = FakeWF({
            ("system", "cache.refresh"): {"success": True, "deduplicated": False},
            ("node", "scry"): _scry_live(nodes),
            ("node", "ancestors"): _ancestors_from_map(chains),
            ("node", "freeze.status"): lambda p: {
                "success": True,
                "register": {"readable": True},
                "enclosing_frozen_roots": [],
                "pins": [],
                "registered_without_mark": [],
                "frozen_roots": [{"root": "u-p1"}] if p["handle"] == "u-p1" else [],
            },
            ("node", "freeze.verify"): lambda p: {
                "success": True,
                "results": [{"root": h, "answer": "equal"} for h in p["handles"]],
            },
            ("anchor", "dock.create"): {"success": True, "detail": {"uuid": "u-created", "ap_id": "[ap:NEW001]"}},
            ("node", "move"): {"success": True},
        })

        with pytest.raises(C.CutRefused) as exc:
            run(C.apply_cut(
                wf, PROG, ["[ap:PAG001]", "[ap:PAG002]"],
                create_target=True, parent="u-parent", name="Cut Dock",
                apply=True, room=room, store=store, env=env, ledger=ledger,
            ))
        assert exc.value.code == "unfrozen_cut_handle"
        assert not any(verb == "dock.create" for _, verb, _ in wf.calls)
        assert not any(verb == "move" for _, verb, _ in wf.calls)
        assert not ledger.exists()

        # When both pages are valid frozen roots, create-target creates Dock, moves both, and writes receipt.
        wf2 = FakeWF({
            ("system", "cache.refresh"): {"success": True, "deduplicated": False},
            ("node", "scry"): _scry_live(nodes),
            ("node", "ancestors"): _ancestors_from_map(chains),
            ("node", "freeze.status"): lambda p: {
                "success": True,
                "register": {"readable": True},
                "enclosing_frozen_roots": [],
                "pins": [],
                "registered_without_mark": [],
                "frozen_roots": [{"root": p["handle"]}],
            },
            ("node", "freeze.verify"): lambda p: {
                "success": True,
                "results": [{"root": h, "answer": "equal"} for h in p["handles"]],
            },
            ("anchor", "dock.create"): {"success": True, "detail": {"uuid": "u-created", "ap_id": "[ap:NEW001]"}},
            ("node", "move"): {"success": True},
        })
        res = run(C.apply_cut(
            wf2, PROG, ["[ap:PAG001]", "[ap:PAG002]"],
            create_target=True, parent="u-parent", name="Cut Dock",
            apply=True, room=room, store=store, env=env, ledger=ledger,
        ))
        assert res["moved"] == ["u-p1", "u-p2"]
        assert res["dock"] == "u-created"
        events = C.ledger_read(ledger)
        assert len(events) == 1 and events[0]["event"] == "cut" and events[0]["frozen_roots"] == ["u-p1", "u-p2"]
    finally:
        store.close()


@pytest.mark.parametrize(
    ("second_register", "second_code"),
    [({"readable": True}, "enclosed_by_frozen_root"),
     ({"readable": False}, "freeze_register_unreadable")],
)
def test_apply_cut_collects_each_live_shape_refusal_before_any_move(
    tmp_path: Path, second_register, second_code: str,
) -> None:
    """The production producer, not a cut stub, must judge both queued handles."""
    store = _open_store(tmp_path)
    try:
        _seed_program(store)
        env = _seed_caller(store, "cc-11111111-1111-1111-1111-111111111191", seat=f"program:{PROG}")
        nodes = {
            PROG: ("u-prog", "u-root"), "u-parent": ("u-parent", "u-root"),
            "[ap:PAG001]": ("u-p1", "u-prog"), "[ap:PAG002]": ("u-p2", "u-prog"),
        }
        chains = {
            PROG: ["u-root", "u-prog"], "u-parent": ["u-root", "u-parent"],
            "[ap:PAG001]": ["u-root", "u-prog", "u-p1"],
            "[ap:PAG002]": ["u-root", "u-prog", "u-p2"],
        }
        wf = FakeWF({
            ("system", "cache.refresh"): {"success": True, "deduplicated": False},
            ("node", "scry"): _scry_live(nodes),
            ("node", "ancestors"): _ancestors_from_map(chains),
            ("node", "freeze.status"): lambda p: {
                "success": True,
                "register": {"readable": True} if p["handle"] == "u-p1" else second_register,
                # Live inclusive shape for a page under a frozen ancestor: the ancestor, then itself.
                "enclosing_frozen_roots": ["u-frozen-ancestor", p["handle"]],
                "pins": [], "registered_without_mark": [],
                "frozen_roots": [{"root": p["handle"]}],
            },
        })
        ledger = tmp_path / "cuts.jsonl"
        with pytest.raises(C.CutRefused) as raised:
            run(C.apply_cut(
                wf, PROG, ["[ap:PAG001]", "[ap:PAG002]"],
                create_target=True, parent="u-parent", apply=True,
                room=Room.over(store), store=store, env=env, ledger=ledger,
            ))
        # Check attempted effects even when the old first-refusal implementation fails below.
        assert not any(verb in ("dock.create", "move") for _, verb, _ in wf.calls)
        assert not ledger.exists()
        second_message = (
            "handle [ap:PAG002] (u-p2) lies inside an enclosing frozen root"
            if second_code == "enclosed_by_frozen_root" else "freeze register unreadable for u-p2"
        )
        assert raised.value.refusals == [
            {"uuid": "u-p1", "code": "enclosed_by_frozen_root",
             "message": "handle [ap:PAG001] (u-p1) lies inside an enclosing frozen root"},
            {"uuid": "u-p2", "code": second_code, "message": second_message},
        ]
        assert [p["handle"] for _, verb, p in wf.calls if verb == "freeze.status"] == ["u-p1", "u-p2"]
    finally:
        store.close()


def test_cut_refused_defaults_to_no_per_handle_refusals() -> None:
    assert C.CutRefused("invalid_argument", "bad cut arguments").refusals is None


def test_move_root_to_explicit_i3_and_lock_check(tmp_path: Path) -> None:
    store = _open_store(tmp_path)
    try:
        _seed_program(store)
        env = _seed_caller(store, "cc-11111111-1111-1111-1111-111111111112", seat="role:primary")
        room = Room.over(store)

        nodes = {PROG: ("u-prog", "u-old"), "u-dest": ("u-dest", "u-root")}
        chains = {PROG: ["u-root", "u-old", "u-prog"], "u-dest": ["u-root", "u-dest"]}

        # Unattested caller refused with zero calls.
        wf = FakeWF({})
        with pytest.raises(C.CutRefused) as exc:
            run(C.move_root_to(wf, PROG, "u-dest", apply=True, room=room, store=store, env={}))
        assert exc.value.code == "no_identity"
        assert wf.calls == []

        # Enclosed frozen root refused before move.
        wf_locked = FakeWF({
            ("system", "cache.refresh"): {"success": True, "deduplicated": False},
            ("node", "scry"): _scry_live(nodes),
            ("node", "ancestors"): _ancestors_from_map(chains),
            ("node", "freeze.status"): {
                "success": True,
                "register": {"readable": True},
                "enclosing_frozen_roots": ["u-old"],
                "pins": [],
                "registered_without_mark": [],
                "frozen_roots": [],
            },
        })
        with pytest.raises(C.CutRefused) as exc2:
            run(C.move_root_to(wf_locked, PROG, "u-dest", apply=True, room=room, store=store, env=env))
        assert exc2.value.code == "enclosed_by_frozen_root"
        assert not any(verb == "move" for _, verb, _ in wf_locked.calls)

        # Clean lock -> moves root explicitly.
        wf_ok = FakeWF({
            ("system", "cache.refresh"): {"success": True, "deduplicated": False},
            ("node", "scry"): _scry_live(nodes),
            ("node", "ancestors"): _ancestors_from_map(chains),
            ("node", "freeze.status"): {
                "success": True,
                "register": {"readable": True},
                "enclosing_frozen_roots": [],
                "pins": [],
                "registered_without_mark": [],
                "frozen_roots": [],
            },
            ("node", "move"): {"success": True},
        })
        res = run(C.move_root_to(wf_ok, PROG, "u-dest", apply=True, room=room, store=store, env=env))
        assert res["moved"] is True
        assert any(verb == "move" and p["node_handle"] == "u-prog" and p["parent_handle"] == "u-dest"
                   for _, verb, p in wf_ok.calls)
    finally:
        store.close()


def test_cut_idempotent_retry_with_non_dedup_refresh_and_already_in_target(tmp_path: Path) -> None:
    store = _open_store(tmp_path)
    try:
        _seed_program(store)
        env = _seed_caller(store, "cc-11111111-1111-1111-1111-111111111113", seat="role:primary")
        room = Room.over(store)
        ledger = tmp_path / "cuts.jsonl"

        nodes = {
            PROG: ("u-prog", "u-root"),
            "u-dock": ("u-dock", "u-root"),
            "[ap:PAG001]": ("u-p1", "u-dock"),   # already moved on attempt 1
            "[ap:PAG002]": ("u-p2", "u-prog"),   # still remaining
        }
        chains = {
            PROG: ["u-root", "u-prog"],
            "u-dock": ["u-root", "u-dock"],
            "[ap:PAG001]": ["u-root", "u-dock", "u-p1"],
            "[ap:PAG002]": ["u-root", "u-prog", "u-p2"],
        }

        # Deduplicated cache refresh refuses before any inspection or move.
        wf_dedup = FakeWF({("system", "cache.refresh"): {"success": True, "deduplicated": True}})
        with pytest.raises(C.CutRefused) as exc:
            run(C.apply_cut(
                wf_dedup, PROG, ["[ap:PAG001]", "[ap:PAG002]"],
                target="u-dock", apply=True, room=room, store=store, env=env, ledger=ledger,
            ))
        assert exc.value.code == "cache_refresh_deduplicated"

        # Non-deduplicated refresh skips PAG001 (already_in_target) and moves only PAG002.
        wf_retry = FakeWF({
            ("system", "cache.refresh"): {"success": True, "deduplicated": False},
            ("node", "scry"): _scry_live(nodes),
            ("node", "ancestors"): _ancestors_from_map(chains),
            ("node", "freeze.status"): lambda p: {
                "success": True,
                "register": {"readable": True},
                "enclosing_frozen_roots": [],
                "pins": [],
                "registered_without_mark": [],
                "frozen_roots": [{"root": p["handle"]}],
            },
            ("node", "freeze.verify"): lambda p: {
                "success": True,
                "results": [{"root": h, "answer": "equal"} for h in p["handles"]],
            },
            ("node", "move"): {"success": True},
        })
        res = run(C.apply_cut(
            wf_retry, PROG, ["[ap:PAG001]", "[ap:PAG002]"],
            target="u-dock", apply=True, room=room, store=store, env=env, ledger=ledger,
        ))
        assert res["already_in_target"] == ["u-p1"]
        assert res["moved"] == ["u-p2"]
        moves = [p["node_handle"] for _, verb, p in wf_retry.calls if verb == "move"]
        assert moves == ["u-p2"]
    finally:
        store.close()


def test_cut_collapses_nested_handles_to_outermost_root(tmp_path: Path) -> None:
    """Nested frozen picks move once, as their outermost root; the inner pick is reported, not refused."""
    store = _open_store(tmp_path)
    try:
        _seed_program(store)
        env = _seed_caller(store, "cc-11111111-1111-1111-1111-111111111115", seat="role:primary")
        room = Room.over(store)
        ledger = tmp_path / "cuts.jsonl"

        nodes = {
            PROG: ("u-prog", "u-root"),
            "u-dock": ("u-dock", "u-root"),
            "[ap:OUT001]": ("u-out", "u-prog"),
            "[ap:INN001]": ("u-in", "u-out"),
            "[ap:DEE001]": ("u-deep", "u-in"),
            "[ap:SIB001]": ("u-sib", "u-prog"),
        }
        chains = {
            PROG: ["u-root", "u-prog"],
            "u-dock": ["u-root", "u-dock"],
            "[ap:OUT001]": ["u-root", "u-prog", "u-out"],
            "[ap:INN001]": ["u-root", "u-prog", "u-out", "u-in"],
            "[ap:DEE001]": ["u-root", "u-prog", "u-out", "u-in", "u-deep"],
            "[ap:SIB001]": ["u-root", "u-prog", "u-sib"],
        }
        status_asked: list[str] = []

        def _status(p: dict[str, Any]) -> dict[str, Any]:
            status_asked.append(p["handle"])
            return {
                "success": True,
                "register": {"readable": True},
                "enclosing_frozen_roots": [],
                "pins": [],
                "registered_without_mark": [],
                "frozen_roots": [{"root": p["handle"]}],
            }

        wf = FakeWF({
            ("system", "cache.refresh"): {"success": True, "deduplicated": False},
            ("node", "scry"): _scry_live(nodes),
            ("node", "ancestors"): _ancestors_from_map(chains),
            ("node", "freeze.status"): _status,
            ("node", "freeze.verify"): lambda p: {
                "success": True,
                "results": [{"root": h, "answer": "equal"} for h in p["handles"]],
            },
            ("node", "move"): {"success": True},
        })

        # Inner and deeper picks listed before their outer root; a duplicate pick too.
        res = run(C.apply_cut(
            wf, PROG, ["[ap:DEE001]", "[ap:INN001]", "[ap:OUT001]", "[ap:SIB001]", "[ap:OUT001]"],
            target="u-dock", apply=True, room=room, store=store, env=env, ledger=ledger,
        ))
        assert res["moved"] == ["u-out", "u-sib"]
        assert {(s["uuid"], s["subsumed_under_uuid"]) for s in res["subsumed"]} == {
            ("u-deep", "u-out"),
            ("u-in", "u-out"),
        }
        moves = [p["node_handle"] for _, verb, p in wf.calls if verb == "move"]
        assert moves == ["u-out", "u-sib"]
        assert "u-in" not in status_asked and "u-deep" not in status_asked
    finally:
        store.close()


def test_cut_refuses_unfrozen_or_pinned(tmp_path: Path) -> None:
    store = _open_store(tmp_path)
    try:
        _seed_program(store)
        env = _seed_caller(store, "cc-11111111-1111-1111-1111-111111111114", seat="role:primary")
        room = Room.over(store)
        ledger = tmp_path / "cuts.jsonl"

        nodes = {
            PROG: ("u-prog", "u-root"),
            "u-dock": ("u-dock", "u-root"),
            "[ap:OUT001]": ("u-out", "u-prog"),
            "[ap:INN001]": ("u-in", "u-out"),
            "[ap:PIN001]": ("u-pin", "u-prog"),
        }
        chains = {
            PROG: ["u-root", "u-prog"],
            "u-dock": ["u-root", "u-dock"],
            "[ap:OUT001]": ["u-root", "u-prog", "u-out"],
            "[ap:INN001]": ["u-root", "u-prog", "u-out", "u-in"],
            "[ap:PIN001]": ["u-root", "u-prog", "u-pin"],
        }

        wf = FakeWF({
            ("system", "cache.refresh"): {"success": True, "deduplicated": False},
            ("node", "scry"): _scry_live(nodes),
            ("node", "ancestors"): _ancestors_from_map(chains),
            ("node", "freeze.status"): lambda p: {
                "success": True,
                "register": {"readable": True},
                "enclosing_frozen_roots": [],
                "pins": [{"node": "u-pin"}] if p["handle"] == "u-pin" else [],
                "registered_without_mark": [],
                "frozen_roots": [{"root": p["handle"]}],
            },
        })

        with pytest.raises(C.CutRefused) as exc_pin:
            run(C.apply_cut(
                wf, PROG, ["[ap:PIN001]"],
                target="u-dock", apply=True, room=room, store=store, env=env, ledger=ledger,
            ))
        assert exc_pin.value.code == "pinned_target"
        assert not any(verb == "move" for _, verb, _ in wf.calls)
    finally:
        store.close()


def test_cut_lost_create_target_reply_refuses_container_create_uncertain(tmp_path: Path) -> None:
    store = _open_store(tmp_path)
    try:
        _seed_program(store)
        env = _seed_caller(store, "cc-11111111-1111-1111-1111-111111111115", seat="role:primary")
        room = Room.over(store)
        ledger = tmp_path / "cuts.jsonl"

        nodes = {PROG: ("u-prog", "u-root"), "u-parent": ("u-parent", "u-root"), "[ap:PAG001]": ("u-p1", "u-prog")}
        chains = {PROG: ["u-root", "u-prog"], "u-parent": ["u-root", "u-parent"], "[ap:PAG001]": ["u-root", "u-prog", "u-p1"]}

        wf = FakeWF({
            ("system", "cache.refresh"): {"success": True, "deduplicated": False},
            ("node", "scry"): _scry_live(nodes),
            ("node", "ancestors"): _ancestors_from_map(chains),
            ("node", "freeze.status"): {
                "success": True,
                "register": {"readable": True},
                "enclosing_frozen_roots": [],
                "pins": [],
                "registered_without_mark": [],
                "frozen_roots": [{"root": "u-p1"}],
            },
            ("node", "freeze.verify"): {"success": True, "results": [{"root": "u-p1", "answer": "equal"}]},
            ("anchor", "dock.create"): ConnectionError("socket reset before reply"),
        })

        with pytest.raises(C.CutRefused) as exc:
            run(C.apply_cut(
                wf, PROG, ["[ap:PAG001]"],
                create_target=True, parent="u-parent", name="Cut Dock",
                apply=True, room=room, store=store, env=env, ledger=ledger,
            ))
        assert exc.value.code == "container_create_uncertain"
        assert "anchor.dock.peek" in exc.value.message
        assert not any(verb == "move" for _, verb, _ in wf.calls)
        assert not ledger.exists()
    finally:
        store.close()


def test_export_cut_dock_refuses_unreadable_not_found_never_already_archived(tmp_path: Path) -> None:
    store = _open_store(tmp_path)
    try:
        env = _seed_caller(store, "cc-11111111-1111-1111-1111-111111111116", seat="role:primary")
        ledger = tmp_path / "cuts.jsonl"
        wf = FakeWF({
            ("system", "cache.refresh"): {"success": True, "deduplicated": False},
            ("node", "scry"): {"success": False, "error": {"code": "not_found", "message": "not found"}},
        })
        with pytest.raises(C.CutRefused) as exc:
            run(C.export_cut_dock(wf, "[ap:GONE01]", apply=True, store=store, env=env, ledger=ledger))
        assert exc.value.code == "source_not_found"
    finally:
        store.close()


def test_export_cut_dock_positive_archived_missing_ledger_receipt_refuses(tmp_path: Path) -> None:
    store = _open_store(tmp_path)
    try:
        env = _seed_caller(store, "cc-11111111-1111-1111-1111-111111111117", seat="role:primary")
        ledger = tmp_path / "cuts.jsonl"
        wf = FakeWF({
            ("system", "cache.refresh"): {"success": True, "deduplicated": False},
            ("node", "scry"): {
                "success": True,
                "root": {"id": "u-dock-arch", "name": "Cut Dock", "note": "", "parent_id": "u-p"},
                "archived": [{
                    "handle": "[ap:DOCK01]",
                    "uuid": "u-dock-arch",
                    "archive_file": "E:\\Library\\workflowy\\cut.json",
                    "archive_root": "u-dock-arch",
                }],
            },
        })
        with pytest.raises(C.CutRefused) as exc:
            run(C.export_cut_dock(wf, "[ap:DOCK01]", apply=True, store=store, env=env, ledger=ledger))
        assert exc.value.code == "already_archived_missing_ledger_receipt"

        # Once a delete receipt is present, retry returns already_archived cleanly.
        C.ledger_append({"event": "delete", "dock": "u-dock-arch", "file": "cut.json"}, path=ledger)
        res = run(C.export_cut_dock(wf, "[ap:DOCK01]", apply=True, store=store, env=env, ledger=ledger))
        assert res["outcome"] == "already_archived"
    finally:
        store.close()


def test_export_cut_dock_refuses_unfrozen_child(tmp_path: Path, monkeypatch) -> None:
    store = _open_store(tmp_path)
    try:
        env = _seed_caller(store, "cc-11111111-1111-1111-1111-111111111118", seat="role:primary")
        ledger = tmp_path / "cuts.jsonl"
        wf = FakeWF({
            ("system", "cache.refresh"): {"success": True, "deduplicated": False},
            ("node", "scry"): {
                "success": True,
                "root": {"id": "u-dock", "name": "Cut Dock", "note": "", "parent_id": "u-p"},
            },
            ("node", "freeze.status"): {
                "success": True,
                "register": {"readable": True},
                "enclosing_frozen_roots": [],
                "pins": [],
                "registered_without_mark": [],
                "frozen_roots": [{"root": "u-c1"}],
            },
            ("node", "children"): _children_daemon_contract(
                [{"id": "u-c1", "name": "Frozen"}, {"id": "u-c2", "name": "LiveUnfrozen"}],
            ),
        })
        with pytest.raises(C.CutRefused) as exc:
            run(C.export_cut_dock(wf, "[ap:DOCK02]", apply=True, store=store, env=env, ledger=ledger, library_dir=tmp_path))
        assert exc.value.code == "unfrozen_child_in_cut_dock"
        assert [p for _, verb, p in wf.calls if verb == "children"] == [{"root_handle": "u-dock"}]
        assert "u-c2" in exc.value.message
        assert not any(verb in ("export", "delete") for _, verb, _ in wf.calls)
    finally:
        store.close()


def test_direct_child_ids_calls_node_children_by_root_handle() -> None:
    # The export reads the cut Dock's direct children through node.children, whose only parameter is
    # root_handle; the 12-21 Sample Swarm export was refused live when this call sent node_handle.
    wf = FakeWF({("node", "children"): _children_daemon_contract([{"id": "u-c1", "name": "Frozen"}])})
    assert run(C._direct_child_ids(wf, "u-dock")) == ["u-c1"]
    assert wf.calls == [("node", "children", {"root_handle": "u-dock"})]


def test_malformed_ledger_line_refuses(tmp_path: Path) -> None:
    ledger = tmp_path / "cuts.jsonl"
    ledger.write_text('{"event":"cut"}\nnot-json\n', encoding="utf-8")
    with pytest.raises(C.LedgerMalformedError) as exc:
        C.ledger_read(ledger)
    assert exc.value.code == "ledger_malformed"
    assert exc.value.line == 2


def test_scry_artifacts_reply_only_no_powershell_no_listdir_unlink(tmp_path: Path) -> None:
    # Deleted methods are genuinely absent.
    for dead in ("keystone_directory", "before_scry", "identify_keystone", "fingerprint"):
        assert not hasattr(C.ScryArtifacts, dead)

    # Reply-named keystone inside nexus_backups is unlinked; unrelated sibling files are never touched.
    backups = tmp_path / "nexus_backups"
    backups.mkdir()
    reply_file = backups / "owned-copy.json"
    reply_file.write_text("{}", encoding="utf-8")
    sibling_file = backups / "unrelated.json"
    sibling_file.write_text("{}", encoding="utf-8")
    outside_file = tmp_path / "outside.json"
    outside_file.write_text("{}", encoding="utf-8")

    art = C.ScryArtifacts(directory=tmp_path / "scry")
    out = art.output()
    out.write_text("{}", encoding="utf-8")

    assert art.keystone({"keystone_backup_path": str(outside_file)}) is None
    assert outside_file.exists()

    owned = art.keystone({"keystone_backup_path": str(reply_file)})
    assert owned == reply_file
    art.consumed(out, owned)
    art.close()

    assert not reply_file.exists()
    assert sibling_file.exists()
    assert outside_file.exists()


def test_no_env_overrides(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("OC_ARCHIVE_LEDGER", str(tmp_path / "env-ledger.jsonl"))
    monkeypatch.setenv("OC_ARCHIVE_CUT_SCRY_DIR", str(tmp_path / "env-scry"))
    monkeypatch.setenv("OC_ARCHIVE_CUT_KEYSTONE_DIR", str(tmp_path / "env-keys"))

    assert C.ledger_path() == C.DEFAULT_LEDGER_PATH
    assert C.ledger_path(tmp_path / "explicit.jsonl") == tmp_path / "explicit.jsonl"

    art_default = C.ScryArtifacts()
    assert art_default.base == C.SCRY_DIR
    art_explicit = C.ScryArtifacts(directory=tmp_path / "explicit-scry")
    assert art_explicit.base == tmp_path / "explicit-scry"


def test_create_target_passes_no_kind_parameter(tmp_path: Path) -> None:
    store = _open_store(tmp_path)
    try:
        _seed_program(store)
        env = _seed_caller(store, "cc-11111111-1111-1111-1111-111111111119", seat="role:primary")
        room = Room.over(store)
        ledger = tmp_path / "cuts.jsonl"
        nodes = {PROG: ("u-prog", "u-root"), "u-parent": ("u-parent", "u-root"), "[ap:PAG001]": ("u-p1", "u-prog")}
        chains = {PROG: ["u-root", "u-prog"], "u-parent": ["u-root", "u-parent"], "[ap:PAG001]": ["u-root", "u-prog", "u-p1"]}

        wf = FakeWF({
            ("system", "cache.refresh"): {"success": True, "deduplicated": False},
            ("node", "scry"): _scry_live(nodes),
            ("node", "ancestors"): _ancestors_from_map(chains),
            ("node", "freeze.status"): {
                "success": True,
                "register": {"readable": True},
                "enclosing_frozen_roots": [],
                "pins": [],
                "registered_without_mark": [],
                "frozen_roots": [{"root": "u-p1"}],
            },
            ("node", "freeze.verify"): {"success": True, "results": [{"root": "u-p1", "answer": "equal"}]},
            ("anchor", "dock.create"): {"success": True, "detail": {"uuid": "u-created", "ap_id": "[ap:NEW002]"}},
            ("node", "move"): {"success": True},
        })
        run(C.apply_cut(
            wf, PROG, ["[ap:PAG001]"],
            create_target=True, parent="u-parent", name="Cut Dock",
            apply=True, room=room, store=store, env=env, ledger=ledger,
        ))
        create_calls = [p for fam, verb, p in wf.calls if (fam, verb) == ("anchor", "dock.create")]
        assert len(create_calls) == 1
        params = create_calls[0]
        assert "record_kind" not in params
        assert "kind" not in params
        assert "refs" not in params
        assert params["ap_id"] == "auto"
        assert params["local"] is True
    finally:
        store.close()


def test_set_cut_target_validates_live_nexus_authority_and_records_in_operations(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """WO-16 (F5): oc.sh archive_cut target P D attests program:<P>/role:primary, validates live
    NEXUS handle/ancestry outside SQLite, and writes F8 operations.archive_targets."""
    import engine.store as store_mod

    store = _open_store(tmp_path)
    try:
        _seed_program(store, PROG, title="TargetProg", lifecycle="open")
        _seed_program(store, "[ap:OTHER1]", title="OtherProg", lifecycle="open")
        lead_env = _seed_caller(store, "cc-11111111-1111-1111-1111-111111111121", seat=f"program:{PROG}")
        other_env = _seed_caller(store, "cc-11111111-1111-1111-1111-111111111122", seat="program:[ap:OTHER1]")
        primary_env = _seed_caller(store, "cc-11111111-1111-1111-1111-111111111123", seat="role:primary")
        room = Room.over(store)

        nodes = {
            PROG: ("u-prog", "u-root"),
            "[ap:DCK001]": ("u-dock-1", "u-root"),
            "[ap:DCK002]": ("u-dock-2", "u-root"),
            "[ap:INPRG1]": ("u-inside", "u-prog"),
        }
        chains = {
            PROG: ["u-root", "u-prog"],
            "[ap:DCK001]": ["u-root", "u-dock-1"],
            "[ap:DCK002]": ["u-root", "u-dock-2"],
            "[ap:INPRG1]": ["u-root", "u-prog", "u-inside"],
        }

        def _make_wf() -> FakeWF:
            return FakeWF({
                ("system", "cache.refresh"): {"success": True, "deduplicated": False},
                ("node", "scry"): _scry_live(nodes),
                ("node", "ancestors"): _ancestors_from_map(chains),
            })

        # 1) Unattested and unauthorized callers refuse with zero NEXUS calls.
        wf_empty = _make_wf()
        with pytest.raises(C.CutRefused) as exc_no_id:
            run(C.set_cut_target(wf_empty, PROG, "[ap:DCK001]", room=room, store=store, env={}))
        assert exc_no_id.value.code == "no_identity"
        assert wf_empty.calls == []

        with pytest.raises(C.CutRefused) as exc_other:
            run(C.set_cut_target(wf_empty, PROG, "[ap:DCK001]", room=room, store=store, env=other_env))
        assert exc_other.value.code == "seat_not_held"
        assert wf_empty.calls == []

        # 2) Missing target in NEXUS refuses source_not_found and writes nothing.
        wf_miss = _make_wf()
        with pytest.raises(C.CutRefused) as exc_miss:
            run(C.set_cut_target(wf_miss, PROG, "[ap:MISS01]", room=room, store=store, env=lead_env))
        assert exc_miss.value.code == "source_not_found"
        assert room.archive_target(PROG)["code"] == "not_found"

        # 3) Target inside program root refuses invalid_target_topology and writes nothing.
        wf_in = _make_wf()
        with pytest.raises(C.CutRefused) as exc_in:
            run(C.set_cut_target(wf_in, PROG, "[ap:INPRG1]", room=room, store=store, env=lead_env))
        assert exc_in.value.code == "invalid_target_topology"
        assert room.archive_target(PROG)["code"] == "not_found"

        # 4) Program lead records live external Dock -> Room.archive_target(PROG) reads it back.
        wf_ok = _make_wf()
        res = run(C.set_cut_target(wf_ok, PROG, "[ap:dck001]", room=room, store=store, env=lead_env, now=500.0))
        assert res["program"] == PROG
        assert res["dock"] == "[ap:DCK001]"
        assert res["dock_uuid"] == "u-dock-1"
        assert res["set_by"] == "cc-11111111-1111-1111-1111-111111111121"
        ans = room.archive_target(PROG)
        assert ans["ok"] is True
        assert ans["data"]["dock"] == "[ap:DCK001]"
        assert ans["data"]["set_by"] == "cc-11111111-1111-1111-1111-111111111121"

        # 5) CLI subverb `oc.sh archive_cut target "[ap:P]" <Dock>` as role:primary updates target via tmp_path store.
        class _WFContext:
            def __init__(self, inner: FakeWF) -> None:
                self._inner = inner

            async def __aenter__(self) -> FakeWF:
                return self._inner

            async def __aexit__(self, exc_type, exc, tb) -> bool:
                return False

        wf_cli = _make_wf()
        monkeypatch.setattr(C, "_workflowy_client", lambda: _WFContext(wf_cli))
        monkeypatch.setattr(store_mod, "default_path", lambda: tmp_path / "engine.sqlite3")
        for key, val in primary_env.items():
            monkeypatch.setenv(key, val)

        rc = C.main(["target", PROG, "[ap:DCK002]"])
        assert rc == 0
        out = json.loads(capsys.readouterr().out)
        assert out["program"] == PROG
        assert out["dock"] == "[ap:DCK002]"
        assert out["set_by"] == "cc-11111111-1111-1111-1111-111111111123"
        assert room.archive_target(PROG)["data"]["dock"] == "[ap:DCK002]"
    finally:
        store.close()


def test_set_cut_target_with_readonly_room_open_and_store_none_writes_and_attests_same_store(
    tmp_path: Path,
) -> None:
    """Round-2 WO-1 ([ap:2ZT37W]): Room.open(db_path) carries a read-only Store.reader();
    set_cut_target(..., room=ro_room, store=None) must attest against room.store and open a
    dedicated writable Store.open(room.store.path) without WriteRefused or touching default_path."""
    db_path = tmp_path / "engine.sqlite3"
    seed_store = _open_store(tmp_path)
    try:
        _seed_program(seed_store, PROG, title="ReadOnlyRoomProg", lifecycle="open")
        lead_env = _seed_caller(seed_store, "cc-11111111-1111-1111-1111-111111111131", seat=f"program:{PROG}")
    finally:
        seed_store.close()

    nodes = {
        PROG: ("u-prog", "u-root"),
        "[ap:DCK001]": ("u-dock-1", "u-root"),
    }
    chains = {
        PROG: ["u-root", "u-prog"],
        "[ap:DCK001]": ["u-root", "u-dock-1"],
    }
    wf = FakeWF({
        ("system", "cache.refresh"): {"success": True, "deduplicated": False},
        ("node", "scry"): _scry_live(nodes),
        ("node", "ancestors"): _ancestors_from_map(chains),
    })

    ro_room = Room.open(db_path)
    try:
        assert getattr(ro_room.store, "read_only", False) is True
        res = run(C.set_cut_target(wf, PROG, "[ap:DCK001]", room=ro_room, store=None, env=lead_env, now=600.0))
        assert res["program"] == PROG
        assert res["dock"] == "[ap:DCK001]"
        assert res["set_by"] == "cc-11111111-1111-1111-1111-111111111131"
        ans = ro_room.archive_target(PROG)
        assert ans["ok"] is True
        assert ans["data"]["dock"] == "[ap:DCK001]"
        assert ans["data"]["set_by"] == "cc-11111111-1111-1111-1111-111111111131"
    finally:
        ro_room.store.close()


def _live_freeze_status(chains: dict[str, list[str]], frozen: set[str]):
    """node.freeze.status as live NEXUS answers it: enclosing_frozen_roots are the
    frozen roots on the node's ancestry root-to-node INCLUSIVE (freeze_state.frozen_chain),
    so a frozen root lists itself."""
    by_uuid = {chain[-1]: chain for chain in chains.values()}

    def status(params):
        handle = params["handle"]
        chain = by_uuid.get(handle) or chains.get(handle) or [handle]
        return {
            "success": True,
            "register": {"readable": True},
            "enclosing_frozen_roots": [uid for uid in chain if uid in frozen],
            "pins": [],
            "registered_without_mark": [],
            "frozen_roots": [{"root": handle}] if handle in frozen else [],
        }

    return status


def test_cut_accepts_standalone_frozen_roots_that_list_themselves_as_enclosing(tmp_path: Path) -> None:
    store = _open_store(tmp_path)
    try:
        _seed_program(store)
        env = _seed_caller(store, "cc-11111111-1111-1111-1111-111111111141", seat=f"program:{PROG}")
        room = Room.over(store)
        nodes = {
            PROG: ("u-prog", "u-root"),
            "u-parent": ("u-parent", "u-root"),
            "[ap:PAG001]": ("u-p1", "u-prog"),
            "[ap:PAG002]": ("u-p2", "u-prog"),
            "[ap:OLD001]": ("u-old", "u-prog"),
            "[ap:INS001]": ("u-ins", "u-old"),
        }
        chains = {
            PROG: ["u-root", "u-prog"],
            "u-parent": ["u-root", "u-parent"],
            "[ap:PAG001]": ["u-root", "u-prog", "u-p1"],
            "[ap:PAG002]": ["u-root", "u-prog", "u-p2"],
            "[ap:OLD001]": ["u-root", "u-prog", "u-old"],
            "[ap:INS001]": ["u-root", "u-prog", "u-old", "u-ins"],
        }

        def wf_for(frozen: set[str]) -> FakeWF:
            return FakeWF({
                ("system", "cache.refresh"): {"success": True, "deduplicated": False},
                ("node", "scry"): _scry_live(nodes),
                ("node", "ancestors"): _ancestors_from_map(chains),
                ("node", "freeze.status"): _live_freeze_status(chains, frozen),
                ("node", "freeze.verify"): lambda p: {
                    "success": True,
                    "results": [{"root": h, "answer": "equal"} for h in p["handles"]],
                },
                ("anchor", "dock.create"): {"success": True, "detail": {"uuid": "u-created", "ap_id": "[ap:NEW001]"}},
                ("node", "move"): {"success": True},
            })

        # Two standalone frozen roots: each lists only itself, so both are cut.
        res = run(C.apply_cut(
            wf_for({"u-p1", "u-p2"}), PROG, ["[ap:PAG001]", "[ap:PAG002]"],
            create_target=True, parent="u-parent", name="Cut Dock",
            apply=True, room=room, store=store, env=env, ledger=tmp_path / "cuts-a.jsonl",
        ))
        assert res["moved"] == ["u-p1", "u-p2"]

        # A frozen page inside a frozen root that was NOT picked is still refused.
        wf = wf_for({"u-old", "u-ins"})
        with pytest.raises(C.CutRefused) as exc:
            run(C.apply_cut(
                wf, PROG, ["[ap:INS001]"],
                create_target=True, parent="u-parent", name="Cut Dock",
                apply=True, room=room, store=store, env=env, ledger=tmp_path / "cuts-b.jsonl",
            ))
        assert exc.value.code == "enclosed_by_frozen_root"
        assert not any(verb == "move" for _, verb, _ in wf.calls)
    finally:
        store.close()
