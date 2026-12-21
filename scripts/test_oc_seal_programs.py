"""Unit 5 5b tests for rebuilt scripts/oc_seal.py (U5-P4 + CH-W + CQ-U5-1/3)."""
from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any

import pytest

from engine import identity
from engine.identity import INIT_CGROUP_NS
from engine.mark.store import MarkRow
from engine.room import Room
from engine.state import messages, programs, schema as state_schema
from engine.store import Store
import oc_seal


PROG = "[ap:SEAL01]"
BOARD = "[ap:BRD001]"


def _open_store(tmp_path: Path) -> Store:
    store = Store.open(tmp_path / "engine.sqlite3", create=True)
    state_schema.ensure(store)
    from engine.alloc.store import Allocator
    from engine.dev_roots import schema as dev_roots_schema
    from engine.login import schema as login_schema
    from engine.operations import schema as operations_schema
    from engine.purge import schema as purge_schema
    from engine.supervision import schema as supervision_schema
    purge_schema.ensure(store)
    supervision_schema.ensure(store)
    login_schema.ensure(store)
    operations_schema.ensure(store)
    dev_roots_schema.ensure(store)
    Allocator(store)
    return store


def _seed_program(
    store: Store,
    pid: str = PROG,
    *,
    kind: str = "full",
    lifecycle: str = "open",
    stance: str | None = "done",
) -> None:
    with store.write("state") as tx:
        tx.execute(
            """INSERT INTO programs (
                id, kind, title, started_at, started_by, excluded_families,
                paused_until, stance, stance_note, stance_until, stance_at, stance_by,
                lifecycle, sealed_at, sealed_by, pause_why, pause_ref,
                notes_ap, skyview, brief, project_map
            ) VALUES (
                ?, ?, 'Seal Target', 100.0, 'ses_init', '[]',
                NULL, ?, NULL, NULL, 120.0, 'ses_lead',
                ?, NULL, NULL, NULL, NULL,
                NULL, NULL, NULL, NULL
            )""",
            (pid, kind, stance, lifecycle),
        )


def _seed_session(
    store: Store,
    sid: str,
    *,
    program: str | None = PROG,
    seat: str | None = None,
    holds_seat: int = 0,
    seat_number: int | None = 1,
    engine: str = "opencode",
    close_requested_at: float | None = None,
) -> dict[str, str]:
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
                ?, ?, ?, '[ap:SOCK01]', NULL, 'conductor',
                NULL, NULL, NULL, NULL,
                1, NULL, NULL, NULL, NULL,
                NULL, NULL, ?, ?, ?, NULL,
                0, NULL, NULL,
                NULL, NULL, NULL,
                100.0, NULL, ?, NULL,
                NULL, 'program', NULL, NULL, NULL,
                NULL, 0, NULL, NULL, NULL
            )""",
            (sid, engine, program, seat, seat_number, holds_seat, close_requested_at),
        )
        tx.execute(
            "UPDATE sessions SET live_state=?, last_activity_at=100.0, "
            "close_requested_at=NULL WHERE id=?",
            ("stopped" if close_requested_at is not None else "running", sid),
        )
    return {"OPENCODE_SESSION_ID": sid}


class _FakeWorkflowy:
    def __init__(self, handlers: dict[tuple[str, str], Any] | None = None) -> None:
        self.handlers = dict(handlers or {})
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


class _FinishRoomDouble:
    """Injected Room double implementing locked Room.{program, seat, dev_artifacts} for finish() unit tests."""

    def __init__(
        self,
        *,
        program_row: dict[str, Any],
        seat_number: int = 42,
        dev_roots: list[dict[str, Any]] | None = None,
    ) -> None:
        self._program_row = program_row
        self._seat_number = seat_number
        self._dev_roots = list(dev_roots or [])

    def program(self, handle: str, *, live: bool = False) -> dict[str, Any]:
        return {"ok": True, "data": dict(self._program_row)}

    def seat(self, seat: str) -> dict[str, Any]:
        return {"ok": True, "data": {"seat": seat, "status": "held", "holder": "ses_mgr", "seat_number": self._seat_number}}

    def dev_artifacts(self, *, program: str) -> dict[str, Any]:
        return {"ok": True, "items": list(self._dev_roots)}


def _setup_app_cgroup(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *, include_app: bool) -> None:
    ns_link = tmp_path / "ns_app"
    ns_link.symlink_to(INIT_CGROUP_NS)
    cg = tmp_path / "cg_app"
    cg.write_text("0::/system.slice/oc-manager-app.service\n", encoding="utf-8")
    toml_path = tmp_path / "ownership.toml"
    body = "message_key_families = []\n"
    if include_app:
        body += (
            '\n[[extension_fillers]]\n'
            'piece = "F8"\n'
            'factory = "engine.operations.fillers:build_f8_fillers"\n'
            'interfaces = ["X1", "X5", "X7", "X21"]\n'
            'store_modules = ["operations"]\n'
            '\n[[extension_fillers]]\n'
            'piece = "F3"\n'
            'factory = "engine.alloc.fillers:build_f3_fillers"\n'
            'interfaces = ["X1", "X7"]\n'
            'store_modules = ["alloc"]\n'
            '\n[[non_session_actors]]\n'
            'id = "app:oc-manager-app"\n'
            'kind = "app"\n'
            'unit = "oc-manager-app.service"\n'
            'acts = ["mail_send", "pause", "close", "seal", "reopen"]\n'
        )
    else:
        body = "extension_fillers = []\n" + body
    toml_path.write_text(body, encoding="utf-8")
    monkeypatch.setattr(identity, "DEFAULT_NS_LINK", ns_link)
    monkeypatch.setattr(identity, "DEFAULT_CGROUP_FILE", cg)
    monkeypatch.setattr(identity, "DEFAULT_OWNERSHIP_CONFIG", toml_path)


# ----------------------------------------------------------------------------- executable green tests


def test_opencode_stop_http_error_surfaces_as_seal_warning(monkeypatch: pytest.MonkeyPatch) -> None:
    import oc_client

    body = {"_tag": "Conflict", "message": "stop refused"}
    calls: list[str] = []

    def interrupt(sid: str) -> tuple[int, Any]:
        calls.append(sid)
        return 409, body

    class StopRoom(_FinishRoomDouble):
        def session(self, sid: str, *, live: bool) -> dict[str, Any]:
            assert (sid, live) == ("ses_worker", False)
            return {"ok": True, "data": {"engine": "opencode"}}

    monkeypatch.setattr(oc_client, "oc_interrupt", interrupt)
    room = StopRoom(program_row={"id": PROG, "title": "Seal Target", "stance": "done"})
    pairs = [("ses_worker", 1)]
    message = f"OpenCode engine stop failed for ses_worker (HTTP 409): {body}"

    with pytest.raises(RuntimeError) as cohort_error:
        oc_seal.stop_cohort(None, pairs, caller="ses_caller", room=room)
    assert str(cohort_error.value) == message

    wf = _FakeWorkflowy({
        ("anchor", "point.capture"): {"success": True, "detail": {"ap_id": "[ap:SEAL31]"}},
    })
    warnings = asyncio.run(oc_seal.finish(
        {"closed": pairs, "returned": [], "tenures_ended": []},
        program=PROG, caller="ses_caller", wf=wf, room=room,
    ))
    assert any(message in warning for warning in warnings)
    assert calls == ["ses_worker", "ses_worker"]
    assert any(verb == "point.capture" for _family, verb, _params in wf.calls)


def test_seal_run_records_landed_writes_and_warns_on_finish_stop_errors(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A committed seal and its one-way writes succeed while failed stops remain visible warnings."""
    import argparse
    import io
    import oc_client
    from engine.purge import schema as purge_schema
    from engine.supervision import schema as supervision_schema

    def _seal_ns(**extra: Any) -> argparse.Namespace:
        base = {
            "program": PROG,
            "authority": None,
            "evidence": None,
            "account": None,
            "clear_star": False,
            "board": None,
            "db": None,
            "json": True,
            "dry_run": False,
        }
        base.update(extra)
        return argparse.Namespace(**base)

    class _RunRoom(_FinishRoomDouble):
        def __init__(self, real_store: Store) -> None:
            super().__init__(
                program_row={
                    "id": PROG,
                    "title": "Seal Target",
                    "stance": "done",
                    "sealed_at": 1700000100.0,
                    "sealed_by": "ses_mgr",
                },
            )
            self._real = Room.over(real_store)

        def session(self, sid: str, *, live: bool = False) -> dict[str, Any]:
            return self._real.session(sid, live=live)

    def _open_full_seal_store(subdir: str) -> Store:
        d = tmp_path / subdir
        d.mkdir()
        st = _open_store(d)
        purge_schema.ensure(st)
        supervision_schema.ensure(st)
        return st

    # Case (a): programs.seal commits, then step (1) OpenCode oc_interrupt returns HTTP 409.
    store_a = _open_full_seal_store("case_a")
    try:
        _seed_program(store_a, PROG, lifecycle="open")
        _seed_session(store_a, "ses_worker", program=PROG, engine="opencode")
        env_a = _seed_session(store_a, "ses_mgr", program=None, seat="role:primary", holds_seat=1, engine="opencode")
        monkeypatch.setattr(oc_client, "oc_interrupt", lambda sid: (409, {"_tag": "Conflict", "message": "busy"}))
        buf_a = io.StringIO()
        rc_a = asyncio.run(
            oc_seal.run(
                _seal_ns(),
                store=store_a,
                env=env_a,
                room=_RunRoom(store_a),
                wf=_FakeWorkflowy({
                    ("anchor", "point.capture"): {"success": True, "detail": {"ap_id": "[ap:SEAL32]"}},
                }),
                out=buf_a,
            )
        )
        payload_a = json.loads(buf_a.getvalue())
        assert rc_a == 0
        assert payload_a["ok"] is True
        assert payload_a["refusal"] is None
        assert payload_a["writes"] == ["programs.seal", "capture"]
        assert any("HTTP 409" in warning for warning in payload_a["warnings"])
        assert store_a.read("SELECT lifecycle FROM programs WHERE id = ?", (PROG,))[0]["lifecycle"] == "sealed"
    finally:
        store_a.close()

    # Case (b): an external member's stop fails; capture still lands and self-close never aborts.
    store_b = _open_full_seal_store("case_b")
    try:
        _seed_program(store_b, PROG, lifecycle="open")
        env_b = _seed_session(store_b, "ses_lead", program=PROG, seat=f"program:{PROG}", holds_seat=1, engine="opencode")
        _seed_session(store_b, "ses_worker", program=PROG, engine="opencode")
        wf_b = _FakeWorkflowy({
            ("anchor", "point.capture"): {"success": True, "detail": {"ap_id": "[ap:SEAL33]"}},
        })

        attempted = []

        def failing_member_stop(sid: str, gen: int | None) -> None:
            attempted.append((sid, gen))
            raise RuntimeError(f"member stop failed for {sid}")

        buf_b = io.StringIO()
        rc_b = asyncio.run(
            oc_seal.run(
                _seal_ns(),
                store=store_b,
                env=env_b,
                room=_RunRoom(store_b),
                wf=wf_b,
                engine_stop=failing_member_stop,
                out=buf_b,
            )
        )
        payload_b = json.loads(buf_b.getvalue())
        assert rc_b == 0
        assert payload_b["ok"] is True
        assert payload_b["refusal"] is None
        assert payload_b["writes"] == ["programs.seal", "capture"]
        assert any("member stop failed for ses_worker" in warning for warning in payload_b["warnings"])
        assert attempted == [("ses_worker", 1)]
        receipt = Room.over(store_b).stop_receipts("ses_lead")["items"][0]
        assert (receipt["finish_mode"], receipt["result"]) == (
            "after_turn", {"status": "no_abort", "engine": "opencode"},
        )
    finally:
        store_b.close()

    # Case (c): normal success path has no duplicate entries in reply.data["writes"].
    store_c = _open_full_seal_store("case_c")
    try:
        _seed_program(store_c, PROG, lifecycle="open")
        env_c = _seed_session(store_c, "ses_mgr_ok", program=None, seat="role:primary", holds_seat=1, engine="opencode")
        wf_c = _FakeWorkflowy({
            ("anchor", "point.capture"): {"success": True, "detail": {"ap_id": "[ap:SEAL34]"}},
        })
        buf_c = io.StringIO()
        rc_c = asyncio.run(
            oc_seal.run(
                _seal_ns(),
                store=store_c,
                env=env_c,
                room=_RunRoom(store_c),
                wf=wf_c,
                engine_stop=lambda sid, gen: None,
                out=buf_c,
            )
        )
        payload_c = json.loads(buf_c.getvalue())
        assert rc_c == 0
        assert payload_c["ok"] is True
        assert payload_c["writes"] == ["programs.seal", "capture"]
    finally:
        store_c.close()


def test_finish_stops_only_the_cohort_own_last(tmp_path: Path) -> None:
    store = _open_store(tmp_path)
    try:
        _seed_program(store, PROG)
        events: list[str] = []

        def stop_cb(sid: str, gen: int | None) -> None:
            events.append(f"stop:{sid}:{gen}")

        def on_capture(params: dict[str, Any]) -> dict[str, Any]:
            assert "record_kind" not in params
            events.append("capture")
            return {"success": True, "detail": {"ap_id": "[ap:SEAL99]"}}

        wf = _FakeWorkflowy({("anchor", "point.capture"): on_capture})
        room = _FinishRoomDouble(
            program_row={
                "id": PROG,
                "title": "Cohort Program",
                "stance": "done",
                "sealed_at": 1700000100.0,
                "sealed_by": "cc-lead",
            },
            dev_roots=[{"path": "/tmp/wt-demo", "need": "integration"}],
        )
        answer = {
            "sealed": True,
            "already_sealed": False,
            "returned": ["M-10"],
            "closed": [("cc-lead", 2), ("ses_worker", 1)],
            "tenures_ended": [f"program:{PROG}"],
        }
        meta: dict[str, Any] = {}
        warnings = asyncio.run(
            oc_seal.finish(
                answer,
                program=PROG,
                caller="cc-lead",
                wf=wf,
                store=store,
                room=room,
                authority="Dan approved",
                engine_stop=stop_cb,
                out_meta=meta,
            )
        )
        assert warnings == []
        assert meta["seal_ap"] == "[ap:SEAL99]"
        # Non-caller stops FIRST, then capture, then caller's own stop strictly LAST.
        assert events == ["stop:ses_worker:1", "capture", "stop:cc-lead:2"]
    finally:
        store.close()


@pytest.mark.parametrize("failure", ["native", "transport", "row", "state"])
def test_finish_not_known_still_writes(monkeypatch: pytest.MonkeyPatch, failure: str) -> None:
    """Failed receipts do not skip later cohort stops, account, Board, star, or caller stop."""
    import oc_backend
    from engine.state import StateRefused

    events: list[str] = []
    board_note = f"## Board\n- {PROG} Seal Target\n- [ap:OTH002] Other"

    class StopRoom(_FinishRoomDouble):
        def session(self, sid: str, *, live: bool) -> dict[str, Any]:
            events.append(f"read:{sid}")
            if failure == "row" and sid == "cc-worker":
                return {"ok": False, "code": "store_read_error", "message": "fixture row is unreadable"}
            return {"ok": True, "data": {"engine": "claude"}}

    class Host:
        def call(self, method: str, *, session_id: str, generation: int | None) -> dict[str, Any]:
            assert method == "close_session"
            assert generation == (2 if session_id == "cc-caller" else 1)
            events.append(f"stop:{session_id}")
            if session_id in ("cc-worker", "cc-caller"):
                if failure == "transport":
                    raise oc_backend.SeatError("fixture host transport failed", lost=True)
                return {
                    "status": "not_known", "code": "proc_entries_unreadable",
                    "pids": [], "detail": "unreadable candidate remains",
                }
            return {"status": "already_absent"}

    def connect(*, require_seats: bool, wait: bool) -> Host:
        assert require_seats is False and wait is True
        return Host()

    def wait_for_no_passing(store: Any, *, session: str) -> None:
        events.append(f"wait:{session}")
        if session in ("cc-worker", "cc-caller"):
            raise StateRefused("store_read_error", "fixture stop preflight failed")

    def capture(params: dict[str, Any]) -> dict[str, Any]:
        events.append("capture")
        return {"success": True, "detail": {"ap_id": "[ap:SEAL98]"}}

    def edit(params: dict[str, Any]) -> dict[str, Any]:
        nonlocal board_note
        events.append("board")
        assert params["note_search"] in board_note
        board_note = board_note.replace(params["note_search"], params["note_replace"], 1)
        return {"success": True, "edits_applied": 1, "edit_results": [{"ordinal": 1, "matched": True}]}

    class Marks:
        def clear_mark(self, subject: str, kind: str):
            assert (subject, kind) == (f"program:{PROG}", "star")
            events.append("star")
            return MarkRow(
                id=1, subject=subject, kind=kind, value="", meta={},
                set_at=100.0, cleared_at=200.0, version=2,
            )

    monkeypatch.setattr(oc_backend, "connect", connect)
    if failure == "state":
        monkeypatch.setattr(oc_seal.sessions, "wait_for_no_passing", wait_for_no_passing)
    room = StopRoom(program_row={"id": PROG, "title": "Seal Target", "stance": "done"})
    wf = _FakeWorkflowy({
        ("anchor", "point.capture"): capture,
        ("node", "read"): lambda params: f"[name: not editable] Board\n\n{board_note}",
        ("node", "edit"): edit,
    })
    writes: list[str] = []
    warnings = asyncio.run(oc_seal.finish(
        {
            "sealed": True, "already_sealed": False, "returned": [], "tenures_ended": [],
            "closed": [("cc-caller", 2), ("cc-worker", 1), ("cc-next", 1)],
        },
        program=PROG, caller="cc-caller", room=room, wf=wf,
        store=object() if failure == "state" else None,
        board=BOARD, clear_star=True, mark_store=Marks(), landed_writes=writes,
    ))
    if failure == "state":
        assert events == [
            "wait:cc-worker", "wait:cc-next", "read:cc-next", "stop:cc-next",
            "capture", "board", "star", "wait:cc-caller",
        ]
    else:
        assert events == [
            "read:cc-worker", *([] if failure == "row" else ["stop:cc-worker"]),
            "read:cc-next", "stop:cc-next", "capture", "board", "star",
            "read:cc-caller", "stop:cc-caller",
        ]
    assert writes == ["capture", "board", "star"]
    assert board_note == "## Board\n- [ap:OTH002] Other"
    assert len(warnings) == 2
    assert "cc-worker" in warnings[0] and "cc-caller" in warnings[1]
    assert all("status=" in warning and "code=" in warning and "pids=" in warning and "detail=" in warning
               for warning in warnings)
    if failure == "native":
        assert all("not_known" in warning and "proc_entries_unreadable" in warning and "pids=[]" in warning
                   for warning in warnings)
    if failure == "row":
        assert "fixture row is unreadable" in warnings[0]
    if failure == "transport":
        assert all("fixture host transport failed" in warning for warning in warnings)
    if failure == "state":
        assert all("store_read_error" in warning and "fixture stop preflight failed" in warning
                   for warning in warnings)


@pytest.mark.parametrize("error_type", [KeyboardInterrupt, SystemExit])
def test_finish_does_not_swallow_base_exception(error_type: type[BaseException]) -> None:
    """Process-level exits are not failed stop receipts."""
    error = error_type("fixture process exit")

    def stop(sid: str, generation: int | None) -> None:
        raise error

    wf = _FakeWorkflowy()
    with pytest.raises(error_type) as caught:
        asyncio.run(oc_seal.finish(
            {"closed": [("cc-worker", 1)], "returned": [], "tenures_ended": []},
            program=PROG, caller="cc-caller", wf=wf, engine_stop=stop,
        ))
    assert caught.value is error
    assert wf.calls == []


def test_reopen_brings_nothing_back(tmp_path: Path) -> None:
    store = _open_store(tmp_path)
    try:
        _seed_program(store, PROG, lifecycle="open")
        _seed_session(store, "ses_lead", program=PROG, seat=f"program:{PROG}", holds_seat=1)
        env_mgr = _seed_session(store, "ses_mgr", program=None, seat="role:primary", holds_seat=1)

        with store.write("state") as tx:
            msg_row, _ = messages.insert_message(
                tx,
                key="reopen-wait-1",
                to=f"program:{PROG}",
                kind="steer",
                body="waiting before seal",
                sender="ses_mgr",
                delivery="steer",
            )
        msg_id = msg_row["id"]

        from engine.state import reopen_write_modules, seal_write_modules

        with store.write(seal_write_modules()) as tx:
            programs.seal(tx, id=PROG, caller="ses_mgr", env=env_mgr)

        with store.write(reopen_write_modules()) as tx:
            reopened = programs.reopen(tx, id=PROG, caller="ses_mgr", env=env_mgr)
        assert reopened == {"id": PROG, "reopened": True}

        prog_row = store.read("SELECT lifecycle, sealed_at, sealed_by FROM programs WHERE id = ?", (PROG,))[0]
        assert prog_row["lifecycle"] == "open"
        assert prog_row["sealed_at"] is None
        assert prog_row["sealed_by"] is None

        # Returned message stays returned, closed session stays close-requested, ended tenure stays unheld.
        msg_row = store.read("SELECT state, returned_why FROM messages WHERE id = ?", (msg_id,))[0]
        assert (msg_row["state"], msg_row["returned_why"]) == ("returned", "sealed")

        sess_row = store.read("SELECT holds_seat, live_state FROM sessions WHERE id = ?", ("ses_lead",))[0]
        assert sess_row["holds_seat"] == 0
        assert sess_row["live_state"] == "stopped"
    finally:
        store.close()


def test_account_one_way_failure_is_warning(tmp_path: Path) -> None:
    store = _open_store(tmp_path)
    try:
        _seed_program(store, PROG)

        class _RecordingMarkStore:
            def __init__(self) -> None:
                self.cleared: list[tuple[str, str]] = []

            def clear_mark(self, subject: str, kind: str) -> MarkRow:
                self.cleared.append((subject, kind))
                return MarkRow(
                    id=1,
                    subject=subject,
                    kind=kind,
                    value="",
                    meta={"note": "keep eye on"},
                    set_at=100.0,
                    cleared_at=200.0,
                    version=2,
                )

        ms = _RecordingMarkStore()
        wf = _FakeWorkflowy({
            ("anchor", "point.capture"): {
                "success": False,
                "error": {"code": "frozen_target", "message": "root is frozen"},
            },
        })
        room = _FinishRoomDouble(
            program_row={
                "id": PROG,
                "title": "Frozen Root",
                "stance": "done",
                "sealed_at": 1700000100.0,
                "sealed_by": "ses_mgr",
            },
        )
        answer = {
            "sealed": True,
            "already_sealed": False,
            "returned": [],
            "closed": [],
            "tenures_ended": [],
        }
        meta: dict[str, Any] = {}
        warnings = asyncio.run(
            oc_seal.finish(
                answer,
                program=PROG,
                caller="ses_mgr",
                wf=wf,
                store=store,
                room=room,
                clear_star=True,
                mark_store=ms,
                out_meta=meta,
            )
        )
        assert len(warnings) == 1
        assert "frozen_target" in warnings[0]
        # Clear-star still ran against MarkStore and returned Undo payload.
        assert ms.cleared == [(f"program:{PROG}", "star")]
        assert meta["star"]["subject"] == f"program:{PROG}"

        # MarkStore failure becomes a named warning without raising.
        class _FailingMarkStore:
            def clear_mark(self, subject: str, kind: str) -> MarkRow:
                raise RuntimeError("mark store busy")

        warnings2 = asyncio.run(
            oc_seal.finish(
                answer,
                program=PROG,
                caller="ses_mgr",
                wf=_FakeWorkflowy({
                    ("anchor", "point.capture"): {"success": True, "detail": {"ap_id": "[ap:SEAL88]"}},
                }),
                store=store,
                room=room,
                clear_star=True,
                mark_store=_FailingMarkStore(),
            )
        )
        assert len(warnings2) == 1
        assert "mark store busy" in warnings2[0]
    finally:
        store.close()


def test_board_row_removed_by_edit_note_including_last_line() -> None:
    # 1. Middle line removes row + "\n".
    notes = {
        BOARD: f"## Board\n- {PROG} First Program\n- [ap:OTH002] Second Program",
    }

    def handle_read(params: dict[str, Any]) -> str:
        return f"[name: not editable] {BOARD} Board\n\n{notes[params['node_handle']]}"

    def handle_edit(params: dict[str, Any]) -> dict[str, Any]:
        h = params["node_handle"]
        s, r = params["note_search"], params["note_replace"]
        if s not in notes[h]:
            return {"success": True, "no_op": True, "edits_applied": 0, "edit_results": [{"ordinal": 1, "matched": False}]}
        notes[h] = notes[h].replace(s, r, 1)
        return {"success": True, "edits_applied": 1, "edit_results": [{"ordinal": 1, "matched": True, "index": 0}]}

    wf = _FakeWorkflowy({("node", "read"): handle_read, ("node", "edit"): handle_edit})
    msg = asyncio.run(oc_seal.strip_board_row(wf, BOARD, "SEAL01"))
    assert "row removed" in msg
    assert notes[BOARD] == "## Board\n- [ap:OTH002] Second Program"

    # 2. Last line of multi-line note removes "\n" + row.
    notes[BOARD] = f"## Board\n- [ap:OTH002] Other\n- {PROG} Tail Row"
    msg_last = asyncio.run(oc_seal.strip_board_row(wf, BOARD, "SEAL01"))
    assert "row removed" in msg_last
    assert notes[BOARD] == "## Board\n- [ap:OTH002] Other"

    # 3. Sole line removes row verbatim against live "\n\n"-framed node.read (zero search_missed).
    notes[BOARD] = f"- {PROG} Only Program"
    msg_sole = asyncio.run(oc_seal.strip_board_row(wf, BOARD, "SEAL01"))
    assert "row removed" in msg_sole
    assert notes[BOARD] == ""

    # 4. Absent row writes nothing.
    before_calls = len(wf.calls)
    msg_none = asyncio.run(oc_seal.strip_board_row(wf, BOARD, "SEAL01"))
    assert "nothing removed" in msg_none
    assert len(wf.calls) == before_calls + 1  # only node.read, zero node.edit


def test_read_note_unframes_single_presentation_newline() -> None:
    cases = [
        ("[name: not editable] Title\n\nExact body\nLine 2", "Exact body\nLine 2"),
        ("[name: not editable] Title\n\n\nGenuine leading newline", "\nGenuine leading newline"),
        ("⚠️⚠️⚠️ ARCHIVED NODE\n[name: not editable] Title\n\nArchived body", "Archived body"),
        ("[name: not editable] Title", ""),
        ("[name: not editable] Title\n", ""),
        ("[name: not editable] Title\n\n", ""),
    ]
    for raw, expected in cases:
        wf = _FakeWorkflowy({("node", "read"): raw})
        assert asyncio.run(oc_seal.read_note(wf, BOARD)) == expected


def test_board_row_ambiguous_refused_writes_nothing() -> None:
    wf = _FakeWorkflowy({
        ("node", "read"): f"[name: not editable] {BOARD} Board\n\n- {PROG} First copy\n- {PROG} Duplicate copy",
    })
    with pytest.raises(oc_seal.Refusal) as exc:
        asyncio.run(oc_seal.strip_board_row(wf, BOARD, "SEAL01"))
    assert exc.value.cls == "conflict"
    assert all(verb != "edit" for _f, verb, _p in wf.calls)


def test_edit_note_miss_is_named_search_missed_and_writes_nothing() -> None:
    wf = _FakeWorkflowy({
        ("node", "edit"): {
            "success": True,
            "no_op": True,
            "edits_applied": 0,
            "edit_results": [{"ordinal": 1, "matched": False}],
        },
    })
    err = asyncio.run(oc_seal.edit_note(wf, BOARD, "missing line", ""))
    assert err == "search_missed"


def test_edit_note_lost_reply_raises_uncertain() -> None:
    wf_drop = _FakeWorkflowy({("node", "edit"): ConnectionError("socket closed")})
    with pytest.raises(oc_seal.Refusal) as exc:
        asyncio.run(oc_seal.edit_note(wf_drop, BOARD, "old", "new"))
    assert exc.value.cls == "uncertain"
    assert "not known" in exc.value.message
    assert "the next press looks first" not in exc.value.message

    wf_garbage = _FakeWorkflowy({("node", "edit"): "not-json-reply"})
    with pytest.raises(oc_seal.Refusal) as exc2:
        asyncio.run(oc_seal.edit_note(wf_garbage, BOARD, "old", "new"))
    assert exc2.value.cls == "uncertain"
    assert "not known" in exc2.value.message


def test_no_archive_dev_cleanup_or_star_count() -> None:
    for deleted in (
        "quiescence",
        "quiet_verdict",
        "program_lock",
        "Paused",
        "read_node",
        "root_children",
        "dock_children",
        "registry_history",
        "archive_registry",
        "run_reopen",
        "run_unsealed",
        "start_archive_child",
        "after_writes",
        "seal_root_missing",
        "cleanup_program",
        "session_star_counts",
    ):
        assert not hasattr(oc_seal, deleted), f"{deleted} must be deleted from oc_seal"

    note = oc_seal.compose_seal(
        PROG,
        {"sealed": True, "already_sealed": False, "returned": [], "closed": [], "tenures_ended": []},
        program_row={"title": "Demo", "stance": "done", "sealed_at": 1700000100.0, "sealed_by": "ses_mgr"},
        manager_seat_number=99,
        dev_roots=[{"path": "/tmp/demo-wt", "need": "kept for review"}],
    )
    assert "/tmp/demo-wt" in note
    assert "not removed by seal" in note
    assert "`done`" in note


def test_app_seal_fails_closed_without_f4(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _setup_app_cgroup(tmp_path, monkeypatch, include_app=False)
    store = _open_store(tmp_path)
    try:
        _seed_program(store, PROG, lifecycle="open")
        with pytest.raises(oc_seal.Refusal) as exc:
            asyncio.run(
                oc_seal.seal(
                    program=PROG,
                    attested_actor=True,
                    door="loopback",
                    env={},
                    store=store,
                )
            )
        assert exc.value.cls in ("not_attested", "act_not_listed", "no_authority")
        row = store.read("SELECT lifecycle FROM programs WHERE id = ?", (PROG,))[0]
        assert row["lifecycle"] == "open"
    finally:
        store.close()


def test_capture_reads_declared_key_only() -> None:
    # Declared detail.ap_id succeeds and never sends record_kind.
    wf_ok = _FakeWorkflowy({
        ("anchor", "point.capture"): {"success": True, "detail": {"ap_id": "[ap:SEAL77]", "root_node_ids": ["u1"]}},
    })
    handle, err = asyncio.run(oc_seal.capture(wf_ok, PROG, "Program Seal", "body"))
    assert handle == "[ap:SEAL77]"
    assert err == ""
    assert "record_kind" not in wf_ok.calls[0][2]

    # Buried ap_id outside detail.ap_id is refused capture_unacknowledged (no recursive scan).
    wf_buried = _FakeWorkflowy({
        ("anchor", "point.capture"): {"success": True, "nested": {"ap_id": "[ap:FAKE01]"}, "detail": {}},
    })
    with pytest.raises(oc_seal.Refusal) as exc:
        asyncio.run(oc_seal.capture(wf_buried, PROG, "Program Seal", "body"))
    assert exc.value.cls == "capture_unacknowledged"

    # Lost reply raises Refusal('uncertain') stating outcome is not known.
    wf_lost = _FakeWorkflowy({("anchor", "point.capture"): OSError("timeout")})
    with pytest.raises(oc_seal.Refusal) as exc_lost:
        asyncio.run(oc_seal.capture(wf_lost, PROG, "Program Seal", "body"))
    assert exc_lost.value.cls == "uncertain"
    assert "not known" in exc_lost.value.message


def test_dry_run_reads_only_room_and_writes_nothing(tmp_path: Path) -> None:
    store = _open_store(tmp_path)
    try:
        _seed_program(store, PROG, lifecycle="open")
        _seed_session(store, "ses_live1", program=PROG)
        wf = _FakeWorkflowy()
        preview = asyncio.run(oc_seal.seal(program=PROG, dry_run=True, store=store, wf=wf))
        assert preview["dry_run"] is True
        assert preview["program"] == PROG
        assert len(preview["running_sessions"]) == 1
        assert wf.calls == []
        row = store.read("SELECT lifecycle FROM programs WHERE id = ?", (PROG,))[0]
        assert row["lifecycle"] == "open"
    finally:
        store.close()


def test_seal_preview_projects_only_requested_program_stopped_members(tmp_path: Path, monkeypatch) -> None:
    """A01: preserve the pending leg 1 proof with thousands of unrelated stopped members."""
    with _open_store(tmp_path) as store:
        _seed_program(store)
        members = {}
        with store.write("state") as tx:
            for number in range(5000):
                tx.execute(
                    "INSERT INTO sessions(id, engine, role, program_kind, live_state, last_activity_at, "
                    "started_at, holds_seat, covered_seq, close_on_done) "
                    "VALUES (?, 'opencode', 'worker', 'freestanding', 'stopped', ?, 100.0, 0, 0, 0)",
                    (f"unrelated-{number:05}", float(number)),
                )
            for number in range(203):
                sid, stamp = f"member-{number:03}", None if number == 0 else float(number % 7)
                members[sid] = stamp
                tx.execute(
                    "INSERT INTO sessions(id, engine, role, program, program_kind, live_state, last_activity_at, "
                    "started_at, holds_seat, covered_seq, close_on_done) "
                    "VALUES (?, 'opencode', 'worker', ?, 'program', 'stopped', ?, 100.0, 0, 0, 0)",
                    (sid, PROG, stamp),
                )
        room = Room.over(store)
        projected = []
        original = room._project_session_view

        def project(row, **kwargs):
            projected.append(row["id"])
            return original(row, **kwargs)

        monkeypatch.setattr(room, "_project_session_view", project)
        before = store.read("SELECT total_changes()")[0][0]
        preview = asyncio.run(oc_seal.seal(program=PROG, dry_run=True, store=store, room=room))
        assert len(projected) == 203
        assert set(projected) == set(members)
        expected = sorted(members, key=lambda sid: (members[sid] is not None, members[sid] or 0, sid))
        assert [row["id"] for row in preview["stopped_sessions"]] == expected
        assert preview["running_sessions"] == []
        assert store.read("SELECT total_changes()")[0][0] == before


# ----------------------------------------------------------------------------- named expected-reds owned by upstream units


def test_seal_writes_lifecycle_and_caller(tmp_path: Path) -> None:
    """Named expected-red owned by Unit 2 B2 (programs.seal missing locked SealAnswer keys) & B6/F2 (Room.dev_artifacts)."""
    store = _open_store(tmp_path)
    try:
        _seed_program(store, PROG, lifecycle="open")
        env = _seed_session(store, "ses_mgr", program=None, seat="role:primary", holds_seat=1)
        wf = _FakeWorkflowy({
            ("anchor", "point.capture"): {"success": True, "detail": {"ap_id": "[ap:SEAL11]"}},
        })
        res = asyncio.run(oc_seal.seal(program=PROG, env=env, store=store, wf=wf, engine_stop=lambda s, g: None))
        assert res["sealed"] is True
        assert res["already_sealed"] is False
        row = store.read("SELECT lifecycle, sealed_by FROM programs WHERE id = ?", (PROG,))[0]
        assert (row["lifecycle"], row["sealed_by"]) == ("sealed", "ses_mgr")
    finally:
        store.close()


def test_seal_returns_waiting_messages(tmp_path: Path) -> None:
    """Named expected-red owned by Unit 2 B2 (SealAnswer.returned list) & B6/F2 (Room.dev_artifacts)."""
    store = _open_store(tmp_path)
    try:
        _seed_program(store, PROG, lifecycle="open")
        env = _seed_session(store, "ses_mgr", program=None, seat="role:primary", holds_seat=1)
        with store.write("state") as tx:
            msg_row, _ = messages.insert_message(
                tx,
                key="seal-return-1",
                to=f"program:{PROG}",
                kind="steer",
                body="hi",
                sender="ses_mgr",
                delivery="steer",
            )
        mid = msg_row["id"]
        wf = _FakeWorkflowy({
            ("anchor", "point.capture"): {"success": True, "detail": {"ap_id": "[ap:SEAL12]"}},
        })
        res = asyncio.run(oc_seal.seal(program=PROG, env=env, store=store, wf=wf, engine_stop=lambda s, g: None))
        assert mid in res["returned"] or f"M-{mid}" in res["returned"]
    finally:
        store.close()


def test_seal_closes_program_sessions_and_ends_tenures_in_one_transaction(tmp_path: Path) -> None:
    """Named expected-red owned by Unit 2 D1/B2 (SealAnswer.closed pairs + tenures_ended list) & B6/F2."""
    store = _open_store(tmp_path)
    try:
        _seed_program(store, PROG, lifecycle="open")
        _seed_session(store, "ses_lead", program=PROG, seat=f"program:{PROG}", holds_seat=1)
        env = _seed_session(store, "ses_mgr", program=None, seat="role:primary", holds_seat=1)
        wf = _FakeWorkflowy({
            ("anchor", "point.capture"): {"success": True, "detail": {"ap_id": "[ap:SEAL13]"}},
        })
        res = asyncio.run(oc_seal.seal(program=PROG, env=env, store=store, wf=wf, engine_stop=lambda s, g: None))
        assert any(sid == "ses_lead" for sid, _gen in res["closed"])
        assert f"program:{PROG}" in res["tenures_ended"]
    finally:
        store.close()


def test_rerun_refuses_and_lists_closed_sessions_not_gone(tmp_path: Path) -> None:
    """Named expected-red owned by Unit 2 B2 (SealAnswer.already_sealed) & B7 (Room.sessions(close_requested=True))."""
    store = _open_store(tmp_path)
    try:
        _seed_program(store, PROG, lifecycle="sealed")
        _seed_session(store, "ses_stuck", program=PROG, close_requested_at=100.0)
        env = _seed_session(store, "ses_mgr", program=None, seat="role:primary", holds_seat=1)
        with pytest.raises(oc_seal.Refusal) as exc:
            asyncio.run(oc_seal.seal(program=PROG, env=env, store=store))
        assert exc.value.cls == "already_sealed"
        assert any(row["id"] == "ses_stuck" for row in exc.value.details["stopped_sessions_not_gone"])
    finally:
        store.close()


def test_room_seal_calls_oc_seal_seal(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Locked B9: oc_room._seal_program delegates directly to oc_seal.seal (commit + stop_cohort + finish)."""
    import oc_room

    store = _open_store(tmp_path)
    try:
        _seed_program(store, PROG, lifecycle="open")
        _seed_session(store, "ses_lead", program=PROG, seat=f"program:{PROG}", holds_seat=1)
        env = _seed_session(store, "ses_mgr", program=None, seat="role:primary", holds_seat=1)
        room = Room.over(store)

        wf = _FakeWorkflowy({
            ("anchor", "point.capture"): {"success": True, "detail": {"ap_id": "[ap:SEAL99]"}},
        })
        stopped: list[tuple[str, int | None]] = []
        seal_calls: list[str] = []
        real_seal = oc_seal.seal

        async def _spy_seal(*args: Any, **kwargs: Any) -> dict[str, Any]:
            seal_calls.append(str(kwargs.get("program")))
            return await real_seal(*args, **kwargs)

        monkeypatch.setattr(oc_seal, "seal", _spy_seal)
        ans = oc_room._seal_program(
            room,
            {"target": PROG},
            env=env,
            wf=wf,
            engine_stop=lambda sid, gen: stopped.append((sid, gen)),
        )
        assert seal_calls == [PROG]
        assert ans["ok"] is True
        data = ans["data"]
        assert data["program"] == PROG
        assert data["sealed"] is True
        assert data["already_sealed"] is False
        assert data["closed"] == [("ses_lead", 1)]
        assert data["tenures_ended"] == [f"program:{PROG}"]
        assert data["seal_ap"] == "[ap:SEAL99]"
        assert stopped == [("ses_lead", 1)]
        assert any((f, v) == ("anchor", "point.capture") for f, v, _p in wf.calls)
        assert all((f, v) not in {("node", "read"), ("node", "scry"), ("glimpse", "run")} for f, v, _p in wf.calls)
        assert room.program(PROG, live=False)["data"]["lifecycle"] == "sealed"
        assert room.session("ses_lead", live=False)["data"]["live_state"] == "stopped"
    finally:
        store.close()


def test_no_workflowy_read_decides(tmp_path: Path) -> None:
    """Named expected-red owned by Unit 2 B2 & B6/F2: real seal calls zero Workflowy reads."""
    store = _open_store(tmp_path)
    try:
        _seed_program(store, PROG, lifecycle="open")
        env = _seed_session(store, "ses_mgr", program=None, seat="role:primary", holds_seat=1)
        wf = _FakeWorkflowy({
            ("anchor", "point.capture"): {"success": True, "detail": {"ap_id": "[ap:SEAL14]"}},
        })
        asyncio.run(oc_seal.seal(program=PROG, env=env, store=store, wf=wf, engine_stop=lambda s, g: None))
        assert all((f, v) not in {("node", "read"), ("node", "scry"), ("glimpse", "run")} for f, v, _p in wf.calls)
    finally:
        store.close()


def test_app_seal_admitted_by_door_never_by_hold(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Named expected-red owned by Unit 2 B2 & Unit 9 D5/F4 (App seal admission + SealAnswer)."""
    _setup_app_cgroup(tmp_path, monkeypatch, include_app=True)
    store = _open_store(tmp_path)
    try:
        _seed_program(store, PROG, lifecycle="open")
        wf = _FakeWorkflowy({
            ("anchor", "point.capture"): {"success": True, "detail": {"ap_id": "[ap:SEAL15]"}},
        })
        res = asyncio.run(
            oc_seal.seal(
                program=PROG,
                attested_actor=True,
                door="loopback",
                env={},
                store=store,
                wf=wf,
                engine_stop=lambda s, g: None,
            )
        )
        assert res["sealed"] is True
    finally:
        store.close()


def test_reopen_and_unsealed_flags_refused() -> None:
    """Real parser() refuses retired flags — named expected-red owned by Unit 9 (oc_common -> oc_claude_view -> engine.meta)."""
    ap = oc_seal.parser()
    for bad_argv in (
        [PROG, "--reopen"],
        ["--unsealed"],
        [PROG, "--via", "manager"],
        [PROG, "--outcome", "completed"],
        [PROG, "--no-archive"],
    ):
        with pytest.raises(SystemExit) as exc:
            ap.parse_args(bad_argv)
        assert exc.value.code == 2
