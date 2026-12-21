"""Real-boundary Unit 3 H4 proofs covering C1–C4 strictly on tmp_path and Store.memory().

Covers:
- C1: manager-quick end-to-end retirement + seat_prompt.OC_SELF_RESUME deletion + carried
      pre-C7 snapshot byte-identical resume compatibility.
- C2a: honest prompt_source + seat_write_modules() on claude_manager_headless against a live
       union EngineStore; Host.fork / Runtime.fork prompt_source inheritance rules;
       workflowy_endpoint single reader (fail-closed, explicit override, legacy resume migration);
       claude_rig.host_main.isolate onto workflowy_endpoint.DEFAULT_OPENCODE_CONFIG.
- C3: full O0 stop-gated OpenCode restart request client lifecycle (--after-stop --key,
      --cancel-request, --recover-run, --drain-ready with restart I/O strictly outside SQLite tx,
      --request-status via Room, --install-restart-unit on tmp_path, config/field_ownership.toml).
- C4: docs/c7-recovery-doors.md exact stated-loss line, Door 1 CLI parser check via
      claude_manager_headless.build_parser(), and Door 2 flag check via copied c7_rollback.sh --help.
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import os
from pathlib import Path
import re
import shlex
import shutil
import subprocess
import sys
import tomllib
from typing import Any
import uuid

import pytest

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import claude_manager_headless as cmh  # noqa: E402
from claude_headless import (  # noqa: E402
    antigravity,
    channels,
    host as host_mod,
    launch as launch_mod,
    manager as manager_mod,
    seat_prompt,
)
from claude_rig import host_main as rig_host_main  # noqa: E402
from engine import identity  # noqa: E402
from engine.alloc import schema as alloc_schema  # noqa: E402
from engine.app import schema as app_schema  # noqa: E402
from engine.desk import schema as desk_schema  # noqa: E402
from engine.login import fillers as login_fillers, schema as login_schema  # noqa: E402
from engine.mark import schema as mark_schema  # noqa: E402
from engine.neon_gate import schema as neon_gate_schema  # noqa: E402
from engine.operations import ensure as operations_ensure  # noqa: E402
from engine.purge import schema as purge_schema  # noqa: E402
from engine.room import Room  # noqa: E402
from engine.state import (  # noqa: E402
    StateRefused,
    schema as state_schema,
    sessions as state_sessions,
    stop_write_modules,
)
from engine.store import Store as EngineStore  # noqa: E402
from engine.supervision import schema as supervision_schema  # noqa: E402
import model_catalog  # noqa: E402
import opencode_server  # noqa: E402
import prompt_composer  # noqa: E402
import published_source  # noqa: E402
import workflowy_endpoint  # noqa: E402


# ------------------------------------------------------------------ Shared real-store helpers


def _make_union_store(path: Path | None = None) -> EngineStore:
    store = EngineStore.memory() if path is None else EngineStore.open(path, create=True)
    state_schema.ensure(store)
    alloc_schema.ensure(store)
    supervision_schema.ensure(store)
    purge_schema.ensure(store)
    mark_schema.ensure(store)
    desk_schema.ensure(store)
    login_schema.ensure(store)
    app_schema.ensure(store)
    operations_ensure(store)
    neon_gate_schema.ensure(store)
    with store.write("neon_gate") as tx:
        tx.execute(
            "INSERT INTO neon_gate (id, state, set_at, set_by, version) "
            "VALUES (1, 'open', '2026-12-15T00:00:00Z', 'cc-test-seed', 1)"
        )
    return store


def _stage_workflowy_config(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    tok_file = tmp_path / "wf-token.txt"
    tok_file.write_text("test-stage-token\n", encoding="utf-8")
    cfg = tmp_path / "opencode-wf.json"
    cfg.write_text(
        json.dumps(
            {
                "mcp": {
                    "servers": {
                        "workflowy": {
                            "type": "remote",
                            "url": "http://127.0.0.1:8766/mcp",
                            "headers": {"Authorization": f"Bearer {{file:{tok_file}}}"},
                        }
                    }
                }
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setattr(workflowy_endpoint, "DEFAULT_OPENCODE_CONFIG", cfg)
    return cfg


def _claude_caller_env(sid: str, generation: int = 1) -> dict[str, str]:
    return {
        "CC_CONTEXT_EXECUTION_ID": sid,
        "CC_CONTEXT_GENERATION": str(generation),
        "CC_CONTEXT_BINDING": f"bind-{sid}",
    }


def _seed_session(
    tx: Any,
    sid: str,
    *,
    engine: str = "claude",
    role: str = "manager",
    seat: str | None = None,
    seat_number: int | None = None,
    holds_seat: int = 0,
    generation: int | None = 1,
    pid: int | None = 4242,
    pid_start: int | None = 9001,
    boot_id: str | None = "boot-h4-test",
    # [ap:40QKKD] rev 5 §2.1: live_state and stop_act_generation replace retired close_requested_at.
    live_state: str = "running",
    stop_act_generation: int | None = None,
    model: str | None = "anthropic/claude-opus-5-5",
    requested_model: str | None = "anthropic/claude-opus-5-5",
    effort: str | None = "high",
    cwd: str | None = None,
    run_dir: str | None = None,
    engine_session_id: str | None = None,
    prompt_source: str | None = None,
) -> None:
    binding_sha = hashlib.sha256(f"bind-{sid}".encode("utf-8")).hexdigest()
    tx.execute(
        """INSERT INTO sessions (
            id, engine, program, socket, parent, role,
            model, requested_model, requested_ladder, requested_rung,
            generation, pid, pid_start, boot_id, binding_sha256,
            spool, read_offset, seat, seat_number, holds_seat, seat_input,
            covered_seq, stop_kind, stopped_at,
            context_tokens, context_window, context_at,
            started_at, started_by_job, live_state, stop_act_generation,
            engine_session_id, program_kind, transcript_path, run_dir, cwd, effort, run_scope,
            drained_generation, close_on_done, label, excluded_families, prompt_source
        ) VALUES (
            ?, ?, NULL, NULL, NULL, ?,
            ?, ?, NULL, NULL,
            ?, ?, ?, ?, ?,
            NULL, NULL, ?, ?, ?, NULL,
            0, NULL, NULL,
            1000, 200000, 100.0,
            100.0, NULL, ?, ?,
            ?, 'freestanding', NULL, ?, ?, ?, NULL,
            NULL, 0, NULL, '[]', ?
        )""",
        (
            sid,
            engine,
            role,
            model,
            requested_model,
            generation,
            pid,
            pid_start,
            boot_id,
            binding_sha,
            seat,
            seat_number,
            holds_seat,
            live_state,
            stop_act_generation,
            engine_session_id,
            run_dir,
            cwd,
            effort,
            prompt_source,
        ),
    )


def _stage_f1_login_and_config(
    store: EngineStore,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> tuple[Path, Any, Any]:
    cfg_path = tmp_path / ".oc_config.json"
    cfg_path.write_text(
        json.dumps(
            {
                "claude_max_seats": 12,
                "max_live_manager_forks": 4,
                "fork_context_limit": 0.9,
                "claude_quota_seven_day": 0.95,
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setattr(login_fillers, "DEFAULT_OC_CONFIG_PATH", cfg_path)
    primary_email = "primary@example.invalid"
    primary_id = login_fillers.email_identity(primary_email)
    primary_scope = "acct-uuid-1/org-uuid-1"
    with store.write("login") as tx:
        tx.execute(
            "INSERT INTO login_selection (engine, label, config_dir, identity, scope, version, selected_at) "
            "VALUES ('claude', 'primary-login', 'default', ?, ?, 1, '2026-12-15T00:00:00Z')",
            (primary_id, primary_scope),
        )
        tx.execute(
            "INSERT INTO login_watch_health (label, status, checked_at, login_expires_at, detail) "
            "VALUES ('primary-login', 'ready', '2026-12-15T00:00:00Z', NULL, NULL)"
        )

    def _auth_reader(_config_dir: str | None) -> dict[str, Any]:
        return {
            "loggedIn": True,
            "authMethod": "claude.ai",
            "apiProvider": "firstParty",
            "email": primary_email,
            "accountId": "acct-uuid-1",
            "subscriptionType": "max",
            "loginExpiresAt": None,
        }

    def _bound_usage_reader(_config_dir: str | None, *, login_expires_at) -> dict[str, Any]:
        return {
            "ok": True,
            "auth_refused": False,
            "profile_ok": True,
            "usage_ok": True,
            "scope": primary_scope,
            "profile_email": primary_email,
            "profile_identity": primary_id,
            "usage": {"seven_day": {"utilization": 10.0}, "five_hour": {"utilization": 5.0}},
            "profile_error": None,
            "usage_error": None,
        }

    return cfg_path, _auth_reader, _bound_usage_reader


def _fake_claude_script(tmp_path: Path, *, applied_model: str = "claude-opus-5-5", effort: str = "high") -> Path:
    script = tmp_path / "fake_claude_h4.py"
    script.write_text(
        "import json, sys\n"
        f"MODEL = {applied_model!r}\n"
        f"EFFORT = {effort!r}\n"
        "for line in sys.stdin:\n"
        "    line = line.strip()\n"
        "    if not line:\n"
        "        continue\n"
        "    msg = json.loads(line)\n"
        "    if msg.get('type') == 'control_request':\n"
        "        rid = msg['request_id']\n"
        "        sub = msg['request']['subtype']\n"
        "        if sub == 'initialize':\n"
        "            print(json.dumps({'type':'control_response','response':{'subtype':'success','request_id':rid,'response':{'hooks_ok':True}}}), flush=True)\n"
        "        elif sub == 'get_settings':\n"
        "            body = {'applied':{'model':MODEL,'effort':EFFORT},'errors':[],'withheld':False,'apiProvider':'firstParty'}\n"
        "            print(json.dumps({'type':'control_response','response':{'subtype':'success','request_id':rid,'response':body}}), flush=True)\n",
        encoding="utf-8",
    )
    return script


def _fake_neon_script(
    tmp_path: Path,
    *,
    model: str = "gemini-4-neon",
    effort: str = "xhigh",
    fork_session_id: str = "conv-h4-fork",
) -> Path:
    script = tmp_path / "fake_neon_h4.py"
    script.write_text(
        "import json, sys\n"
        f"MODEL = {model!r}\n"
        f"EFFORT = {effort!r}\n"
        f"FORK_SID = {fork_session_id!r}\n"
        "for line in sys.stdin:\n"
        "    line = line.strip()\n"
        "    if not line:\n"
        "        continue\n"
        "    msg = json.loads(line)\n"
        "    rid = msg.get('id')\n"
        "    m = msg.get('method')\n"
        "    opts = [\n"
        "        {'id':'model','currentValue':MODEL,'options':[{'value':MODEL}]},\n"
        "        {'id':'thought_level','currentValue':EFFORT,'options':[{'value':EFFORT}]},\n"
        "    ]\n"
        "    if m == 'initialize':\n"
        "        print(json.dumps({'jsonrpc':'2.0','id':rid,'result':{'agentCapabilities':{}}}), flush=True)\n"
        "    elif m == 'session/fork':\n"
        "        print(json.dumps({'jsonrpc':'2.0','id':rid,'result':{'sessionId':FORK_SID,'configOptions':opts}}), flush=True)\n"
        "    elif m == 'session/set_config_option':\n"
        "        print(json.dumps({'jsonrpc':'2.0','id':rid,'result':{'configOptions':opts}}), flush=True)\n",
        encoding="utf-8",
    )
    return script


def _plain_scope_spawner(argv, *, scope_unit, cwd, env, stdin, stdout, stderr, pass_fds=()):
    del scope_unit
    child = subprocess.Popen(
        argv,
        cwd=cwd,
        env=env,
        stdin=stdin,
        stdout=stdout,
        stderr=stderr,
        start_new_session=True,
        close_fds=True,
        pass_fds=pass_fds,
    )
    return (child, None)


# ------------------------------------------------------------------ C1 · manager-quick retirement


def test_c1_manager_quick_retired_and_carried_snapshot_compatible(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """C1: quick_agent & overlays absent, fresh Manager emits zero --agents/Agent/SendMessage, carried pre-C7 resumes."""
    assert not (SCRIPTS / "claude_headless" / "quick_agent.py").exists()
    assert not (ROOT / "agents" / "prompts" / "overlays" / "claude_manager_quick_preamble.md").exists()
    assert not (ROOT / "agents" / "prompts" / "overlays" / "opencode_manager_quick_preamble.md").exists()
    assert not (SCRIPTS / "test_claude_manager_quick.py").exists()

    assert not hasattr(seat_prompt, "OC_SELF_RESUME")
    assert not hasattr(model_catalog, "manager_quick_efforts")
    models_cfg = json.loads((ROOT / "config" / "models.json").read_text(encoding="utf-8"))
    assert "manager_quick_variants" not in models_cfg

    roles_cfg = json.loads((ROOT / "config" / "claude-headless-roles.json").read_text(encoding="utf-8"))
    for mgr_role in ("manager", "manager_sub"):
        mgr_tools = roles_cfg[mgr_role]["tools"]
        assert "Agent" not in mgr_tools
        assert "SendMessage" not in mgr_tools
        assert len(mgr_tools) == 9
    assert "Manager" not in roles_cfg

    assert prompt_composer.check_all_profiles() == []
    composed = manager_mod.compose_manager_prompt()
    assert "manager_quick" not in composed

    _stage_workflowy_config(tmp_path, monkeypatch)
    run_dir = tmp_path / "fresh-mgr"
    run_dir.mkdir()
    fresh_uuid = str(uuid.uuid4())
    spec = launch_mod.build_launch(
        run_dir,
        native_uuid=fresh_uuid,
        cwd=str(tmp_path),
        model="claude-opus-5-5",
        effort="high",
        system_prompt="Fresh Manager prompt.\n",
        role="manager",
        account={"label": "primary-login", "config_dir": None},
    )
    assert not (run_dir / "agents.json").exists()
    assert "--agents" not in spec["argv"]
    assert "--forward-subagent-text" not in spec["argv"]
    assert spec["safe"]["request_env"] == {"CLAUDE_CODE_FORK_SUBAGENT": "0"}
    assert spec["env"]["CLAUDE_CODE_FORK_SUBAGENT"] == "0"

    # Carried pre-C7 Manager snapshot with agents.json + agents_sha256 resumes byte-identically.
    carried_dir = tmp_path / "carried-mgr"
    carried_dir.mkdir()
    carried_uuid = str(uuid.uuid4())
    carried_agents = b'{"manager-quick":{"description":"carried","prompt":"carried"}}\n'
    (carried_dir / "agents.json").write_bytes(carried_agents)
    agents_sha = hashlib.sha256(carried_agents).hexdigest()
    (carried_dir / "prompt.md").write_text("Carried Manager prompt.\n", encoding="utf-8")
    shutil.copy2(run_dir / "settings.json", carried_dir / "settings.json")
    (carried_dir / "mcp.json").write_text(
        json.dumps(
            {
                "mcpServers": {
                    "workflowy": {"type": "http", "url": "http://127.0.0.1:8766/mcp"},
                    "context": {"command": "python3", "args": [str(SCRIPTS / "claude_context_mcp.py")]},
                }
            }
        ),
        encoding="utf-8",
    )
    (carried_dir / "launch.json").write_text(
        json.dumps(
            {
                "role": "manager",
                "role_policy": roles_cfg["manager"],
                "agents_sha256": agents_sha,
                "workflowy_url_source": "config",
                "workflowy_url": "http://127.0.0.1:8766/mcp",
            }
        ),
        encoding="utf-8",
    )
    carried_g2 = tmp_path / "carried-mgr-g2"
    carried_g2.mkdir()
    resumed = launch_mod.build_launch(
        carried_g2,
        native_uuid=carried_uuid,
        cwd=str(tmp_path),
        model="claude-opus-5-5",
        effort="high",
        system_prompt="Carried Manager prompt.\n",
        resume=True,
        snapshot_source=str(carried_dir),
        role="manager",
        account={"label": "primary-login", "config_dir": None},
    )
    assert "--agents" in resumed["argv"]
    assert "--forward-subagent-text" in resumed["argv"]
    assert (carried_g2 / "agents.json").read_bytes() == carried_agents


# ------------------------------------------------------------------ C2a · carriers, seat_write_modules, workflowy_endpoint


def test_c2a_manager_launch_prompt_source_and_seat_write_modules(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """C2a: claude_manager_headless passes honest prompt_source and seats through seat_write_modules() on live union store."""
    monkeypatch.setattr(manager_mod, "latest_prompt_path", lambda: tmp_path / "mgr-latest.md")
    store = _make_union_store(tmp_path / "engine.sqlite3")
    try:
        # 1. Bound published-source commit propagates honestly.
        monkeypatch.setattr(
            published_source,
            "identity_from_file",
            lambda _path: {"commit": "a" * 40, "mode": "published"},
        )
        captured: list[dict[str, Any]] = []

        class _FakeClient:
            def call(self, method: str, **params: Any) -> dict[str, Any]:
                assert method == "launch"
                captured.append(dict(params))
                sid = f"cc-{params['native_uuid']}"
                with store.write("state") as tx:
                    _seed_session(
                        tx,
                        sid,
                        engine="claude",
                        role="manager",
                        prompt_source=params["prompt_source"],
                    )
                return {"execution_id": sid, "pid": 4242}

        args = cmh.build_parser().parse_args(
            ["launch", "--model", "anthropic/claude-opus-5-5", "--effort", "high", "--number", "421"]
        )
        out = cmh.run_launch(_FakeClient(), args, store=store)
        assert captured[0]["prompt_source"] == "a" * 40
        assert out["prompt_source"] == "a" * 40
        assert out["seat_number"] == 421
        seat_ans = Room.over(store).seat("role:primary")
        assert seat_ans["ok"] and seat_ans["data"]["holder"] == out["session"]
        sess_ans = Room.over(store).session(out["session"], live=False)
        assert sess_ans["ok"] and sess_ans["data"]["prompt_source"] == "a" * 40

        # 2. Unbound checkout records None (never fabricated).
        monkeypatch.setattr(published_source, "identity_from_file", lambda _path: None)
        assert cmh._resolve_prompt_source() is None
    finally:
        store.close()


def test_c2a_host_and_neon_fork_prompt_source_inheritance(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """C2a: Host.fork and Runtime.fork inherit base prompt_source only when keeping base bytes; fresh prompt records None."""
    store = _make_union_store(tmp_path / "engine.sqlite3")
    f1_cfg_path, f1_auth_reader, f1_bound_usage_reader = _stage_f1_login_and_config(store, tmp_path, monkeypatch)
    claude_script = _fake_claude_script(tmp_path)
    neon_script = _fake_neon_script(tmp_path)
    cwd_dir = tmp_path / "work"
    cwd_dir.mkdir()

    # Seed Claude base session + birth snapshot with prompt_source='base-claude-sha'.
    c_base_uuid = str(uuid.uuid4())
    c_base_id = f"cc-{c_base_uuid}"
    c_base_dir = tmp_path / "host" / c_base_uuid
    c_base_dir.mkdir(parents=True)
    (c_base_dir / "prompt.md").write_text("base claude prompt\n", encoding="utf-8")
    (c_base_dir / "settings.json").write_text("{}\n", encoding="utf-8")
    (c_base_dir / "mcp.json").write_text("{}\n", encoding="utf-8")
    (c_base_dir / "launch.json").write_text(json.dumps({"role": "worker"}), encoding="utf-8")

    # Seed Neon base session + system-prompt.txt with prompt_source='base-neon-sha'.
    n_base_uuid = str(uuid.uuid4())
    n_base_id = f"agy-{n_base_uuid}"
    n_base_dir = tmp_path / "host" / "antigravity" / n_base_uuid
    n_base_dir.mkdir(parents=True)
    (n_base_dir / "system-prompt.txt").write_text("base neon prompt\n", encoding="utf-8")

    with store.write("state") as tx:
        _seed_session(
            tx,
            c_base_id,
            engine="claude",
            role="worker",
            model="anthropic/claude-opus-5-5",
            requested_model="anthropic/claude-opus-5-5",
            effort="high",
            cwd=str(cwd_dir),
            run_dir=str(c_base_dir),
            engine_session_id=c_base_uuid,
            prompt_source="base-claude-sha",
        )
        _seed_session(
            tx,
            n_base_id,
            engine="antigravity",
            role="worker",
            model="antigravity/gemini-4-neon",
            requested_model="antigravity/gemini-4-neon",
            effort="xhigh",
            cwd=str(cwd_dir),
            run_dir=str(n_base_dir),
            engine_session_id="conv-neon-base",
            prompt_source="base-neon-sha",
        )

    h = host_mod.Host(
        root=tmp_path / "host",
        socket_path=tmp_path / "host.sock",
        engine_store=store,
        auth_reader=f1_auth_reader,
        bound_usage_reader=f1_bound_usage_reader,
        f1_config_path=f1_cfg_path,
        launch_builder=lambda _dir, **_kw: {"argv": [sys.executable, "-u", str(claude_script)], "env": dict(os.environ)},
        agy_launch_builder=lambda **_kw: {
            "argv": [sys.executable, "-u", str(neon_script)],
            "env": dict(os.environ),
            "mcp_servers": [],
        },
        agy_scope_spawner=_plain_scope_spawner,
    )

    async def scenario() -> None:
        tail_task = asyncio.create_task(channels.tail_tick(h))
        try:
            # Claude fork keeping old bytes -> inherits base prompt_source.
            c_keep = await h.fork(
                source_execution_id=c_base_id,
                auto_initialize=False,
            )
            c_keep_row = Room.over(store).session(c_keep["execution_id"], live=False)["data"]
            assert c_keep_row["prompt_source"] == "base-claude-sha"

            # Claude fork with fresh system_prompt and no prompt_source -> None (never copies old).
            c_fresh = await h.fork(
                source_execution_id=c_base_id,
                system_prompt="brand new prompt\n",
                auto_initialize=False,
            )
            c_fresh_row = Room.over(store).session(c_fresh["execution_id"], live=False)["data"]
            assert c_fresh_row["prompt_source"] is None

            # Neon fork keeping old bytes -> inherits base prompt_source.
            n_keep = await h.antigravity.fork(
                source_execution_id=n_base_id,
                auto_setup=False,
            )
            n_keep_row = Room.over(store).session(n_keep["execution_id"], live=False)["data"]
            assert n_keep_row["prompt_source"] == "base-neon-sha"

            # Neon fork with fresh system_prompt and no prompt_source -> None (never copies old).
            n_fresh = await h.antigravity.fork(
                source_execution_id=n_base_id,
                system_prompt="brand new neon prompt\n",
                auto_setup=False,
            )
            n_fresh_row = Room.over(store).session(n_fresh["execution_id"], live=False)["data"]
            assert n_fresh_row["prompt_source"] is None

            for res in (c_keep, c_fresh):
                await h.stop_session(res["execution_id"], 1, stop_grace_s=1.0, kill_grace_s=1.0)
            for res in (n_keep, n_fresh):
                await h.antigravity.close(execution_id=res["execution_id"], generation=1, stop_grace_s=1.0, kill_grace_s=1.0)
        finally:
            tail_task.cancel()
            await asyncio.gather(tail_task, return_exceptions=True)

    try:
        asyncio.run(scenario())
    finally:
        h.close_stores()
        store.close()


def test_c2a_workflowy_endpoint_single_reader_and_rig_isolate(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """C2a: launch/antigravity read exclusively via workflowy_endpoint (fail-closed) and host_main.isolate patches it."""
    missing_cfg = tmp_path / "missing-opencode.json"
    monkeypatch.setattr(workflowy_endpoint, "DEFAULT_OPENCODE_CONFIG", missing_cfg)
    fake_env = {
        "WORKFLOWY_MCP_URL": "http://10.0.0.9:8766/mcp",
        "WORKFLOWY_MCP_BEARER": "should-never-be-read",
    }

    with pytest.raises(workflowy_endpoint.WorkflowyEndpointError):
        launch_mod.resolve_workflowy_endpoint(None, fake_env)
    with pytest.raises(workflowy_endpoint.WorkflowyEndpointError):
        launch_mod._resolve_bearer(fake_env)
    with pytest.raises(workflowy_endpoint.WorkflowyEndpointError):
        antigravity.build_launch(
            execution_id="agy-fail-closed",
            generation=1,
            run_dir=tmp_path,
            host_socket=tmp_path / "host.sock",
            binding="bind-1",
        )

    # Explicit workflowy_url override stays source="explicit".
    explicit = launch_mod.resolve_workflowy_endpoint("http://127.0.0.1:9999/mcp", fake_env)
    assert explicit == {"url": "http://127.0.0.1:9999/mcp", "source": "explicit"}

    # Staging opencode.json satisfies resolve_workflowy_endpoint, _resolve_bearer, antigravity.build_launch,
    # and migrates legacy saved "gateway" / "environment" sources to "config" on resume.
    _stage_workflowy_config(tmp_path, monkeypatch)
    assert launch_mod.resolve_workflowy_endpoint(None, fake_env) == {
        "url": "http://127.0.0.1:8766/mcp",
        "source": "config",
    }
    assert launch_mod._resolve_bearer(fake_env) == "test-stage-token"
    for legacy_source in ("gateway", "environment", None):
        migrated = launch_mod._resume_endpoint(
            {"workflowy_url_source": legacy_source},
            "http://172.20.0.1:8766/mcp",
            None,
            fake_env,
        )
        assert migrated == {"url": "http://127.0.0.1:8766/mcp", "source": "config"}

    neon_spec = antigravity.build_launch(
        execution_id="agy-ok",
        generation=1,
        run_dir=tmp_path,
        host_socket=tmp_path / "host.sock",
        binding="bind-2",
    )
    wf_server = next(srv for srv in neon_spec["mcp_servers"] if srv["name"] == "workflowy")
    assert wf_server["url"] == "http://127.0.0.1:8766/mcp"
    headers = wf_server["headers"]
    if isinstance(headers, list):
        auth_hdr = next(h["value"] for h in headers if h.get("name") == "Authorization")
    else:
        auth_hdr = headers["Authorization"]
    assert auth_hdr == "Bearer test-stage-token"

    # claude_rig.host_main.isolate patches workflowy_endpoint.DEFAULT_OPENCODE_CONFIG with zero dead _mcp_url refs.
    rig_src = (SCRIPTS / "claude_rig" / "host_main.py").read_text(encoding="utf-8")
    assert "oc_common._mcp_url" not in rig_src
    assert "oc_view._mcp_url" not in rig_src
    scratch = tmp_path / "rig-scratch"
    scratch.mkdir()
    saved_default = workflowy_endpoint.DEFAULT_OPENCODE_CONFIG
    saved_env = dict(os.environ)
    try:
        rig_host_main.isolate(scratch, scratch / "host.sock", SCRIPTS)
        assert workflowy_endpoint.DEFAULT_OPENCODE_CONFIG == scratch / "no-workflowy-opencode.json"
    finally:
        monkeypatch.setattr(workflowy_endpoint, "DEFAULT_OPENCODE_CONFIG", saved_default)
        os.environ.clear()
        os.environ.update(saved_env)


# ------------------------------------------------------------------ C3 · stop-gated OpenCode restart client


def test_c3_opencode_restart_full_lifecycle_and_unit_install(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """C3: full O0 restart client lifecycle, outside-tx warm restart, recover, drain preflight, unit install, TOML."""
    store = _make_union_store(tmp_path / "engine.sqlite3")
    boot_file = tmp_path / "boot_id"
    boot_file.write_text("boot-c3-current\n", encoding="utf-8")
    fake_proc = tmp_path / "proc"
    fake_proc.mkdir()
    # Alive process at fake_proc/5001/stat (field[19] after ') ' is start_ticks = 9001).
    (fake_proc / "5001").mkdir()
    (fake_proc / "5001" / "stat").write_text(
        "5001 (claude) S " + " ".join(["0"] * 18) + " 9001 0 0\n",
        encoding="utf-8",
    )
    # pid 5002 absent in fake_proc -> I-9 'gone'.

    try:
        with store.write("state") as tx:
            _seed_session(
                tx,
                "cc-primary",
                engine="claude",
                role="manager",
                seat="role:primary",
                seat_number=1,
                holds_seat=1,
                generation=1,
                pid=5001,
                pid_start=9001,
                boot_id="boot-c3-current",
            )
            _seed_session(
                tx,
                "cc-worker-other",
                engine="claude",
                role="worker",
                generation=1,
                pid=5001,
                pid_start=9001,
                boot_id="boot-c3-current",
            )
            _seed_session(
                tx,
                "cc-gone-req",
                engine="claude",
                role="manager",
                generation=2,
                pid=5002,
                pid_start=9002,
                boot_id="boot-c3-current",
            )
            _seed_session(
                tx,
                "cc-unknown-req",
                engine="claude",
                role="manager",
                generation=1,
                pid=None,
                pid_start=None,
                boot_id="boot-c3-current",
            )
            _seed_session(
                tx,
                "cc-closed-req",
                engine="claude",
                role="manager",
                generation=1,
                pid=5001,
                pid_start=9001,
                boot_id="boot-c3-current",
                # [ap:40QKKD] rev 5 §2.1/§5.3: cancel_unrunnable checks ended_by_act (stop_act_generation == generation).
                live_state="stopped",
                stop_act_generation=1,
            )

        primary_env = _claude_caller_env("cc-primary", 1)
        worker_env = _claude_caller_env("cc-worker-other", 1)

        # 1. --after-stop --key: primary idempotent, non-primary refused.
        created_1 = opencode_server.request_restart_after_stop(
            key="rk-1", store=store, caller="cc-primary", env=primary_env, now=200.0
        )
        assert created_1["id"] == "rk-1"
        assert created_1["admission_state"] == "waiting"
        assert created_1["created"] is True
        created_1_dup = opencode_server.request_restart_after_stop(
            key="rk-1", store=store, caller="cc-primary", env=primary_env, now=201.0
        )
        assert created_1_dup["created"] is False

        with pytest.raises(StateRefused) as non_prim:
            opencode_server.request_restart_after_stop(
                key="rk-bad", store=store, caller="cc-worker-other", env=worker_env, now=202.0
            )
        assert non_prim.value.code == "no_authority"

        # 2. --cancel-request: third party refused; primary cancels cleanly.
        opencode_server.request_restart_after_stop(
            key="rk-cancel", store=store, caller="cc-primary", env=primary_env, now=203.0
        )
        with pytest.raises(StateRefused) as third_party:
            opencode_server.cancel_restart_request(
                request_id="rk-cancel", reason="nope", store=store, caller="cc-worker-other", env=worker_env, now=204.0
            )
        assert third_party.value.code == "no_authority"
        cancelled = opencode_server.cancel_restart_request(
            request_id="rk-cancel", reason="operator changed mind", store=store, caller="cc-primary", env=primary_env, now=205.0
        )
        assert cancelled["admission_state"] == "cancelled"
        assert cancelled["changed"] is True

        # 3. --request-status via Room (single + list).
        st_one = opencode_server.read_restart_request_status(request_id="rk-1", store=store)
        assert st_one["id"] == "rk-1" and st_one["effective_state"] == "waiting"
        st_all = opencode_server.read_restart_request_status(store=store)
        assert {item["id"] for item in st_all["items"]} == {"rk-1", "rk-cancel"}

        # 4. --drain-ready no-op when nothing is ready (while cancelling gone/closed waiting requests and leaving unknown).
        with store.write("operations") as tx:
            for rid, who in (
                ("rk-wait-gone", "cc-gone-req"),
                ("rk-wait-unknown", "cc-unknown-req"),
                ("rk-wait-closed", "cc-closed-req"),
            ):
                tx.execute(
                    "INSERT INTO opencode_restart_requests "
                    "(id, requested_by, requested_at, admission_state) VALUES (?, ?, 206.0, 'waiting')",
                    (rid, who),
                )
        noop_res = opencode_server.drain_ready_opencode_restarts(
            invocation_id="inv-noop",
            store=store,
            boot_id_path=boot_file,
            proc_root=fake_proc,
            now=210.0,
            restart_runner=lambda: (_ for _ in ()).throw(AssertionError("runner must not run on noop")),
        )
        assert noop_res["status"] == "noop"
        assert set(noop_res["cancelled_requests"]) == {"rk-wait-gone", "rk-wait-closed"}
        assert opencode_server.read_restart_request_status(request_id="rk-wait-gone", store=store)["cancel_reason"] == "requester_gone"
        assert opencode_server.read_restart_request_status(request_id="rk-wait-closed", store=store)["cancel_reason"] == "requester_closed"
        # Missing witness ('not known') stays untouched — NEVER guessed!
        assert opencode_server.read_restart_request_status(request_id="rk-wait-unknown", store=store)["admission_state"] == "waiting"

        # 5. Transition rk-1 to 'ready' via real F8 X5 stop, seed a stale 'started' run, then drain-ready -> completed
        #    verifying restart runner runs strictly OUTSIDE any SQLite transaction!
        with store.write("state") as tx:
            msg_row = tx.execute(
                """INSERT INTO messages (
                    key, kind, sender, "to", body, record, reply_to, supersedes, carry_of,
                    wake, delivery, created_at, state, passed_to, passed_at, passed_seq, claims
                ) VALUES (
                    'c3-msg-1', 'steer', 'engine', 'cc-primary', 'go', NULL, NULL, NULL, NULL,
                    'now', 'steer', 215.0, 'passed', 'cc-primary', 216.0, 1, 1
                ) RETURNING id"""
            ).fetchone()
            msg1_id = int(msg_row["id"])
        with store.write("operations") as tx:
            tx.execute(
                "INSERT INTO opencode_restart_runs (id, boot_id, state, started_at) "
                "VALUES ('inv-stale-1', 'boot-older', 'started', 190.0)"
            )
        state_sessions.stop(store, caller="cc-primary", env=primary_env, kind="done", covers=msg1_id, now=220.0)
        assert opencode_server.read_restart_request_status(request_id="rk-1", store=store)["admission_state"] == "ready"

        runner_saw_tx: list[bool] = []

        def _ok_runner() -> dict[str, Any]:
            runner_saw_tx.append(bool(store.db.in_transaction))
            return {"exit_code": 0, "receipt": {"outcome": "ok"}}

        done_res = opencode_server.drain_ready_opencode_restarts(
            invocation_id="inv-ok-1",
            store=store,
            boot_id_path=boot_file,
            proc_root=fake_proc,
            now=225.0,
            restart_runner=_ok_runner,
        )
        assert done_res["status"] == "completed"
        assert runner_saw_tx == [False], "warm restart I/O ran inside a SQLite transaction!"
        assert done_res["interrupted_runs"] == ["inv-stale-1"]
        stale_run = Room.over(store).opencode_restart_run("inv-stale-1")["data"]
        assert stale_run["state"] == "not known"
        rk1_after = opencode_server.read_restart_request_status(request_id="rk-1", store=store)
        assert rk1_after["admission_state"] == "assigned"
        assert rk1_after["effective_state"] == "completed"
        assert rk1_after["run_id"] == "inv-ok-1"

        # 6. Refused outcome and uncertain ('not known') outcome on fresh ready requests.
        with store.write("state") as tx:
            msg2_id = int(
                tx.execute(
                    """INSERT INTO messages (
                        key, kind, sender, "to", body, record, reply_to, supersedes, carry_of,
                        wake, delivery, created_at, state, passed_to, passed_at, passed_seq, claims
                    ) VALUES (
                        'c3-msg-2', 'steer', 'engine', 'cc-primary', 'go2', NULL, NULL, NULL, NULL,
                        'now', 'steer', 229.0, 'passed', 'cc-primary', 229.5, 2, 1
                    ) RETURNING id"""
                ).fetchone()["id"]
            )
            msg3_id = int(
                tx.execute(
                    """INSERT INTO messages (
                        key, kind, sender, "to", body, record, reply_to, supersedes, carry_of,
                        wake, delivery, created_at, state, passed_to, passed_at, passed_seq, claims
                    ) VALUES (
                        'c3-msg-3', 'steer', 'engine', 'cc-primary', 'go3', NULL, NULL, NULL, NULL,
                        'now', 'steer', 234.0, 'passed', 'cc-primary', 234.5, 3, 1
                    ) RETURNING id"""
                ).fetchone()["id"]
            )
        opencode_server.request_restart_after_stop(key="rk-refuse", store=store, caller="cc-primary", env=primary_env, now=230.0)
        state_sessions.stop(store, caller="cc-primary", env=primary_env, kind="done", covers=msg2_id, now=231.0)
        ref_res = opencode_server.drain_ready_opencode_restarts(
            invocation_id="inv-refused-1",
            store=store,
            boot_id_path=boot_file,
            proc_root=fake_proc,
            now=232.0,
            restart_runner=lambda: (_ for _ in ()).throw(RuntimeError("candidate config rejected")),
        )
        assert ref_res["status"] == "refused"
        assert opencode_server.read_restart_request_status(request_id="rk-refuse", store=store)["effective_state"] == "refused"

        opencode_server.request_restart_after_stop(key="rk-uncertain", store=store, caller="cc-primary", env=primary_env, now=235.0)
        state_sessions.stop(store, caller="cc-primary", env=primary_env, kind="done", covers=msg3_id, now=236.0)
        unk_res = opencode_server.drain_ready_opencode_restarts(
            invocation_id="inv-unk-1",
            store=store,
            boot_id_path=boot_file,
            proc_root=fake_proc,
            now=237.0,
            restart_runner=lambda: (_ for _ in ()).throw(OSError("connection reset during restart")),
        )
        assert unk_res["status"] == "not known"
        assert opencode_server.read_restart_request_status(request_id="rk-uncertain", store=store)["effective_state"] == "not known"

        # 7. --recover-run: refuses active invocation; marks ended run 'not known' (NEVER 'completed').
        with store.write("operations") as tx:
            tx.execute(
                "INSERT INTO opencode_restart_runs (id, boot_id, state, started_at) "
                "VALUES ('inv-rec-active', 'boot-c3-current', 'started', 240.0)"
            )
            tx.execute(
                "INSERT INTO opencode_restart_runs (id, boot_id, state, started_at) "
                "VALUES ('inv-rec-ended', 'boot-c3-current', 'started', 241.0)"
            )
        with pytest.raises(StateRefused) as active_err:
            opencode_server.recover_restart_run(
                run_id="inv-rec-active",
                store=store,
                caller="cc-primary",
                env=primary_env,
                boot_id_path=boot_file,
                systemd_reader=lambda _u: {"InvocationID": "inv-rec-active", "ActiveState": "active", "Result": "success"},
                now=242.0,
            )
        assert active_err.value.code == "run_still_active"

        rec_ended = opencode_server.recover_restart_run(
            run_id="inv-rec-ended",
            store=store,
            caller="cc-primary",
            env=primary_env,
            boot_id_path=boot_file,
            systemd_reader=lambda _u: {
                "InvocationID": "inv-rec-ended",
                "ActiveState": "failed",
                "Result": "exit-code",
                "ExecMainStatus": "1",
            },
            now=243.0,
        )
        assert rec_ended["state"] == "not known"
        rec_payload = json.loads(rec_ended["answer_json"])
        assert rec_payload["native_history"] == "available"
        assert rec_payload["native_result"]["Result"] == "exit-code"

        # 8. CLI --request-status --json + --install-restart-unit --unit-dir tmp_path (zero systemctl calls).
        rc_status = opencode_server.main(["--request-status", "rk-1", "--store-path", str(tmp_path / "engine.sqlite3"), "--json"])
        assert rc_status == 0
        parsed_status = json.loads(capsys.readouterr().out)
        assert parsed_status["id"] == "rk-1" and parsed_status["effective_state"] == "completed"

        unit_dir = tmp_path / "systemd-units"
        rc_install = opencode_server.main(["--install-restart-unit", "--unit-dir", str(unit_dir), "--json"])
        assert rc_install == 0
        install_out = json.loads(capsys.readouterr().out)
        assert install_out["unit_dir"] == str(unit_dir)
        svc_text = (unit_dir / "oc-opencode-restart.service").read_text(encoding="utf-8")
        tmr_text = (unit_dir / "oc-opencode-restart.timer").read_text(encoding="utf-8")
        assert "@REPO@" not in svc_text and "@OC_SH@" not in svc_text and "@USER@" not in svc_text
        assert "Type=oneshot" in svc_text
        assert "KillMode=control-group" in svc_text
        assert "--drain-ready" in svc_text
        assert "engine stopped" in svc_text
        assert "TimeoutStartSec" not in svc_text and "TimeoutStopSec" not in svc_text
        assert "[Timer]" in tmr_text

        # 9. config/field_ownership.toml parses cleanly via identity.load_non_session_actors() + [[units]].
        actors = identity.load_non_session_actors()
        assert actors["oc-opencode-restart.service"]["id"] == "job:oc-opencode-restart"
        assert actors["oc-opencode-restart.service"]["acts"] == ["own_failure", "notice", "opencode_restart"]
        raw_toml = tomllib.loads((ROOT / "config" / "field_ownership.toml").read_text(encoding="utf-8"))
        units_by_name = {u["unit"]: u for u in raw_toml["units"]}
        assert units_by_name["oc-opencode-restart.service"] == {
            "unit": "oc-opencode-restart.service",
            "owner_unit": "unit3",
            "manager": "system",
            "class": "timer_job",
            "timer": "oc-opencode-restart.timer",
            "halt_class": "pause",
        }
    finally:
        store.close()


# ------------------------------------------------------------------ C4 · Two-door Claude Desktop recovery artifact


def test_c4_recovery_doors_doc_parser_and_rollback_help(tmp_path: Path) -> None:
    """C4: docs/c7-recovery-doors.md carries exact stated-loss line, valid Door 1 CLI flags, and real Door 2 --help."""
    doc_path = ROOT / "docs" / "c7-recovery-doors.md"
    assert doc_path.is_file()
    text = doc_path.read_text(encoding="utf-8")

    # Exact locked Door 2 stated-loss line.
    stated_loss = (
        "What a rollback loses: whatever the new store has taken in since C7 step 6 "
        "(messages, decisions, rulings)."
    )
    assert stated_loss in text

    # Door 1A (pre-C7 abort) and Post-Step-8 Reference (post-C7 case-4 bootstrap): verify both launch commands,
    # and parse the post-C7 case-4 command via real build_parser().
    launch_matches = re.findall(r"claude_manager_headless\.sh\s+(launch\b[^\n]+)", text)
    assert len(launch_matches) >= 2, "Door 1A and Post-Step-8 launch commands missing from docs/c7-recovery-doors.md"
    assert launch_matches[0].strip() == "launch --model claude-opus-5-5 --effort high"
    post_c7_cmd = next((cmd for cmd in launch_matches if "--number" in cmd), None)
    assert post_c7_cmd is not None, "Post-Step-8 case-4 launch command with --number missing"
    door1_argv = shlex.split(post_c7_cmd.replace("<N>", "425"))
    parsed = cmh.build_parser().parse_args(door1_argv)
    assert parsed.command == "launch"
    assert parsed.model == "anthropic/claude-opus-5-5"
    assert parsed.effort == "high"
    assert parsed.number == 425
    assert "claude_host.sh start" in text
    assert "claude_host.sh call health" in text
    assert "oc.sh room session <EXEC_ID>" in text
    assert "cold-bootstrap `role:primary` on case 4" in text
    assert cmh.PrimaryAlreadySeatedError.code == "primary_already_seated"
    assert "manager-quick" not in text

    # Door 2: exact staged c7_rollback.sh --manifest invocation + real copied script --help exits 0.
    door2_match = re.search(
        r"bash\s+/mnt/e/__daniel347x/__Files/ManagerLibrary/backups/c7-rollback-<activation_id>/c7_rollback\.sh\s+--manifest\s+/mnt/e/__daniel347x/__Files/ManagerLibrary/backups/c7-rollback-<activation_id>/manifest\.json",
        text,
    )
    assert door2_match is not None, "Door 2 staged c7_rollback.sh --manifest invocation missing"
    assert "Rolled back to pre-C7 commit <pre-C7 SHA>; fresh pre-C7 Manager execution_id=<EXEC_ID>" in text
    assert "10c_manifest.json" in text

    rb_copy = tmp_path / "c7_rollback.sh"
    shutil.copy2(SCRIPTS / "c7_rollback.sh", rb_copy)
    rb_copy.chmod(0o755)
    help_run = subprocess.run(["bash", str(rb_copy), "--help"], capture_output=True, text=True, check=False)
    assert help_run.returncode == 0, help_run.stderr
    assert stated_loss in help_run.stdout
    assert "--manifest" in help_run.stdout
