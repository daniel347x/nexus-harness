"""Unit 2 checkpoint 2d tests for fork routing, protected X11 across all 3 engines, LOCKED R22 & R9, and X1 OpenRouter.

Honestly pending integration legs (recorded, never faked green):
- Unit 3 `oc_self_fork` OpenCode plugin tool invoking `oc_seat.py` with `ToolContext.{sessionID, messageID}`.
- Unit 3 `U3-P1` live Claude/Neon host X1 admission.
- Unit 6 `U6-P8` live `allocator-providers.json` catalog and F3 `X1` live OpenRouter `/key`+`/credits` balance check.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import sys
import types
from pathlib import Path
from typing import Any

import pytest

import oc_backend
import oc_client
import oc_seat
from engine import identity
from engine.room import Room
from engine.state import StateRefused, programs, schema
from engine.store import Store


_CATALOG = {
    "models": {
        "anthropic/claude-opus-5-5": {"family": "claude"},
        "antigravity/gemini-4-neon": {"family": "gemini"},
        "openai/gpt-6-sol": {"family": "openai"},
        "deepseek/deepseek-4.1": {"family": "deepseek"},
        "openrouter/openai/gpt-6-sol": {"family": "openai"},
    },
    "rules": {
        "no_chinese": ["deepseek", "qwen", "glm"],
    },
}


def _install_test_ownership(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *, mod_name: str, fillers: dict[str, Any]):
    mod = types.ModuleType(mod_name)
    by_piece: dict[str, dict[str, Any]] = {}
    for piece, iface, fn_name in fillers.get("__entries__", ()):
        by_piece.setdefault(piece, {})[iface] = fillers[fn_name]

    blocks = []
    for piece, iface_map in by_piece.items():
        factory_name = f"factory_{piece}"

        def _make_factory(mapping=dict(iface_map)):
            def _factory(_ctx):
                return dict(mapping)

            return _factory

        setattr(mod, factory_name, _make_factory())
        ifaces_toml = ", ".join(f'"{k}"' for k in iface_map)
        blocks.append(
            f'[[extension_fillers]]\npiece = "{piece}"\nfactory = "{mod_name}:{factory_name}"\ninterfaces = [{ifaces_toml}]\n'
        )
    if "F4" not in by_piece:
        blocks.append(
            '[[extension_fillers]]\npiece = "F4"\nfactory = "engine.app.fillers:build_f4_fillers"\ninterfaces = ["X14"]\nstore_modules = []\n'
        )
    monkeypatch.setitem(sys.modules, mod_name, mod)
    toml_path = tmp_path / "ownership.toml"
    toml_path.write_text(
        "message_key_families = []\nnon_session_actors = []\n\n" + "\n".join(blocks),
        encoding="utf-8",
    )
    monkeypatch.setattr(identity, "DEFAULT_OWNERSHIP_CONFIG", toml_path)


def _seed_store():
    store = Store.memory()
    schema.ensure(store)
    from engine.login import schema as login_schema
    from engine.purge import schema as purge_schema
    from engine.refusals import schema as refusals_schema
    from engine.supervision import schema as supervision_schema
    purge_schema.ensure(store)
    supervision_schema.ensure(store)
    login_schema.ensure(store)
    refusals_schema.ensure(store)
    b_hash = hashlib.sha256(b"bind-sec").hexdigest()
    with store.write("state") as tx:
        tx.execute(
            """INSERT INTO sessions (
                id, engine, role, model, generation, boot_id, binding_sha256, run_dir, cwd, effort,
                context_tokens, context_window, context_at,
                program_kind, close_on_done, holds_seat, covered_seq, started_at
            ) VALUES (
                'cc-mgr-1', 'claude', 'manager', 'anthropic/claude-opus-5-5', 1, 'boot-1', ?, '/tmp/r', '/tmp/cwd', 'high',
                50000, 100000, 100.0,
                'freestanding', 0, 0, 0, 100.0
            )""",
            (b_hash,),
        )
        tx.execute(
            """INSERT INTO sessions (
                id, engine, role, requested_model, program_kind, close_on_done, holds_seat, covered_seq, started_at
            ) VALUES (
                'ses_mgr_1', 'opencode', 'manager', 'openai/gpt-6-sol', 'freestanding', 0, 0, 0, 100.0
            )"""
        )
        programs.birth(
            tx,
            id="[ap:PRG401]",
            kind="full",
            title="Unprotected",
            started_by="ses_mgr_1",
            excluded_families=[],
            env={"OPENCODE_SESSION_ID": "ses_mgr_1"},
            now=100.0,
        )
        programs.birth(
            tx,
            id="[ap:PRG402]",
            kind="full",
            title="Protected",
            started_by="ses_mgr_1",
            excluded_families=["rule:no_chinese"],
            env={"OPENCODE_SESSION_ID": "ses_mgr_1"},
            now=100.0,
        )
        # Bases in unprotected & protected programs across all 3 engines
        tx.execute(
            """INSERT INTO sessions (
                id, engine, program, role, model, requested_model, generation, boot_id, binding_sha256, run_dir, cwd, effort,
                program_kind, close_on_done, holds_seat, covered_seq, started_at
            ) VALUES
                ('base_claude_p', 'claude', '[ap:PRG402]', 'base', 'anthropic/claude-opus-5-5', 'anthropic/claude-opus-5-5', 1, 'b', ?, '/tmp/r', '/tmp/cwd', 'high', 'program', 0, 0, 0, 100.0),
                ('base_neon_p', 'antigravity', '[ap:PRG402]', 'base', 'antigravity/gemini-4-neon', 'antigravity/gemini-4-neon', 1, 'b', ?, '/tmp/r', '/tmp/cwd', 'xhigh', 'program', 0, 0, 0, 100.0),
                ('base_claude_null', 'claude', '[ap:PRG401]', 'base', NULL, 'anthropic/claude-opus-5-5', 1, 'b', ?, '/tmp/r', '/tmp/cwd', 'high', 'program', 0, 0, 0, 100.0)
            """,
            (b_hash, b_hash, b_hash),
        )
        tx.execute(
            """INSERT INTO sessions (
                id, engine, program, role, requested_model,
                program_kind, close_on_done, holds_seat, covered_seq, started_at
            ) VALUES
                ('base_oc_unprot', 'opencode', '[ap:PRG401]', 'base', NULL, 'program', 0, 0, 0, 100.0),
                ('base_oc_prot_gpt', 'opencode', '[ap:PRG402]', 'base', 'openai/gpt-6-sol', 'program', 0, 0, 0, 100.0),
                ('base_oc_prot_ds', 'opencode', '[ap:PRG402]', 'base', 'deepseek/deepseek-4.1', 'program', 0, 0, 0, 100.0)
            """
        )
    return store, Room.over(store)


class _FakeHost:
    def __init__(self, store: Store | None = None):
        self.store = store
        self.calls: list[tuple[str, dict]] = []
        self._n = 0

    def call(self, method: str, **params):
        self._n += 1
        self.calls.append((method, params))
        sid = f"fork_out_{self._n}"
        if self.store is not None and (
            method in ("launch", "fork")
            or (method == "antigravity" and params.get("operation") in ("launch", "fork"))
        ):
            eng = "antigravity" if method == "antigravity" else "claude"
            with self.store.write("state") as tx:
                tx.execute(
                    """INSERT INTO sessions (
                        id, engine, program, socket, parent, role, model, requested_model,
                        generation, boot_id, run_dir, cwd, effort, program_kind, close_on_done, holds_seat, covered_seq, started_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, 1, 'boot-1', '/tmp/r', ?, ?, ?, 0, 0, 0, 105.0)""",
                    (
                        sid,
                        eng,
                        params.get("program"),
                        params.get("socket_handle"),
                        params.get("parent"),
                        params.get("role", "worker"),
                        params.get("model"),
                        params.get("model"),
                        params.get("cwd") or "/tmp/cwd",
                        params.get("effort") or "high",
                        "program" if params.get("program") else "freestanding",
                    ),
                )
        return {"session": sid}


def test_fork_takes_the_bases_engine_without_backend_for(monkeypatch):
    store, room = _seed_store()
    try:
        monkeypatch.setattr(
            oc_backend,
            "backend_for",
            lambda *a, **kw: (_ for _ in ()).throw(AssertionError("backend_for must not be called for fork")),
        )
        host = _FakeHost(store)
        rc = oc_seat.cmd_fork(
            argparse.Namespace(
                fork_self=False,
                base="base_neon_p",
                socket="[ap:SCK401]",
                parent_seat=None,
                model=None,
                variant="xhigh",
                title=None,
                target=None,
                row=None,
                no_wait=True,
                no_auto_resume=False,
                queue=False,
                key="fork:neon1",
            ),
            store=store,
            room=room,
            host=host,
            catalog=_CATALOG,
            env={"OPENCODE_SESSION_ID": "ses_mgr_1"},
        )
        assert rc == 0
        assert host.calls[0][0] == "antigravity"
        assert host.calls[0][1]["operation"] == "fork"
        assert host.calls[0][1]["source_execution_id"] == "base_neon_p"
    finally:
        store.close()


def test_fork_model_from_argument_or_base_row():
    store, room = _seed_store()
    try:
        host = _FakeHost(store)
        # Base with null model refuses model_not_known when --model omitted.
        with pytest.raises(oc_backend.SeatError) as exc:
            oc_seat.cmd_fork(
                argparse.Namespace(
                    fork_self=False,
                    base="base_claude_null",
                    socket="[ap:SCK402]",
                    parent_seat=None,
                    model=None,
                    variant="high",
                    title=None,
                    target=None,
                    row=None,
                    no_wait=True,
                    no_auto_resume=False,
                    queue=False,
                    key="fork:null_m",
                ),
                store=store,
                room=room,
                host=host,
                catalog=_CATALOG,
                env={"OPENCODE_SESSION_ID": "ses_mgr_1"},
            )
        assert exc.value.code == "model_not_known"

        # Passing explicit --model succeeds and forwards it.
        rc = oc_seat.cmd_fork(
            argparse.Namespace(
                fork_self=False,
                base="base_claude_null",
                socket="[ap:SCK402]",
                parent_seat=None,
                model="anthropic/claude-opus-5-5",
                variant="high",
                title=None,
                target=None,
                row=None,
                no_wait=True,
                no_auto_resume=False,
                queue=False,
                key="fork:arg_m",
            ),
            store=store,
            room=room,
            host=host,
            catalog=_CATALOG,
            env={"OPENCODE_SESSION_ID": "ses_mgr_1"},
        )
        assert rc == 0
        assert host.calls[-1][1]["model"] == "anthropic/claude-opus-5-5"
    finally:
        store.close()


def test_opencode_fork_model_argument_refused():
    store, room = _seed_store()
    try:
        with pytest.raises(oc_backend.SeatError) as exc:
            oc_seat.cmd_fork(
                argparse.Namespace(
                    fork_self=False,
                    base="base_oc_unprot",
                    socket="[ap:SCK403]",
                    parent_seat=None,
                    model="openai/gpt-6-sol",
                    variant=None,
                    title=None,
                    target=None,
                    row=None,
                    no_wait=True,
                    no_auto_resume=False,
                    queue=False,
                    key="fork:oc_m",
                ),
                store=store,
                room=room,
                catalog=_CATALOG,
                env={"OPENCODE_SESSION_ID": "ses_mgr_1"},
            )
        assert exc.value.code == "model_not_applicable"
    finally:
        store.close()


def test_unprotected_opencode_fork_admitted_with_null_model(monkeypatch):
    store, room = _seed_store()
    try:
        monkeypatch.setattr(oc_client, "oc_fork", lambda base, before=None: {"id": "ses_oc_forked_1"})
        rc = oc_seat.cmd_fork(
            argparse.Namespace(
                fork_self=False,
                base="base_oc_unprot",
                socket="[ap:SCK404]",
                parent_seat=None,
                model=None,
                variant=None,
                title=None,
                target=None,
                row=None,
                no_wait=True,
                no_auto_resume=False,
                queue=False,
                key="fork:oc_unprot",
            ),
            store=store,
            room=room,
            catalog=_CATALOG,
            env={"OPENCODE_SESSION_ID": "ses_mgr_1"},
        )
        assert rc == 0
        row = room.session("ses_oc_forked_1", live=False)["data"]
        assert row["model"] is None
        assert row["requested_model"] is None
        assert row["engine"] == "opencode"
    finally:
        store.close()


def test_protected_fork_x11_all_three_engines(monkeypatch):
    store, room = _seed_store()
    try:
        host = _FakeHost(store)
        monkeypatch.setattr(oc_client, "oc_fork", lambda base, before=None: {"id": "ses_oc_prot_ok"})
        oc_switches: list[tuple[str, dict]] = []
        monkeypatch.setattr(
            oc_client,
            "oc_switch_model",
            lambda sid, model: (oc_switches.append((sid, dict(model))), (204, None))[1],
        )
        env = {"OPENCODE_SESSION_ID": "ses_mgr_1"}

        # All 3 engines (claude, antigravity, opencode) admitted on protected program via Core X11.
        for base_id, key in (
            ("base_claude_p", "k:c"),
            ("base_neon_p", "k:n"),
            ("base_oc_prot_gpt", "k:o"),
        ):
            assert oc_seat.cmd_fork(
                argparse.Namespace(
                    fork_self=False,
                    base=base_id,
                    socket=f"[ap:SCK{key[-1].upper()}11]",
                    parent_seat=None,
                    model=None,
                    variant="high",
                    title=None,
                    target=None,
                    row=None,
                    no_wait=True,
                    no_auto_resume=False,
                    queue=False,
                    key=key,
                ),
                store=store,
                room=room,
                host=host,
                catalog=_CATALOG,
                env=env,
            ) == 0

        assert oc_switches == [("ses_oc_prot_ok", {"providerID": "openai", "id": "gpt-6-sol", "variant": "high"})]

        # Excluded family on OpenCode protected base refuses excluded_family (never blanket engine refusal).
        with pytest.raises(oc_backend.SeatError) as exc:
            oc_seat.cmd_fork(
                argparse.Namespace(
                    fork_self=False,
                    base="base_oc_prot_ds",
                    socket="[ap:SCK409]",
                    parent_seat=None,
                    model=None,
                    variant=None,
                    title=None,
                    target=None,
                    row=None,
                    no_wait=True,
                    no_auto_resume=False,
                    queue=False,
                    key="k:o_ds",
                ),
                store=store,
                room=room,
                host=host,
                catalog=_CATALOG,
                env=env,
            )
        assert exc.value.code == "not_proved"
        assert "deepseek" in str(exc.value)
    finally:
        store.close()


def test_opencode_self_fork_requires_before_on_bare_shell(tmp_path, monkeypatch):
    store, room = _seed_store()
    try:
        cfg = tmp_path / ".oc_config.json"
        cfg.write_text(json.dumps({"fork_context_limit": 0.65, "max_live_manager_forks": 12}), encoding="utf-8")
        monkeypatch.setattr(
            oc_client,
            "oc_fork",
            lambda *a, **kw: (_ for _ in ()).throw(AssertionError("oc_fork must never be called without --before")),
        )
        with pytest.raises(oc_backend.SeatError) as exc:
            oc_seat.start_manager_fork(
                title="bare shell attempt",
                before=None,
                no_wait=True,
                environ={"OPENCODE_SESSION_ID": "ses_mgr_1"},
                store=store,
                room=room,
                config_path=cfg,
                catalog=_CATALOG,
            )
        assert exc.value.code == "before_message_required"
        assert "oc_self_fork" in str(exc.value)
    finally:
        store.close()


def test_opencode_self_fork_with_before_runs_four_step_contract(tmp_path, monkeypatch):
    store, room = _seed_store()
    try:
        cfg = tmp_path / ".oc_config.json"
        cfg.write_text(json.dumps({"fork_context_limit": 0.65, "max_live_manager_forks": 1}), encoding="utf-8")

        events: list[tuple[str, Any]] = []
        race_close_flag = {"trigger": False}

        def f1_x1(tx, **kw):
            events.append(("X1", kw["mode"], kw["phase"], kw["role"]))
            if kw["mode"] == "start" and kw["phase"] == "gate" and race_close_flag["trigger"]:
                raise StateRefused("fork_limit", "concurrent Manager self-fork hit max_live_manager_forks")

        def f2_x12(tx, **kw):
            events.append(("X12", kw["phase"], kw.get("outcome")))

        # [ap:40QKKD] rev 5 §5.5/§8.1: F2 on_session_close / X6 deleted with the close writer.
        _install_test_ownership(
            tmp_path,
            monkeypatch,
            mod_name="_test_r22_fillers",
            fillers={
                "f1_x1": f1_x1,
                "f2_x12": f2_x12,
                "__entries__": [
                    ("F1", "X1", "f1_x1"),
                    ("F2", "X12", "f2_x12"),
                ],
            },
        )

        # Bounded preflight fill: 20,000 / 100,000 = 0.20 < 0.65
        monkeypatch.setattr(
            oc_client,
            "oc_recent_messages",
            lambda sid, n=20, type=None: [
                {"id": "msg_calling", "time": {}, "tokens": {"input": 99999}},
                {
                    "id": "msg_prev",
                    "time": {"completed": 1000},
                    "model": {"providerID": "openai", "id": "gpt-6-sol"},
                    "tokens": {"input": 15000, "output": 0, "reasoning": 0, "cache": {"read": 5000, "write": 0}},
                },
            ],
        )
        monkeypatch.setattr(
            oc_client,
            "oc_models",
            lambda *, directory: [{"providerID": "openai", "id": "gpt-6-sol", "limit": {"context": 200000, "input": 100000}}],
        )
        monkeypatch.setattr(oc_client, "oc_session", lambda sid: {
            "id": sid, "location": {"directory": "/native/fork-context"},
        })

        fork_calls: list[tuple[str, str | None]] = []
        interrupts: list[str] = []

        def fake_oc_fork(sid, before=None):
            fork_calls.append((sid, before))
            return {"id": f"ses_self_fork_{len(fork_calls)}"}

        monkeypatch.setattr(oc_client, "oc_fork", fake_oc_fork)
        monkeypatch.setattr(oc_client, "oc_interrupt", lambda sid: interrupts.append(sid))

        # 1) Admitted 4-step OpenCode self-fork
        res = oc_seat.start_manager_fork(
            title="self fork 1",
            before="msg_calling",
            no_wait=True,
            environ={"OPENCODE_SESSION_ID": "ses_mgr_1"},
            store=store,
            room=room,
            config_path=cfg,
            catalog=_CATALOG,
        )
        assert res["session"] == "ses_self_fork_1"
        assert fork_calls == [("ses_mgr_1", "msg_calling")]
        assert ("X12", "pre_effect", None) in events
        assert ("X12", "outcome", "created") in events
        row1 = room.session("ses_self_fork_1", live=False)["data"]
        assert row1["role"] == "manager_fork"
        assert row1["parent"] == "ses_mgr_1"
        # [ap:40QKKD] rev 5 §2.1/§2.2: live_state replaces retired close_requested_at in Room.session.
        assert row1["live_state"] == "running"
        assert row1["ended_by_act"] is False
        assert "close_requested_at" not in row1

        # 2) Post-create refusal on race: writes stopped row + X12 outcome + best-effort oc_interrupt!
        cfg.write_text(json.dumps({"fork_context_limit": 0.65, "max_live_manager_forks": 5}), encoding="utf-8")
        events.clear()
        race_close_flag["trigger"] = True
        with pytest.raises(oc_backend.SeatError) as exc_race:
            oc_seat.start_manager_fork(
                title="self fork race",
                before="msg_calling",
                no_wait=True,
                environ={"OPENCODE_SESSION_ID": "ses_mgr_1"},
                store=store,
                room=room,
                config_path=cfg,
                catalog=_CATALOG,
            )
        assert exc_race.value.code == "fork_limit"
        assert interrupts == ["ses_self_fork_2"]
        row2 = room.session("ses_self_fork_2", live=False)["data"]
        # [ap:MTAN2E] rev 2, Tolerated (1): post-create refusal records live_state='stopped'
        # with stop_act_generation=None (ended_by_act=False) — a refused start never ran,
        # so there was no run for us to stop; close_requested_at and X6 are deleted.
        assert row2["live_state"] == "stopped"
        assert (row2["stop_act_generation"], row2["ended_by_act"]) == (None, False)
        assert "close_requested_at" not in row2
        assert ("X12", "outcome", "refused:fork_limit") in events

        # 3) HTTP error during step 3 commits X12 error release with zero sessions row written
        events.clear()
        race_close_flag["trigger"] = False
        monkeypatch.setattr(oc_client, "oc_fork", lambda sid, before=None: (_ for _ in ()).throw(RuntimeError("500")))
        with pytest.raises(oc_backend.SeatError) as exc_http:
            oc_seat.start_manager_fork(
                title="http fail",
                before="msg_calling",
                no_wait=True,
                environ={"OPENCODE_SESSION_ID": "ses_mgr_1"},
                store=store,
                room=room,
                config_path=cfg,
                catalog=_CATALOG,
            )
        assert exc_http.value.code == "opencode_fork_failed"
        assert ("X12", "outcome", "error") in events
    finally:
        store.close()


def test_self_fork_context_limit_refuses_at_or_above_and_not_known_unless_override(tmp_path, monkeypatch):
    store, room = _seed_store()
    try:
        # Missing fork_context_limit refuses self-fork only (zero code default); non-self-fork load_settings unaffected.
        cfg = tmp_path / ".oc_config.json"
        cfg.write_text(json.dumps({}), encoding="utf-8")
        monkeypatch.setattr(oc_backend, "CONFIG_PATH", cfg)
        assert oc_backend.load_settings()["claude_backend"] == "claude"
        with pytest.raises(oc_backend.SeatError) as exc_missing:
            oc_seat.check_fork_room(0.10, config_path=cfg)
        assert exc_missing.value.code == "missing_config_key"
        assert "fork_context_limit" in str(exc_missing.value)

        cfg.write_text(json.dumps({"fork_context_limit": 0.65, "max_live_manager_forks": 12}), encoding="utf-8")

        # Claude/Neon: reads Room.session(parent) context_tokens/context_window (0.50 < 0.65 admitted; >= 0.65 refused).
        host = _FakeHost(store)
        claude_env = {
            "CC_CONTEXT_EXECUTION_ID": "cc-mgr-1",
            "CC_CONTEXT_GENERATION": "1",
            "CC_CONTEXT_BINDING": "bind-sec",
        }
        with store.write("state") as tx:
            tx.execute("UPDATE sessions SET context_tokens = 65000, context_window = 100000 WHERE id = 'cc-mgr-1'")
        with pytest.raises(oc_backend.SeatError) as exc_high:
            oc_seat.start_manager_fork(
                title="too full",
                no_wait=True,
                environ=claude_env,
                store=store,
                room=room,
                host=host,
                config_path=cfg,
                catalog=_CATALOG,
            )
        assert exc_high.value.code == "context_limit_reached"
        assert host.calls == []

        # Null context on Claude parent reads not known and refuses unless --override-context.
        with store.write("state") as tx:
            tx.execute("UPDATE sessions SET context_tokens = NULL WHERE id = 'cc-mgr-1'")
        with pytest.raises(oc_backend.SeatError) as exc_nk:
            oc_seat.start_manager_fork(
                title="unknown fill",
                no_wait=True,
                environ=claude_env,
                store=store,
                room=room,
                host=host,
                config_path=cfg,
                catalog=_CATALOG,
            )
        assert exc_nk.value.code == "context_not_known"
        assert host.calls == []

        # --override-context admits Claude self-fork and forwards override_context=True to host.
        res = oc_seat.start_manager_fork(
            title="override ok",
            override_context=True,
            no_wait=True,
            environ=claude_env,
            store=store,
            room=room,
            host=host,
            config_path=cfg,
            catalog=_CATALOG,
        )
        assert res["session"] == "fork_out_1"
        assert host.calls[0][0] == "fork"
        assert host.calls[0][1]["start_args"]["override_context"] is True

        # OpenCode R9: exact (providerID, id) live oc_models() — unmatched model reads not known, refuses without override!
        monkeypatch.setattr(
            oc_client,
            "oc_recent_messages",
            lambda sid, n=20, type=None: [
                {
                    "id": "msg_prev",
                    "time": {"completed": 1000},
                    "model": {"providerID": "openai", "id": "gpt-6-sol"},
                    "tokens": {"input": 70000, "output": 0, "reasoning": 0, "cache": {"read": 0, "write": 0}},
                }
            ],
        )
        # Missing exact match -> not known -> refuses before oc_fork!
        monkeypatch.setattr(oc_client, "oc_session", lambda sid: {
            "id": sid, "location": {"directory": "/native/fork-context"},
        })
        monkeypatch.setattr(oc_client, "oc_models", lambda *, directory: [{"providerID": "other", "id": "gpt-6-sol", "limit": {"context": 100000}}])
        with pytest.raises(oc_backend.SeatError) as exc_oc_nk:
            oc_seat.start_manager_fork(
                title="oc nk",
                before="msg_now",
                no_wait=True,
                environ={"OPENCODE_SESSION_ID": "ses_mgr_1"},
                store=store,
                room=room,
                config_path=cfg,
                catalog=_CATALOG,
            )
        assert exc_oc_nk.value.code == "context_not_known"

        # Exact match with fill 70000 / 100000 = 0.70 >= 0.65 -> refuses context_limit_reached!
        monkeypatch.setattr(
            oc_client,
            "oc_models",
            lambda *, directory: [{"providerID": "openai", "id": "gpt-6-sol", "limit": {"context": 200000, "input": 100000}}],
        )
        with pytest.raises(oc_backend.SeatError) as exc_oc_hi:
            oc_seat.start_manager_fork(
                title="oc hi",
                before="msg_now",
                no_wait=True,
                environ={"OPENCODE_SESSION_ID": "ses_mgr_1"},
                store=store,
                room=room,
                config_path=cfg,
                catalog=_CATALOG,
            )
        assert exc_oc_hi.value.code == "context_limit_reached"
    finally:
        store.close()


def test_openrouter_start_check_via_x1_refuses_below_floor(tmp_path, monkeypatch):
    """Proves OpenCode OpenRouter start runs K2a pre-create F3 admission against openrouter_min_remaining_usd
    and refuses openrouter_below_minimum before creating any native session."""
    store, room = _seed_store()
    try:
        from engine.alloc.store import Allocator
        from engine.operations import schema as operations_schema

        operations_schema.ensure(store)
        Allocator(store)
        cfg = tmp_path / ".oc_config.json"
        cfg.write_text(json.dumps({"openrouter_min_remaining_usd": 10.0}), encoding="utf-8")

        created: list[dict] = []
        monkeypatch.setattr(
            oc_client,
            "oc_create_session",
            lambda **kw: created.append(kw) or {"id": "ses_or_blocked"},
        )

        with pytest.raises(oc_backend.SeatError) as exc:
            oc_seat.dispatch_two_tx(
                store=store,
                room=room,
                engine="opencode",
                role="worker",
                program="[ap:PRG401]",
                socket="[ap:SCK499]",
                body="work",
                m1_key="k:or_floor",
                requested_model="openrouter/openai/gpt-6-sol",
                no_wait=True,
                env={"OPENCODE_SESSION_ID": "ses_mgr_1"},
                catalog=_CATALOG,
                preflight={"config_path": cfg},
                openrouter_preflight_reader=lambda: {
                    "ok": True,
                    "key": {"data": {"limit": None, "limit_remaining": None}},
                    "credits": {"data": {"total_credits": 20.0, "total_usage": 15.0}},
                },
            )
        assert exc.value.code == "openrouter_below_minimum"
        assert created == [], "K2a pre-create OpenRouter refusal must create zero native OpenCode sessions"
        assert store.read("SELECT id FROM sessions WHERE id = 'ses_or_blocked'") == []
        refusals = store.read("SELECT code FROM refusals_events WHERE act = 'start'")
        assert [r["code"] for r in refusals] == ["openrouter_below_minimum"]
    finally:
        store.close()
