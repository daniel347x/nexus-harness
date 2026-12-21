"""Unit 7 checkpoint 7f tests for U7-P11 rebuilt oc_sessions (Room-backed, fail-closed, etch-only)."""
from __future__ import annotations

import argparse
import asyncio
import json
from pathlib import Path
import re
import subprocess
from typing import Any

import pytest

from engine.dev_roots import schema as dev_roots_schema
from engine.prog import reports as reports_schema
from engine.room import Room
from engine.snapshots import schema as snapshots_schema
from engine.state import schema as state_schema
from engine.store import Store
import oc_sessions as S


def run(coro):
    return asyncio.run(coro)


def _open_store(tmp_path: Path) -> Store:
    store = Store.open(tmp_path / "engine.sqlite3", create=True)
    state_schema.ensure(store)
    from engine.purge import ensure as ensure_purge
    ensure_purge(store)
    reports_schema.ensure(store)
    dev_roots_schema.ensure(store)
    snapshots_schema.ensure(store)
    return store


def _seed_program(
    store: Store,
    pid: str,
    *,
    title: str = "Demo Program",
    lifecycle: str = "open",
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


def _seed_session(
    store: Store,
    sid: str,
    *,
    engine: str,
    program: str | None,
    role: str = "worker",
    parent: str | None = None,
    socket: str | None = None,
    seat: str | None = None,
    seat_number: int | None = None,
    holds_seat: int = 0,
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
                ?, ?, ?, ?, ?, ?,
                'm', NULL, NULL, NULL,
                NULL, NULL, NULL, NULL, NULL,
                NULL, NULL, ?, ?, ?, NULL,
                0, NULL, NULL,
                NULL, NULL, NULL,
                100.0, NULL, ?, NULL,
                NULL, ?, NULL, NULL, NULL,
                NULL, 0, NULL, NULL, NULL
            )""",
            (
                sid,
                engine,
                program,
                socket,
                parent,
                role,
                seat,
                seat_number,
                holds_seat,
                close_requested_at,
                "program" if program else None,
            ),
        )
        tx.execute(
            "UPDATE sessions SET live_state=?, last_activity_at=100.0, close_requested_at=NULL WHERE id=?",
            ("stopped" if close_requested_at is not None else "running", sid),
        )


class FakeWF:
    """Minimal recorded Workflowy fake; forbids any `.children` attribute usage."""

    def __init__(self, handler) -> None:
        self.handler = handler
        self.calls: list[tuple[str, str, dict[str, Any]]] = []

    async def call(self, family: str, verb: str, params: dict[str, Any]) -> Any:
        self.calls.append((family, verb, dict(params)))
        return self.handler(family, verb, params)


def test_lay_out_from_room_no_metadata_or_agent() -> None:
    p = S.Program("PROG01")
    members = [
        {
            "id": "ses_cond1",
            "title": "Conductor",
            "time": {"created": 1000, "updated": 2000},
            "cost": 1.25,
            "agent": "not-conductor",
            "metadata": {"kind": "warm", "program": "[ap:WRONG1]", "conductor_n": 99},
        },
        {
            "id": "ses_worker1",
            "title": "Worker 1",
            "time": {"created": 1100, "updated": 2100},
            "cost": 0.50,
            "agent": "conductor",
            "metadata": {"kind": "conductor", "conductor_n": 7, "socket": "[ap:BOGUS1]"},
        },
        {
            "id": "ses_subchild",
            "title": "Unrowed subagent",
            "parentID": "ses_worker1",
            "time": {"created": 1200, "updated": 2200},
            "cost": 0.10,
            "agent": "conductor",
            "metadata": {"kind": "conductor", "conductor_n": 8, "socket": "[ap:BOGUS2]"},
        },
    ]
    room_rows = {
        "ses_cond1": {
            "id": "ses_cond1",
            "program": "[ap:PROG01]",
            "role": "conductor",
            "parent": None,
            "seat": "program:[ap:PROG01]",
            "seat_number": 2,
            "holds_seat": True,
            "shows": "running",
            "socket": "[ap:COND01]",
        },
        "ses_worker1": {
            "id": "ses_worker1",
            "program": "[ap:PROG01]",
            "role": "worker",
            "parent": "ses_cond1",
            "seat": None,
            "seat_number": None,
            "holds_seat": False,
            "shows": "idle",
            "socket": "[ap:WORK01]",
        },
    }

    S.lay_out(p, members, room_rows, {m["id"]: m for m in members})

    assert list(p.conductors.keys()) == [2]
    assert p.conductors[2].sid == "ses_cond1"
    assert p.conductors[2].socket == "[ap:COND01]"
    assert p.orphans == []
    assert [c.sid for c in p.conductors[2].children] == ["ses_worker1"]
    worker_node = p.conductors[2].children[0]
    assert worker_node.kind == "worker"
    assert worker_node.socket == "[ap:WORK01]"
    assert [c.sid for c in worker_node.children] == ["ses_subchild"]
    sub_node = worker_node.children[0]
    assert sub_node.room_row is None
    assert sub_node.socket is None

    source = Path(S.__file__).read_text(encoding="utf-8")
    assert '.get("metadata")' not in source
    assert ".get('metadata')" not in source
    assert '.get("agent")' not in source
    assert ".get('agent')" not in source


def test_shelf_rows_refuses_failed_or_malformed_peek_never_empty_list() -> None:
    bad_replies = [
        "",
        "not json",
        json.dumps(["a", "list"]),
        json.dumps({"success": False, "error": {"code": "boom"}}),
        json.dumps({"success": True, "error": "partial", "rows": []}),
        json.dumps({"rows": []}),
        json.dumps({"success": True, "rows": "not-a-list"}),
        json.dumps({"success": True, "rows": ["not-a-dict"]}),
    ]
    for raw in bad_replies:
        wf = FakeWF(lambda _f, _v, _p, payload=raw: payload)
        with pytest.raises(S.ShelfReadError):
            run(S._shelf_rows(wf, "[ap:SHLF01]"))

    good_wf = FakeWF(
        lambda _f, _v, _p: json.dumps({"success": True, "rows": [{"uuid": "u-1", "name": "Item 1"}]})
    )
    rows = run(S._shelf_rows(good_wf, "[ap:SHLF01]"))
    assert rows == [{"uuid": "u-1", "name": "Item 1"}]


def test_write_snapshot_and_shelves_require_success_true_no_or_empty_coercion(tmp_path: Path) -> None:
    store = _open_store(tmp_path)
    try:
        _seed_session(store, "ses_snap", engine="opencode", program=None)
        env = {"OPENCODE_SESSION_ID": "ses_snap"}

        for bad in (None, "", "bad json", "[]", json.dumps({}), json.dumps({"success": False}), json.dumps({"success": True, "error": "err"})):
            with pytest.raises(S.WorkflowyReplyError):
                S._require_wf_ok(bad, "anchor.point.capture")

        # Unattested caller refused before writing snapshots or calling NEXUS.
        wf_never = FakeWF(lambda *_a: (_ for _ in ()).throw(AssertionError("NEXUS must not be called")))
        with pytest.raises(S.SessionsReadError, match="no_identity"):
            run(S.write_snapshot({"name": "Snap"}, "dock1234", dry_run=False, wf=wf_never, store=store, env={}))

        # write_snapshot refuses empty / non-JSON / missing-success capture replies, leaving Tolerated null root_uuid.
        for idx, bad_cap in enumerate(("", "{}", json.dumps({"success": False, "error": "nope"}), json.dumps({"success": True}))):
            wf = FakeWF(lambda _f, _v, _p, payload=bad_cap: payload)
            h = f"[ap:BAD00{idx}]"
            with pytest.raises(S.WorkflowyReplyError):
                run(S.write_snapshot({"name": "Snap"}, "dock1234", dry_run=False, wf=wf, store=store, env=env, handle_fn=lambda x=h: x))
            recorded = Room.over(store).snapshot(h)
            assert recorded["ok"] is True
            assert recorded["data"]["root_uuid"] is None
            assert recorded["data"]["etched_at"] is None

        def modal_fail(family: str, verb: str, _params: dict[str, Any]) -> str:
            if (family, verb) == ("anchor", "point.capture"):
                return json.dumps({"success": True, "detail": {"uuid": "u-snap-1"}})
            return ""  # malformed glimpse.run reply must fail loudly

        with pytest.raises(S.WorkflowyReplyError):
            run(S.write_snapshot({"name": "Snap"}, "dock1234", dry_run=False, modal_tab="Tab1", wf=FakeWF(modal_fail), store=store, env=env))

        # write_shelves_snapshot refuses empty / malformed capture replies too, keeping Tolerated null root_uuid row.
        shelf_args = argparse.Namespace(shelf=None, recent=0, dock="dock1234", dry_run=False)
        wf_bad_cap = FakeWF(lambda _f, _v, _p: "{}")
        with pytest.raises(S.WorkflowyReplyError):
            run(
                S.write_shelves_snapshot(
                    shelf_args,
                    wf=wf_bad_cap,
                    shelves=[("k", "Shelf", "[ap:SHLF01]")],
                    subshelves={},
                    clean_name_fn=str,
                    store=store,
                    env=env,
                    handle_fn=lambda: "[ap:SHBAD1]",
                )
            )
        sh_row = Room.over(store).snapshot("[ap:SHBAD1]")
        assert sh_row["ok"] is True and sh_row["data"]["root_uuid"] is None

        source = Path(S.__file__).read_text(encoding="utf-8")
        assert re.search(r"note_json\([^)]*\)\s*or\s*\{\}", source) is None
        assert re.search(r"""get\(\s*["']success["']\s*\)\s*is\s*False""", source) is None
    finally:
        store.close()


def test_shelves_promote_refuses_empty_results_and_no_section_id_root_fallback(tmp_path: Path) -> None:
    store = _open_store(tmp_path)
    try:
        _seed_session(store, "ses_shelf", engine="opencode", program=None)
        env = {"OPENCODE_SESSION_ID": "ses_shelf"}
        args = argparse.Namespace(shelf=None, recent=2, dock="dock1234", dry_run=False)

        # Case 1: shelf root promote returns empty results -> must abort subshelves & items (NEVER destination=root_id!).
        def empty_shelf_promote(family: str, verb: str, _params: dict[str, Any]) -> str:
            if (family, verb) == ("anchor", "point.capture"):
                return json.dumps({"success": True, "detail": {"uuid": "u-root-1"}})
            if (family, verb) == ("anchor", "dock.peek"):
                return json.dumps({"success": True, "rows": [{"uuid": "u-item-1", "name": "Item 1"}]})
            if (family, verb) == ("anchor", "point.promote"):
                return json.dumps({"success": True, "detail": {"results": []}})
            raise AssertionError(f"unexpected call {family}.{verb}")

        wf1 = FakeWF(empty_shelf_promote)
        rc1 = run(
            S.write_shelves_snapshot(
                args,
                wf=wf1,
                shelves=[("k", "Shelf", "[ap:SHLF01]")],
                subshelves={"k": [("sk", "Sub", "[ap:SUB001]")]},
                clean_name_fn=str,
                store=store,
                env=env,
                handle_fn=lambda: "[ap:SHFL01]",
            )
        )
        assert rc1 == 1
        promote_calls = [p for f, v, p in wf1.calls if (f, v) == ("anchor", "point.promote")]
        assert len(promote_calls) == 1  # aborted before subshelf and before items!
        row1 = Room.over(store).snapshot("[ap:SHFL01]")["data"]
        assert row1["root_uuid"] == "u-root-1"
        assert row1["etched_at"] is None  # partial failure does not mark etched_at

        # Case 2: shelf root promote succeeds, batch item promote returns empty results -> must return exit 1.
        def short_batch_promote(family: str, verb: str, params: dict[str, Any]) -> str:
            if (family, verb) == ("anchor", "point.capture"):
                return json.dumps({"success": True, "detail": {"uuid": "u-root-2"}})
            if (family, verb) == ("anchor", "dock.peek"):
                return json.dumps(
                    {"success": True, "rows": [{"uuid": "u-item-1", "name": "One"}, {"uuid": "u-item-2", "name": "Two"}]}
                )
            if (family, verb) == ("anchor", "point.promote"):
                items = params["items"]
                if len(items) == 1 and items[0]["handle"] == "[ap:SHLF01]":
                    return json.dumps(
                        {"success": True, "detail": {"results": [{"status": "promoted", "copy": {"uuid": "u-sec-1"}}]}}
                    )
                return json.dumps({"success": True, "detail": {"results": []}})
            raise AssertionError(f"unexpected call {family}.{verb}")

        wf2 = FakeWF(short_batch_promote)
        rc2 = run(
            S.write_shelves_snapshot(
                args,
                wf=wf2,
                shelves=[("k", "Shelf", "[ap:SHLF01]")],
                subshelves={},
                clean_name_fn=str,
                store=store,
                env=env,
                handle_fn=lambda: "[ap:SHFL02]",
            )
        )
        assert rc2 == 1
        batch_call = [p for f, v, p in wf2.calls if (f, v) == ("anchor", "point.promote")][-1]
        assert all(item["destination"] == "u-sec-1" for item in batch_call["items"])
    finally:
        store.close()


def test_no_legacy_attach_reports_prompt_scrape_or_worktree_owner(tmp_path: Path) -> None:
    for removed in (
        "attach_reports",
        "index_human_reports",
        "worktree_owner",
        "helper_result",
        "programs_from_meta",
        "_room_tenures",
        "seal_created_ms",
    ):
        assert not hasattr(S, removed), f"oc_sessions must not keep legacy {removed}"

    source = Path(S.__file__).read_text(encoding="utf-8")
    for forbidden in ("oc_meta", "oc_landing", "oc_seal_ledger", "render_tags", "engine.meta"):
        assert forbidden not in source, f"forbidden token {forbidden!r} found in oc_sessions.py"

    # Unrecorded sealed_at prints 'date not recorded', never '≈ ... (last activity)'.
    p = S.Program("SEAL01")
    p.sealed = True
    p.sealed_at = None
    assert S.seal_date_txt(p) == "date not recorded"

    # Unregistered worktree reports 'not recorded', while recorded dev_roots row shows its owner.
    wt_dir = tmp_path / "wt-1"
    wt_dir.mkdir()
    porcelain = f"worktree {tmp_path}/repo\nHEAD aaaaaaaa\nbranch refs/heads/main\n\nworktree {wt_dir}\nHEAD bbbbbbbb\nbranch refs/heads/feat\n"

    def fake_git_run(cmd: list[str], **_kwargs: Any) -> subprocess.CompletedProcess[str]:
        if "worktree" in cmd:
            return subprocess.CompletedProcess(cmd, 0, stdout=porcelain, stderr="")
        if "merge-base" in cmd:
            return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")
        if "status" in cmd:
            return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")
        raise AssertionError(f"unexpected git cmd: {cmd}")

    rows_unrec = S.worktree_rows(repos=("repo",), root=str(tmp_path), runner=fake_git_run)
    assert len(rows_unrec) == 1
    assert rows_unrec[0]["owner"] == "not recorded"

    rows_rec = S.worktree_rows(
        repos=("repo",),
        root=str(tmp_path),
        dev_roots={str(wt_dir): {"program": "[ap:PROG01]", "created_by": "ses_cond1"}},
        runner=fake_git_run,
    )
    assert rows_rec[0]["owner"] == "[ap:PROG01] · by ses_cond1"


def test_write_snapshot_and_shelves_etch_only_via_snapshots_store(tmp_path: Path) -> None:
    store = _open_store(tmp_path)
    try:
        _seed_session(store, "ses_snap", engine="opencode", program=None)
        env = {"OPENCODE_SESSION_ID": "ses_snap"}
        room = Room.over(store)

        def happy_wf(family: str, verb: str, params: dict[str, Any]) -> str:
            assert verb != "delete", "etch-only snapshot writer must NEVER call node.delete"
            assert verb != "children", "etch-only snapshot writer must NEVER scan children by title prefix"
            assert "record_kind" not in params
            if (family, verb) == ("anchor", "point.capture"):
                # Row MUST already be committed in snapshots with root_uuid=None BEFORE NEXUS capture!
                pre = room.snapshot(params["ap_id"])
                assert pre["ok"] is True
                assert pre["data"]["root_uuid"] is None
                assert pre["data"]["etched_at"] is None
                return json.dumps({"success": True, "detail": {"uuid": f"u-for-{params['ap_id']}", "ap_id": params["ap_id"]}})
            if (family, verb) == ("anchor", "dock.peek"):
                return json.dumps({"success": True, "rows": []})
            if (family, verb) == ("anchor", "point.promote"):
                return json.dumps({"success": True, "detail": {"results": [{"status": "promoted", "copy": {"uuid": "u-sec-1"}}]}})
            raise AssertionError(f"unexpected call {family}.{verb}")

        # 1. Program snapshot + handle collision check (first handle already exists -> retries and picks second).
        candidates = iter(["[ap:SNAP01]", "[ap:SNAP01]", "[ap:SNAP02]"])
        wf_prog = FakeWF(happy_wf)
        assert run(S.write_snapshot({"name": "Snap 1"}, "dock1234", dry_run=False, wf=wf_prog, store=store, env=env, handle_fn=lambda: next(candidates))) == 0
        assert [(f, v) for f, v, _ in wf_prog.calls] == [("anchor", "point.capture")]
        assert wf_prog.calls[0][2]["ap_id"] == "[ap:SNAP01]"
        assert wf_prog.calls[0][2]["nodes"] == [{"name": "Snap 1"}]

        # Second snapshot collides on [ap:SNAP01] and cleanly allocates [ap:SNAP02] without deleting SNAP01!
        wf_prog2 = FakeWF(happy_wf)
        assert run(
            S.write_snapshot(
                {"name": "Scoped Snap"},
                "dock1234",
                dry_run=False,
                mode="scoped",
                programs=["[ap:BBB002]", "[ap:AAA001]"],
                wf=wf_prog2,
                store=store,
                env=env,
                handle_fn=lambda: next(candidates),
            )
        ) == 0
        assert wf_prog2.calls[0][2]["ap_id"] == "[ap:SNAP02]"

        snap1 = room.snapshot("[ap:SNAP01]")["data"]
        assert snap1["mode"] == "program" and snap1["scope_key"] == ""
        assert snap1["root_uuid"] == "u-for-[ap:SNAP01]" and snap1["etched_at"] is not None
        assert snap1["created_by"] == "ses_snap"

        scoped_list = room.snapshots("dock1234", "scoped", "[ap:AAA001],[ap:BBB002]")["items"]
        assert [s["handle"] for s in scoped_list] == ["[ap:SNAP02]"]

        # 2. Shelves snapshot uses content+name+ap_id and records root_uuid + etched_at on clean completion.
        wf_shelves = FakeWF(happy_wf)
        shelf_args = argparse.Namespace(shelf=None, recent=0, dock="dock1234", dry_run=False)
        assert run(
            S.write_shelves_snapshot(
                shelf_args,
                wf=wf_shelves,
                shelves=[("k", "Shelf", "[ap:SHLF01]")],
                subshelves={},
                clean_name_fn=str,
                store=store,
                env=env,
                handle_fn=lambda: "[ap:SHAP01]",
            )
        ) == 0
        assert all(v not in ("delete", "children") for _f, v, _p in wf_shelves.calls)
        cap_call = wf_shelves.calls[0][2]
        assert cap_call["ap_id"] == "[ap:SHAP01]" and "name" in cap_call and "content" in cap_call
        sh_rec = room.snapshot("[ap:SHAP01]")["data"]
        assert sh_rec["mode"] == "shelves" and sh_rec["root_uuid"] == "u-for-[ap:SHAP01]" and sh_rec["etched_at"] is not None

        source = Path(S.__file__).read_text(encoding="utf-8")
        for forbidden in (
            "_is_snapshot_of_mode",
            "SNAPSHOT_PREFIX",
            "SHELF_SNAPSHOT_PREFIX",
            "PROGRAM_SNAPSHOT_PREFIX",
            "wf.children",
            '"delete"',
            "'delete'",
            "trim_pending_design_rev",
            "record_kind",
        ):
            assert forbidden not in source, f"forbidden token {forbidden!r} found in oc_sessions.py"
    finally:
        store.close()


def test_no_delete_door_and_persist_flags_gone() -> None:
    for removed in ("run_delete", "_delete", "delete_plan", "set_persist", "PERSIST_RE", "PERSIST_TAG", "parse_age"):
        assert not hasattr(S, removed), f"oc_sessions must not expose {removed}"

    parser = S.build_parser()
    for removed_argv in (
        ["--delete", "ses_12345678"],
        ["--force"],
        ["--persist", "[ap:PROG01]"],
        ["--unpersist", "[ap:PROG01]"],
        ["--show-persisted"],
        ["--older-than", "7d"],
        ["--keep-unattributed"],
    ):
        with pytest.raises(SystemExit) as err:
            parser.parse_args(removed_argv)
        assert err.value.code == 2


def test_program_listing_groups_by_pk_room_session_and_open_sessions_no_sessions_born_or_room_sessions(
    tmp_path: Path,
) -> None:
    store = _open_store(tmp_path)
    try:
        _seed_program(store, "[ap:OPEN01]", title="Open Demo", lifecycle="open")
        _seed_program(store, "[ap:SEAL01]", title="Sealed Demo", lifecycle="sealed", sealed_at=None)

        # Open conductor on OpenCode, old closed worker on OpenCode, open Claude worker, sealed OpenCode worker.
        _seed_session(
            store,
            "ses_cond_open",
            engine="opencode",
            program="[ap:OPEN01]",
            role="conductor",
            seat="program:[ap:OPEN01]",
            seat_number=1,
            holds_seat=1,
        )
        _seed_session(
            store,
            "ses_closed_old",
            engine="opencode",
            program="[ap:OPEN01]",
            role="worker",
            parent="ses_cond_open",
            socket="[ap:WORK01]",
            close_requested_at=50.0,
        )
        _seed_session(
            store,
            "cc-11111111-2222-3333-4444-555555555555",
            engine="claude",
            program="[ap:OPEN01]",
            role="worker",
            parent="ses_cond_open",
            socket="[ap:CLAU01]",
        )
        _seed_session(
            store,
            "ses_sealed_old",
            engine="opencode",
            program="[ap:SEAL01]",
            role="conductor",
            seat="program:[ap:SEAL01]",
            seat_number=1,
            holds_seat=0,
            close_requested_at=60.0,
        )

        real_room = Room.over(store)

        class _SpyRoom:
            def __init__(self, inner: Room) -> None:
                self._inner = inner
                self.called: list[str] = []

            def sessions(self, *args: Any, **kwargs: Any):
                raise AssertionError("oc_sessions must NEVER call Room.sessions")

            def sessions_born(self, *args: Any, **kwargs: Any):
                raise AssertionError("oc_sessions must NEVER call Room.sessions_born")

            def __getattr__(self, name: str):
                attr = getattr(self._inner, name)
                if not callable(attr):
                    return attr

                def wrapped(*args: Any, **kwargs: Any):
                    self.called.append(name)
                    return attr(*args, **kwargs)

                return wrapped

        spy = _SpyRoom(real_room)
        opencode_list = [
            {"id": "ses_cond_open", "title": "Cond", "time": {"created": 1000, "updated": 3000}, "cost": 1.0},
            {"id": "ses_closed_old", "title": "Old worker", "time": {"created": 1100, "updated": 1500}, "cost": 0.5},
            {"id": "ses_unrowed_kid", "title": "Kid", "parentID": "ses_closed_old", "time": {"created": 1200, "updated": 1600}, "cost": 0.1},
            {"id": "ses_sealed_old", "title": "Sealed cond", "time": {"created": 900, "updated": 950}, "cost": 2.0},
            {"id": "ses_unattrib", "title": "Scratch", "time": {"created": 2000, "updated": 2500}, "cost": 0.2},
        ]

        progs, rest, _states, _rows = S.load_programs_from_room(spy, opencode_list, live=False)
        by_core = {p.core: p for p in progs}
        assert set(by_core.keys()) == {"OPEN01", "SEAL01"}

        open_p = by_core["OPEN01"]
        assert open_p.conductor == {"session": "ses_cond_open", "number": 1}
        open_sids = {n.sid for n in S._all_nodes(open_p)}
        assert open_sids == {
            "ses_cond_open",
            "ses_closed_old",
            "ses_unrowed_kid",
            "cc-11111111-2222-3333-4444-555555555555",
        }

        sealed_p = by_core["SEAL01"]
        assert sealed_p.sealed is True
        assert S.seal_date_txt(sealed_p) == "date not recorded"
        assert {n.sid for n in S._all_nodes(sealed_p)} == {"ses_sealed_old"}

        assert [s["id"] for s in rest] == ["ses_unattrib"]
        assert "session" in spy.called
        assert "session_chain" in spy.called
        assert "running_sessions" in spy.called
        assert "sessions" not in spy.called
        assert "sessions_born" not in spy.called

        source = Path(S.__file__).read_text(encoding="utf-8")
        assert "sessions_born" not in source
        assert "room.sessions(" not in source
    finally:
        store.close()


def test_load_programs_from_room_refuses_reports_unknown_coverage(tmp_path: Path) -> None:
    # Real Room over a store lacking prog.reports tables returns code='unknown_coverage'.
    store = Store.open(tmp_path / "no-reports.sqlite3", create=True)
    try:
        state_schema.ensure(store)
        from engine.purge import ensure as ensure_purge
        ensure_purge(store)
        _seed_program(store, "[ap:OPEN01]", title="Open Demo", lifecycle="open")
        _seed_session(
            store,
            "ses_cond_open",
            engine="opencode",
            program="[ap:OPEN01]",
            role="conductor",
            seat="program:[ap:OPEN01]",
            seat_number=1,
            holds_seat=1,
        )
        room = Room.over(store)
        assert room.reports(home_program="[ap:OPEN01]", include_also=True, limit=100)["code"] == "unknown_coverage"
        with pytest.raises(S.SessionsReadError, match="Room\\.reports\\('\\[ap:OPEN01\\]'\\) failed \\(unknown_coverage\\)"):
            S.load_programs_from_room(room, [], live=False)
    finally:
        store.close()

    source = Path(S.__file__).read_text(encoding="utf-8")
    assert "unknown_coverage" not in source


def test_git_worktree_helper_has_no_timeout_and_never_swallows_errors(tmp_path: Path) -> None:
    source = Path(S.__file__).read_text(encoding="utf-8")
    for forbidden in ("GIT_TIMEOUT_S", "TimeoutExpired", "timeout="):
        assert forbidden not in source, f"forbidden token {forbidden!r} found in oc_sessions.py"

    seen_kwargs: list[dict[str, Any]] = []

    def ok_runner(cmd: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        assert "timeout" not in kwargs
        seen_kwargs.append(dict(kwargs))
        return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

    res = S._git(str(tmp_path), "status", runner=ok_runner)
    assert res.returncode == 0
    assert len(seen_kwargs) == 1

    # OSError raises GitCommandError loudly (never returns None).
    def os_fail(_cmd: list[str], **_kwargs: Any):
        raise OSError("git binary missing")

    with pytest.raises(S.GitCommandError, match="git binary missing"):
        S._git(str(tmp_path), "status", runner=os_fail)

    # Non-zero exit in worktree list, merge-base (rc=2), cherry, and status all raise GitCommandError loudly.
    def fail_rc2(cmd: list[str], **_kwargs: Any) -> subprocess.CompletedProcess[str]:
        return subprocess.CompletedProcess(cmd, 2, stdout="", stderr="fatal: bad object")

    with pytest.raises(S.GitCommandError, match="git worktree list failed"):
        S.worktree_rows(repos=("repo",), root=str(tmp_path), runner=fail_rc2)

    with pytest.raises(S.GitCommandError, match="git merge-base failed"):
        S.landed_state(str(tmp_path), "deadbeef", runner=fail_rc2)

    def merge_not_anc_cherry_fail(cmd: list[str], **_kwargs: Any) -> subprocess.CompletedProcess[str]:
        if "merge-base" in cmd:
            return subprocess.CompletedProcess(cmd, 1, stdout="", stderr="")
        return subprocess.CompletedProcess(cmd, 128, stdout="", stderr="fatal: cherry error")

    with pytest.raises(S.GitCommandError, match="git cherry failed"):
        S.landed_state(str(tmp_path), "deadbeef", runner=merge_not_anc_cherry_fail)

    with pytest.raises(S.GitCommandError, match="git status failed"):
        S.dirty_state(str(tmp_path), runner=fail_rc2)
