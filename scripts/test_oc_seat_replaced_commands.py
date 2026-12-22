"""Unit 2 checkpoint 2d tests for replaced oc_seat commands, exact PKs, seat choice, and core Room readers."""
from __future__ import annotations

import argparse
import hashlib
import inspect
import json
from pathlib import Path

import pytest

import allocator_providers
import oc_backend
import oc_client
import oc_seat
import oc_seat_posture
from engine.alloc.store import Allocator
from engine.purge import schema as purge_schema
from engine.room import Room
from engine.state import programs as state_programs, schema as state_schema
from engine.store import Store
from engine.supervision import schema as supervision_schema


CATALOG = {
    "rules": {"no_chinese": ["deepseek", "qwen", "zai"]},
    "models": {
        "deepseek/deepseek-v4.1": {"family": "deepseek"},
        "zai/glm-5.3": {"family": "zai"},
        "anthropic/claude-haiku-5-5": {"family": "anthropic"},
        "anthropic/claude-opus-5-5": {"family": "anthropic"},
        "openai/gpt-6-luna": {"family": "openai"},
        "antigravity/gemini-4-neon": {"family": "google"},
    },
}


def _make_store_and_room(tmp_path: Path) -> tuple[Store, Room]:
    store = Store.open(tmp_path / "engine.sqlite3", create=True)
    state_schema.ensure(store)
    purge_schema.ensure(store)
    supervision_schema.ensure(store)
    from engine.login import schema as login_schema
    login_schema.ensure(store)
    Allocator(store)
    return store, Room.over(store)


def _seed_program(store: Store, program: str, *, excluded: list[str]) -> None:
    with store.write("state") as tx:
        tx.execute(
            """
            INSERT OR IGNORE INTO sessions (
                id, engine, program, program_kind, role, seat, holds_seat, generation,
                covered_seq, close_on_done, started_at
            ) VALUES ('ses_birth_mgr', 'opencode', NULL, 'freestanding', 'manager', 'role:primary', 1, NULL, 0, 0, 900.0)
            """
        )
        state_programs.birth(
            tx,
            id=program,
            kind="full",
            title="Test program",
            started_by="ses_birth_mgr",
            excluded_families=excluded,
            env={},
        )


_BIND_SHA = hashlib.sha256(b"test-secret").hexdigest()


def _seed_session(
    store: Store,
    *,
    sid: str,
    engine: str,
    role: str,
    program: str | None = None,
    socket: str | None = None,
    parent: str | None = None,
    model: str | None = None,
    requested_model: str | None = None,
    seat: str | None = None,
    holds_seat: int = 0,
    generation: int = 1,
    cwd: str | None = None,
    effort: str | None = None,
    context_tokens: int | None = None,
    context_window: int | None = None,
) -> None:
    is_host = engine in ("claude", "antigravity")
    eff_cwd = cwd if cwd is not None else ("/tmp/cwd" if is_host else None)
    eff_effort = effort if effort is not None else ("high" if is_host else None)
    with store.write("state") as tx:
        # [ap:40QKKD] rev 5 §2.1/§2.2: an unflagged row is live_state='running' (14c.1); the Room reads the oc_seat
        # commands use (Room.running_sessions) select live_state = 'running'.
        tx.execute(
            """
            INSERT INTO sessions (
                id, engine, program, program_kind, socket, parent, role,
                model, requested_model, seat, holds_seat, generation, binding_sha256,
                cwd, effort, context_tokens, context_window, covered_seq, close_on_done, started_at, live_state
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0, 0, 1000.0, 'running')
            """,
            (
                sid,
                engine,
                program,
                "program" if program else "freestanding",
                socket,
                parent,
                role,
                model,
                requested_model or model,
                seat,
                holds_seat,
                generation,
                _BIND_SHA if is_host else None,
                eff_cwd,
                eff_effort,
                context_tokens,
                context_window,
            ),
        )


class _FakeHost:
    def __init__(self, created_id: str = "cc-new-001", *, store: Store | None = None) -> None:
        self.created_id = created_id
        self.store = store
        self.calls: list[tuple[str, dict]] = []

    def call(self, method: str, **params):
        self.calls.append((method, params))
        if method in ("launch", "fork") or (method == "antigravity" and params.get("operation") in ("launch", "fork")):
            eng = "antigravity" if method == "antigravity" else "claude"
            if self.store is not None:
                _seed_session(
                    self.store,
                    sid=self.created_id,
                    engine=eng,
                    role=params.get("role", "worker"),
                    program=params.get("program"),
                    socket=params.get("socket_handle"),
                    parent=params.get("parent"),
                    model=params.get("model"),
                    cwd=params.get("cwd"),
                    effort=params.get("effort"),
                )
            return {"session": self.created_id}
        if method == "close_session" or (method == "antigravity" and params.get("operation") == "close"):
            return {
                "status": "already_absent",
                "code": None,
                "reason": "close",
                "pids": [],
                "scope": "identity_carrying_only",
                "detail": "already_absent (test fixture)",
                "unknown_proc_entries": [],
            }
        return {"ok": True}


def test_fork_fields_one_source_each(tmp_path):
    store, room = _make_store_and_room(tmp_path)
    try:
        _seed_program(store, "[ap:PRG201]", excluded=[])
        _seed_session(
            store,
            sid="cc-cond-201",
            engine="claude",
            role="conductor",
            program="[ap:PRG201]",
            model="anthropic/claude-opus-5-5",
            seat="program:[ap:PRG201]",
            holds_seat=1,
        )
        _seed_session(
            store,
            sid="cc-base-201",
            engine="claude",
            role="base",
            program="[ap:PRG201]",
            socket="[ap:MAN201]",
            model="anthropic/claude-opus-5-5",
        )
        host = _FakeHost("cc-forked-201", store=store)
        args = argparse.Namespace(
            fork_self=False,
            base="cc-base-201",
            socket="[ap:JOB201]",
            parent_seat=None,
            model=None,
            variant="high",
            title="worker fork",
            row="impl",
            target=0.8,
            no_auto_resume=False,
            queue=False,
            no_wait=True,
            key="fork:201",
        )
        rc = oc_seat.cmd_fork(
            args,
            store=store,
            room=room,
            host=host,
            catalog=CATALOG,
            env={"CC_CONTEXT_EXECUTION_ID": "cc-cond-201", "CC_CONTEXT_GENERATION": "1", "CC_CONTEXT_BINDING": "test-secret"},
        )
        assert rc == 0
        assert len(host.calls) == 1
        method, params = host.calls[0]
        assert method == "fork"
        # Engine from base row, program from base row, parent from I-3 caller, model from base row, socket from arg.
        assert params["program"] == "[ap:PRG201]"
        assert params["parent"] == "cc-cond-201"
        assert params["model"] == "anthropic/claude-opus-5-5"
        assert params["effort"] == "high"
        assert params["socket_handle"] == "[ap:JOB201]"
        assert params["source_execution_id"] == "cc-base-201"
        assert params["role"] == "worker"
        assert params["start_args"]["auto_resume_on_mail"] == 1
        assert "requested_model" not in params
    finally:
        store.close()


def test_create_starts_a_base_row(tmp_path, capsys):
    store, room = _make_store_and_room(tmp_path)
    try:
        _seed_program(store, "[ap:PRG202]", excluded=[])
        _seed_session(
            store,
            sid="cc-cond-202",
            engine="claude",
            role="conductor",
            program="[ap:PRG202]",
            model="anthropic/claude-opus-5-5",
        )
        host = _FakeHost("cc-base-new-202", store=store)
        args = argparse.Namespace(
            program="[ap:PRG202]",
            agent="opus55",
            model="anthropic/claude-opus-5-5",
            variant="high",
            role="lead",
            manifest_ap="[ap:MAN202]",
            allow_gpt62=False,
            json=False,
        )
        rc = oc_seat.cmd_create(
            args,
            store=store,
            room=room,
            host=host,
            catalog=CATALOG,
            env={"CC_CONTEXT_EXECUTION_ID": "cc-cond-202", "CC_CONTEXT_GENERATION": "1", "CC_CONTEXT_BINDING": "test-secret"},
            manifest_text="## Manifest\n- read X",
        )
        assert rc == 0
        out = capsys.readouterr().out.strip()
        assert out == "cc-base-new-202"
        assert len(host.calls) == 1
        method, params = host.calls[0]
        assert method == "launch"
        assert params["role"] == "base"
        assert params["program"] == "[ap:PRG202]"
        assert params["socket_handle"] == "[ap:MAN202]"
        assert params["model"] == "anthropic/claude-opus-5-5"
        assert params["effort"] == "high"
        assert params["start_args"]["auto_resume_on_mail"] == 0
        assert "requested_model" not in params
    finally:
        store.close()


def test_ids_exact_no_prefix_resolution(tmp_path):
    store, room = _make_store_and_room(tmp_path)
    try:
        _seed_session(
            store,
            sid="cc-11112222-3333-4444-5555-666677778888",
            engine="claude",
            role="worker",
            model="anthropic/claude-opus-5-5",
        )
        _seed_session(store, sid="cc-caller-exact", engine="claude", role="manager", seat="role:primary", holds_seat=1)
        caller_env = {
            "CC_CONTEXT_EXECUTION_ID": "cc-caller-exact",
            "CC_CONTEXT_GENERATION": "1",
            "CC_CONTEXT_BINDING": "test-secret",
        }
        # state / info / cancel require exact PK — a prefix MUST refuse `no_session_row`.
        for fn, ns in (
            (oc_seat.cmd_state, argparse.Namespace(sid="cc-11112222", json=False)),
            (oc_seat.cmd_info, argparse.Namespace(sid="cc-11112222", tail=0, json=False)),
            (oc_seat.cmd_cancel, argparse.Namespace(sid="cc-11112222", note="stop")),
        ):
            with pytest.raises(oc_backend.SeatError) as exc_info:
                fn(ns, store=store, room=room)
            assert exc_info.value.code == "no_session_row"

        # [ap:40QKKD] rev 5 §4.1 & fix 304541c1f ([ap:QUJ039], veto [ap:PYIXLH]): oc_seat.stop_session reads
        # Room.session(sid, tx=tx, live=False) inside Store.write after mark_stopped's I-3 check_caller, so an
        # unattested cmd_close refuses `no_identity` before target lookup, and an attested caller refuses the
        # prefix with `no_session_row`.
        with pytest.raises(oc_backend.SeatError) as unauth_exc:
            oc_seat.cmd_close(argparse.Namespace(sid="cc-11112222"), store=store, room=room, env={})
        assert unauth_exc.value.code == "no_identity"

        with pytest.raises(oc_backend.SeatError) as auth_exc:
            oc_seat.cmd_close(argparse.Namespace(sid="cc-11112222"), store=store, room=room, env=caller_env)
        assert auth_exc.value.code == "no_session_row"
    finally:
        store.close()


def test_info_shows_declared_fields_only(tmp_path, capsys):
    store, room = _make_store_and_room(tmp_path)
    try:
        _seed_session(
            store,
            sid="cc-info-001",
            engine="claude",
            role="worker",
            program="[ap:PRG203]",
            socket="[ap:SOCK203]",
            model="anthropic/claude-opus-5-5",
            context_tokens=12000,
            context_window=200000,
        )
        rc = oc_seat.cmd_info(
            argparse.Namespace(sid="cc-info-001", tail=0, json=True),
            store=store,
            room=room,
            live=False,
        )
        assert rc == 0
        payload = json.loads(capsys.readouterr().out)
        expected_keys = {
            "id",
            "engine",
            "role",
            "program",
            "socket",
            "parent",
            "model",
            "requested_model",
            "row",
            "generation",
            "process",
            "turn",
            "context_tokens",
            "context_window",
            "context_at",
            "shows",
            "live_state",
            "live_context",
            "last_turn_outcome",
            "stop_kind",
            "stopped_at",
            "stop_note",
            "covered_seq",
            "explicit_closed",
        }
        assert set(payload.keys()) == expected_keys
        assert payload["id"] == "cc-info-001"
        assert payload["engine"] == "claude"
        assert payload["context_tokens"] == 12000
        assert payload["context_window"] == 200000
    finally:
        store.close()


def test_cancel_and_close_from_rows_engine(tmp_path, monkeypatch):
    store, room = _make_store_and_room(tmp_path)
    try:
        # Deliberately mismatch ID syntax vs row engine to prove Row.engine wins (never ID syntax).
        _seed_session(store, sid="cc-actually-opencode", engine="opencode", role="worker")
        _seed_session(store, sid="ses_actually_claude", engine="claude", role="worker", model="anthropic/claude-opus-5-5", generation=3)
        _seed_session(store, sid="cc-actually-neon", engine="antigravity", role="worker", model="antigravity/gemini-4-neon", generation=2)
        _seed_session(store, sid="cc-caller-close", engine="claude", role="manager", seat="role:primary", holds_seat=1)

        interrupted: list[str] = []
        monkeypatch.setattr(oc_client, "oc_interrupt", lambda sid: (interrupted.append(sid), (200, {}))[1])
        host = _FakeHost()

        # Cancel routes strictly by Room.session(S)['engine']
        assert oc_seat.cmd_cancel(
            argparse.Namespace(sid="cc-actually-opencode", note="halt"),
            store=store,
            room=room,
            host=host,
        ) == 0
        assert interrupted == ["cc-actually-opencode"]
        assert host.calls == []

        assert oc_seat.cmd_cancel(
            argparse.Namespace(sid="ses_actually_claude", note="halt"),
            store=store,
            room=room,
            host=host,
        ) == 0
        # The host's interrupt control takes execution_id and the recorded generation (Host.dispatch).
        assert host.calls == [("interrupt", {"execution_id": "ses_actually_claude", "generation": 3})]

        # Close marks live_state='stopped' through the one stop door ([ap:40QKKD] rev 5 §4.1: sessions.mark_stopped(cause='act'),
        # which also sets stop_act_generation = generation on Claude/Neon, projected by Room.session as ended_by_act per §2.2)
        # and stops the engine from Room.session(S)['engine']. The retired parked_reason='everyday' mark is replaced by that pair.
        interrupted.clear()
        host.calls.clear()
        env = {"CC_CONTEXT_EXECUTION_ID": "cc-caller-close", "CC_CONTEXT_GENERATION": "1", "CC_CONTEXT_BINDING": "test-secret"}
        assert oc_seat.cmd_close(
            argparse.Namespace(sid="cc-actually-opencode"),
            store=store,
            room=room,
            host=host,
            env=env,
        ) == 0
        assert interrupted == ["cc-actually-opencode"]
        closed_opencode = room.session("cc-actually-opencode", live=False)["data"]
        assert (closed_opencode["live_state"], closed_opencode["ended_by_act"]) == ("stopped", True)

        assert oc_seat.cmd_close(
            argparse.Namespace(sid="ses_actually_claude"),
            store=store,
            room=room,
            host=host,
            env=env,
        ) == 0
        assert host.calls == [("close_session", {
            "session_id": "ses_actually_claude", "generation": 3,
            "stop_id": room.stop_receipts("ses_actually_claude")["items"][0]["stop_id"],
        })]
        closed_claude = room.session("ses_actually_claude", live=False)["data"]
        assert (closed_claude["live_state"], closed_claude["ended_by_act"]) == ("stopped", True)

        host.calls.clear()
        assert oc_seat.cmd_close(
            argparse.Namespace(sid="cc-actually-neon"),
            store=store,
            room=room,
            host=host,
            env=env,
        ) == 0
        assert host.calls == [("antigravity", {
            "operation": "close", "session_id": "cc-actually-neon", "generation": 2,
            "stop_id": room.stop_receipts("cc-actually-neon")["items"][0]["stop_id"],
        })]
        closed_neon = room.session("cc-actually-neon", live=False)["data"]
        assert (closed_neon["live_state"], closed_neon["ended_by_act"]) == ("stopped", True)
    finally:
        store.close()


def test_self_fork_no_transcript_search(tmp_path):
    store, room = _make_store_and_room(tmp_path)
    try:
        # Verify source of oc_seat has zero transcript-tail search, grace window, fork_call, or marker file.
        src = inspect.getsource(oc_seat)
        for forbidden in (
            "fork_call",
            "fork_receipt",
            "drop_fork_receipt",
            "transcript_path",
            "grace_window",
            "quiet_socket_read",
            "first_input_path",
            "record_first_input",
        ):
            assert forbidden not in src, f"forbidden legacy self-fork symbol {forbidden!r} still in oc_seat.py"

        cfg = tmp_path / ".oc_config.json"
        cfg.write_text(json.dumps({"fork_context_limit": 0.70}), encoding="utf-8")
        _seed_session(
            store,
            sid="cc-mgr-sf",
            engine="claude",
            role="manager",
            model="anthropic/claude-opus-5-5",
            seat="role:primary",
            holds_seat=1,
            context_tokens=50000,
            context_window=200000,
        )
        host = _FakeHost("cc-mgr-fork-1", store=store)
        res = oc_seat.start_manager_fork(
            title="whole conversation fork",
            no_wait=True,
            environ={"CC_CONTEXT_EXECUTION_ID": "cc-mgr-sf", "CC_CONTEXT_GENERATION": "1", "CC_CONTEXT_BINDING": "test-secret"},
            store=store,
            room=room,
            host=host,
            config_path=cfg,
            catalog=CATALOG,
        )
        assert res["session"] == "cc-mgr-fork-1"
        assert len(host.calls) == 1
        assert host.calls[0][0] == "fork"
        assert host.calls[0][1]["source_execution_id"] == "cc-mgr-sf"
        assert host.calls[0][1]["role"] == "manager_fork"
        assert host.calls[0][1]["effort"] == "high"
    finally:
        store.close()


def test_c5_second_chooser_deleted_and_dispatch_pins_ladder_rung(tmp_path, capsys):
    """C5 + D-2: oc_seat deletes its duplicate chooser and cmd_dispatch pins requested_model/ladder/rung from oc_seat_posture.choose_seat."""
    for deleted in ("choose_seat", "_catalog_family", "_closed_families_for_program", "_expand_exclusions"):
        assert not hasattr(oc_seat, deleted), f"deleted symbol {deleted} still on oc_seat"

    store, room = _make_store_and_room(tmp_path)
    try:
        _seed_program(store, "[ap:PRG204]", excluded=["rule:no_chinese"])
        _seed_session(
            store,
            sid="cc-cond-204",
            engine="claude",
            role="conductor",
            program="[ap:PRG204]",
            model="anthropic/claude-opus-5-5",
            seat="program:[ap:PRG204]",
            holds_seat=1,
        )
        alloc = Allocator(store)
        alloc.create_ladder(
            row={
                "ladder_id": "global-workers-c5",
                "scope_kind": "global",
                "scope_key": "*",
                "ladder_name": "workers",
                "roles_json": ["worker"],
                "enabled": 1,
                "pinned": 0,
            },
            rungs=[
                {"tier": "preferred", "ordinal": 0, "agent": "quick-ds41go-flash"},
                {"tier": "acceptable", "ordinal": 0, "agent": "quick-haiku55-high", "effort": "high"},
            ],
            caller="ses_birth_mgr",
            env={},
        )
        host = _FakeHost("cc-disp-204", store=store)
        real_catalog = allocator_providers.load_provider_data()
        args = argparse.Namespace(
            program="[ap:PRG204]",
            socket="[ap:SOCK204]",
            agent=None,
            model=None,
            variant=None,
            ladder="workers",
            lead=False,
            title="dispatch test",
            row="IMPL.primary",
            target=None,
            no_auto_resume=False,
            queue=False,
            no_wait=True,
            key="disp:204",
            allow_gpt62=False,
        )
        rc = oc_seat.cmd_dispatch(
            args,
            store=store,
            room=room,
            host=host,
            catalog=real_catalog,
            env={"CC_CONTEXT_EXECUTION_ID": "cc-cond-204", "CC_CONTEXT_GENERATION": "1", "CC_CONTEXT_BINDING": "test-secret"},
        )
        assert rc == 0
        assert len(host.calls) == 1
        method, params = host.calls[0]
        assert method == "launch"
        assert params["model"] == "anthropic/claude-haiku-5-5"
        assert "requested_model" not in params
        assert params["requested_ladder"] == "global-workers-c5"
        assert params["requested_rung"] == "acceptable:0"
    finally:
        store.close()


def test_c5_quick_inherits_background_parent_blocks_neon_and_honors_freestanding_no_chinese(tmp_path):
    """C5 + R7 + R4: cmd_quick passes one-hop parent seat/row into neon_allowed even with explicit program, and passes freestanding --no-chinese."""
    store, room = _make_store_and_room(tmp_path)
    try:
        _seed_program(store, "[ap:PRG205]", excluded=[])
        _seed_session(
            store,
            sid="cc-bg-parent-205",
            engine="claude",
            role="allocator",
            program=None,
            model="anthropic/claude-opus-5-5",
            seat="role:allocator",
            holds_seat=1,
        )
        real_catalog = allocator_providers.load_provider_data()
        host = _FakeHost("agy-never-205", store=store)

        # Explicit Neon model under a background parent (role:allocator) refuses even when program is explicitly supplied.
        bg_args = argparse.Namespace(
            fork_self=False,
            socket="[ap:SOCK205]",
            program="[ap:PRG205]",
            parent_seat="cc-bg-parent-205",
            helper=True,
            standing_role=None,
            agent="quick-neon-xhigh",
            model="antigravity/gemini-4-neon",
            variant="xhigh",
            ladder=None,
            no_chinese=False,
            fork_from=None,
            before=None,
            map=None,
            no_map=True,
            title="neon child of allocator",
            row="HELPER.quick",
            target=None,
            no_auto_resume=False,
            queue=False,
            no_wait=True,
            key="q:bg:205",
            allow_gpt62=False,
        )
        with pytest.raises(oc_backend.SeatError) as exc_neon:
            oc_seat.cmd_quick(bg_args, store=store, room=room, host=host, catalog=real_catalog)
        assert exc_neon.value.code == "neon_forbidden_for_background"
        assert host.calls == []

        # Freestanding --no-chinese with explicit Chinese model refuses not_proved (never swapped).
        free_args = argparse.Namespace(
            fork_self=False,
            socket="[ap:SOCK205B]",
            program=None,
            parent_seat=None,
            helper=False,
            standing_role=None,
            agent=None,
            model="opencode-go/deepseek-v4.1-flash",
            variant=None,
            ladder=None,
            no_chinese=True,
            fork_from=None,
            before=None,
            map=None,
            no_map=True,
            title="freestanding no-chinese",
            row="IMPL.primary",
            target=None,
            no_auto_resume=False,
            queue=False,
            no_wait=True,
            key="q:free:205",
            allow_gpt62=False,
        )
        with pytest.raises(oc_backend.SeatError) as exc_free:
            oc_seat.cmd_quick(free_args, store=store, room=room, host=host, catalog=real_catalog)
        assert exc_free.value.code == "not_proved"
        assert host.calls == []
    finally:
        store.close()


def test_list_socket_forks_resolve_use_core_room_readers(tmp_path, capsys):
    store, room = _make_store_and_room(tmp_path)
    try:
        _seed_program(store, "[ap:PRG206]", excluded=[])
        _seed_session(
            store,
            sid="cc-aaa11111-0000-0000-0000-000000000001",
            engine="claude",
            role="worker",
            program="[ap:PRG206]",
            socket="[ap:SOCK206]",
            model="anthropic/claude-opus-5-5",
        )
        _seed_session(
            store,
            sid="cc-bbb22222-0000-0000-0000-000000000002",
            engine="claude",
            role="conductor_fork",
            program="[ap:PRG206]",
            parent="cc-cond-206",
            model="anthropic/claude-opus-5-5",
        )

        # list
        assert oc_seat.cmd_list(
            argparse.Namespace(program="[ap:PRG206]", role="worker", json=True),
            store=store,
            room=room,
            live=False,
        ) == 0
        listed = json.loads(capsys.readouterr().out)
        assert [row["id"] for row in listed] == ["cc-aaa11111-0000-0000-0000-000000000001"]

        # socket
        assert oc_seat.cmd_socket(
            argparse.Namespace(socket="[ap:SOCK206]", json=True),
            store=store,
            room=room,
            live=False,
        ) == 0
        on_sock = json.loads(capsys.readouterr().out)
        assert [row["id"] for row in on_sock] == ["cc-aaa11111-0000-0000-0000-000000000001"]

        # forks
        assert oc_seat.cmd_forks(
            argparse.Namespace(root="[ap:PRG206]", json=True),
            store=store,
            room=room,
            live=False,
        ) == 0
        forks_out = json.loads(capsys.readouterr().out)
        assert [row["id"] for row in forks_out] == ["cc-bbb22222-0000-0000-0000-000000000002"]

        # resolve (unique prefix via Room.session_by_prefix)
        assert oc_seat.cmd_resolve(
            argparse.Namespace(prefix="cc-aaa11111", json=True),
            store=store,
            room=room,
        ) == 0
        resolved = json.loads(capsys.readouterr().out)
        assert resolved["id"] == "cc-aaa11111-0000-0000-0000-000000000001"
    finally:
        store.close()


def test_auto_resume_default_excludes_manager_keeps_forks_and_quick_seats():
    for engine in ("claude", "antigravity"):
        assert oc_seat.auto_resume_default("manager", engine=engine) == 0
        for role in ("manager_fork", "worker", "helper", "seat", "conductor", "conductor_fork"):
            assert oc_seat.auto_resume_default(role, engine=engine) == 1
    assert oc_seat.auto_resume_default("manager_fork", engine="opencode") == 0
