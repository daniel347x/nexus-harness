"""Unit 3 3k (K1 / D-3, B2, U1) tests: root birth snapshots, Host.fork/Runtime.fork, narrow resume, B2(a)/(b), U1 pre-exec vs post-spawn."""
from __future__ import annotations

import asyncio
import errno
import inspect
import json
import os
from pathlib import Path
import subprocess
import sys
import time
import types
from typing import Any
import uuid

import pytest

_SCRIPTS = str(Path(__file__).resolve().parent)
if _SCRIPTS not in sys.path:
    sys.path.insert(0, _SCRIPTS)

import claude_manager_headless
import oc_backend
from claude_headless import accounts, antigravity, channels, host as host_mod
from engine import identity
from engine.purge import schema as purge_schema
from engine.state import StateRefused, messages, process as proc_mod, schema as state_schema, sessions as session_writers
from engine.store import Store as EngineStore


_LOGIN_EMAIL = "d3b2@example.invalid"
_LOGIN_ID = accounts.email_identity(_LOGIN_EMAIL)
_LOGIN_SCOPE = "acct-d3b2/org-d3b2"


def _auth_reader(_config_dir):
    return {"loggedIn": True, "authMethod": "claude.ai", "apiProvider": "firstParty",
            "email": _LOGIN_EMAIL, "accountId": "acct-d3b2", "subscriptionType": "max", "loginExpiresAt": None}


def _bound_usage_reader(_config_dir, *, login_expires_at):
    return {"ok": True, "auth_refused": False, "profile_ok": True, "usage_ok": True,
            "scope": _LOGIN_SCOPE, "profile_email": _LOGIN_EMAIL, "profile_identity": _LOGIN_ID,
            "usage": {"seven_day": {"utilization": 12.0}, "five_hour": {"utilization": 5.0}},
            "profile_error": None, "usage_error": None}


@pytest.fixture(autouse=True)
def _offline_claude_preflight(monkeypatch):
    monkeypatch.setattr(accounts, "auth_status", _auth_reader)
    monkeypatch.setattr(accounts, "read_bound_usage_and_profile", _bound_usage_reader)


def _open_engine(tmp_path: Path) -> EngineStore:
    store = EngineStore.open(tmp_path / "engine.sqlite3", create=True)
    state_schema.ensure(store)
    purge_schema.ensure(store)  # Lifecycle §2.2: Room reads the real purge fact.
    from engine.login import schema as login_schema
    login_schema.ensure(store)
    with store.write("login") as tx:
        tx.execute(
            "INSERT OR REPLACE INTO login_selection (engine, label, config_dir, identity, scope, version, selected_at) "
            "VALUES ('claude', 'd3b2-login', 'default', ?, ?, 1, '2026-12-16T00:00:00Z')",
            (_LOGIN_ID, _LOGIN_SCOPE),
        )
    from engine.neon_gate import schema as neon_gate_schema
    neon_gate_schema.ensure(store)
    with store.write("neon_gate") as tx:
        tx.execute(
            "INSERT INTO neon_gate (id, state, set_at, set_by, version) "
            "VALUES (1, 'open', '2026-12-15T00:00:00Z', 'cc-test-seed', 1)"
        )
    return store


def _bind_fillers(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    *,
    name: str,
    x1: Any = None,
    x4: Any = None,
    x12: Any = None,
    x12_modules: list[str] | None = None,
) -> Path:
    mod = types.ModuleType(name)
    mod.make_f1 = lambda ctx: {
        "X1": x1 or (lambda tx, **kw: None),
        **({"X4": x4} if x4 is not None else {}),
    }
    f1_ifaces = '["X1", "X4"]' if x4 is not None else '["X1"]'
    parts = [
        "message_key_families = []\n",
        f'[[extension_fillers]]\npiece = "F1"\nfactory = "{name}:make_f1"\ninterfaces = {f1_ifaces}\nstore_modules = []\n',
        '[[extension_fillers]]\npiece = "F4"\nfactory = "engine.app.fillers:build_f4_fillers"\n'
        'interfaces = ["X14"]\nstore_modules = []\n',
    ]
    if x12 is not None:
        mod.make_f2 = lambda ctx: {"X12": x12}
        mods_toml = ", ".join(json.dumps(m) for m in (x12_modules or ["purge"]))
        parts.append(
            f'[[extension_fillers]]\npiece = "F2"\nfactory = "{name}:make_f2"\ninterfaces = ["X12"]\nstore_modules = [{mods_toml}]\n'
        )
    monkeypatch.setitem(sys.modules, name, mod)
    cfg = tmp_path / f"{name}.toml"
    cfg.write_text("\n".join(parts), encoding="utf-8")
    monkeypatch.setattr(identity, "DEFAULT_OWNERSHIP_CONFIG", cfg)
    return cfg


def _fake_claude_script(
    tmp_path: Path,
    *,
    applied_model: str = "claude-opus-4-6",
    effort: str = "high",
    filename: str = "fake_claude_d3.py",
) -> Path:
    script = tmp_path / filename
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
        "            body = {'applied':{'model':MODEL,'effort':EFFORT,'apiProvider':'firstParty'},'errors':[],'withheld':False,'served_settings_state':'ok','sources':[{'source':'flagSettings'}]}\n"
        "            print(json.dumps({'type':'control_response','response':{'subtype':'success','request_id':rid,'response':body}}), flush=True)\n",
        encoding="utf-8",
    )
    return script


def _fake_neon_script(
    tmp_path: Path,
    *,
    model: str = "gemini-4-neon",
    effort: str = "xhigh",
    new_session_id: str = "conv-root-1",
    fork_session_id: str = "conv-fork-2",
    fail_on_method: str | None = None,
    filename: str = "fake_neon_d3.py",
) -> Path:
    script = tmp_path / filename
    script.write_text(
        "import json, sys\n"
        f"MODEL = {model!r}\n"
        f"EFFORT = {effort!r}\n"
        f"NEW_SID = {new_session_id!r}\n"
        f"FORK_SID = {fork_session_id!r}\n"
        f"FAIL_M = {fail_on_method!r}\n"
        "for line in sys.stdin:\n"
        "    line = line.strip()\n"
        "    if not line:\n"
        "        continue\n"
        "    msg = json.loads(line)\n"
        "    rid = msg.get('id')\n"
        "    m = msg.get('method')\n"
        "    if FAIL_M and m == FAIL_M:\n"
        "        print(json.dumps({'jsonrpc':'2.0','id':rid,'error':{'code':-32000,'message':'injected_acp_failure'}}), flush=True)\n"
        "        continue\n"
        "    opts = [\n"
        "        {'id':'model','currentValue':MODEL,'options':[{'value':MODEL}]},\n"
        "        {'id':'thought_level','currentValue':EFFORT,'options':[{'value':EFFORT}]},\n"
        "    ]\n"
        "    if m == 'initialize':\n"
        "        print(json.dumps({'jsonrpc':'2.0','id':rid,'result':{'agentCapabilities':{}}}), flush=True)\n"
        "    elif m == 'session/new':\n"
        "        print(json.dumps({'jsonrpc':'2.0','id':rid,'result':{'sessionId':NEW_SID,'configOptions':opts}}), flush=True)\n"
        "    elif m == 'session/fork':\n"
        "        print(json.dumps({'jsonrpc':'2.0','id':rid,'result':{'sessionId':FORK_SID,'configOptions':opts}}), flush=True)\n"
        "    elif m in ('session/resume', 'session/load'):\n"
        "        sid = (msg.get('params') or {}).get('sessionId') or NEW_SID\n"
        "        print(json.dumps({'jsonrpc':'2.0','id':rid,'result':{'sessionId':sid,'configOptions':opts}}), flush=True)\n"
        "    elif m == 'session/set_config_option':\n"
        "        print(json.dumps({'jsonrpc':'2.0','id':rid,'result':{'configOptions':opts}}), flush=True)\n",
        encoding="utf-8",
    )
    return script


def _plain_scope_spawner(argv, *, scope_unit, cwd, env, stdin, stdout, stderr, pass_fds=()):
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


async def _stop_claude_and_drain(h: host_mod.Host, exec_id: str, sid: str, generation: int) -> None:
    sess = h.sessions.get(sid)
    await h.stop_session(exec_id, generation, stop_grace_s=1.0, kill_grace_s=1.0)
    if sess is not None:
        await asyncio.wait_for(sess.drained_event.wait(), timeout=5.0)


async def _close_neon_and_drain(h: host_mod.Host, exec_id: str, sid: str, generation: int) -> None:
    sess = h.antigravity.sessions.get(sid)
    await h.antigravity.close(execution_id=exec_id, generation=generation, stop_grace_s=1.0, kill_grace_s=1.0)
    if sess is not None:
        await asyncio.wait_for(sess.drained_event.wait(), timeout=5.0)


def test_root_run_dir_birth_snapshot_claude_and_neon(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _bind_fillers(tmp_path, monkeypatch, name="_f1_d3_birth_snap")
    eng = _open_engine(tmp_path)
    claude_script = _fake_claude_script(tmp_path)
    neon_script = _fake_neon_script(tmp_path)
    h = host_mod.Host(
        root=tmp_path / "host",
        socket_path=tmp_path / "host.sock",
        engine_store=eng,
        launch_builder=lambda gen_dir, **kw: {"argv": [sys.executable, "-u", str(claude_script)], "env": dict(os.environ)},
        agy_launch_builder=lambda **kw: {
            "argv": [sys.executable, "-u", str(neon_script)],
            "env": dict(os.environ),
            "mcp_servers": [],
        },
        agy_scope_spawner=_plain_scope_spawner,
    )

    async def scenario() -> None:
        tail_task = asyncio.create_task(channels.tail_tick(h))
        try:
            # Claude: native_uuid=None mints UUID, writes birth snapshot directly under session_dir (NOT g000001/).
            c_res = await h.launch(
                cwd=str(tmp_path),
                model="anthropic/claude-opus-4-6",
                effort="high",
                system_prompt="claude root prompt",
                await_confirmation=True,
            )
            c_sid = c_res["native_uuid"]
            c_exec = c_res["execution_id"]
            assert c_exec == f"cc-{c_sid}"
            c_dir = Path(c_res["run_dir"])
            assert c_dir == tmp_path / "host" / c_sid
            for fname in ("prompt.md", "settings.json", "mcp.json", "launch.json"):
                assert (c_dir / fname).is_file()
                assert not (c_dir / "g000001" / fname).exists()
            assert (c_dir / "prompt.md").read_text(encoding="utf-8") == "claude root prompt"
            c_row = eng.read("SELECT cwd, effort, run_dir, model, requested_model FROM sessions WHERE id = ?", (c_exec,))[0]
            assert (c_row["cwd"], c_row["effort"], c_row["run_dir"], c_row["model"], c_row["requested_model"]) == (
                str(tmp_path),
                "high",
                str(c_dir),
                "anthropic/claude-opus-4-6",
                "anthropic/claude-opus-4-6",
            )

            # Neon: cwd=None creates session_dir/workspace and writes system-prompt.txt directly under session_dir (NOT g000001/).
            n_res = await h.antigravity.launch(
                model="antigravity/gemini-4-neon",
                effort="xhigh",
                system_prompt="neon root prompt",
            )
            n_exec = n_res["execution_id"]
            n_dir = Path(n_res["run_dir"])
            assert (n_dir / "system-prompt.txt").is_file()
            assert (n_dir / "system-prompt.txt").read_text(encoding="utf-8") == "neon root prompt"
            assert not (n_dir / "g000001" / "system-prompt.txt").exists()
            assert (n_dir / "workspace").is_dir()
            n_row = eng.read("SELECT cwd, effort, run_dir, model, requested_model FROM sessions WHERE id = ?", (n_exec,))[0]
            assert n_row["cwd"] == str(n_dir / "workspace")
            assert n_row["effort"] == "xhigh"
            assert n_row["run_dir"] == str(n_dir)
            assert n_row["model"] == "antigravity/gemini-4-neon"
            assert n_row["requested_model"] == "antigravity/gemini-4-neon"

            await _stop_claude_and_drain(h, c_exec, c_sid, 1)
            await _close_neon_and_drain(h, n_exec, n_exec[4:], 1)
        finally:
            tail_task.cancel()
            await asyncio.gather(tail_task, return_exceptions=True)

    try:
        asyncio.run(scenario())
    finally:
        h.close_stores()
        eng.close()


def test_claude_host_fork_and_neon_runtime_fork_inherit_birth_facts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    x12_calls: list[dict[str, Any]] = []

    def _x12(tx: Any, **kw: Any) -> None:
        x12_calls.append(dict(kw))

    _bind_fillers(tmp_path, monkeypatch, name="_f1f2_d3_fork", x12=_x12, x12_modules=["purge"])
    eng = _open_engine(tmp_path)
    claude_script = _fake_claude_script(tmp_path)
    neon_script = _fake_neon_script(
        tmp_path, effort="high", new_session_id="conv-base-1", fork_session_id="conv-child-2"
    )
    builder_seen: list[dict[str, Any]] = []

    def inspecting_claude_builder(gen_dir, **kw):
        builder_seen.append(dict(kw))
        return {"argv": [sys.executable, "-u", str(claude_script)], "env": dict(os.environ)}

    h = host_mod.Host(
        root=tmp_path / "host",
        socket_path=tmp_path / "host.sock",
        engine_store=eng,
        launch_builder=inspecting_claude_builder,
        agy_launch_builder=lambda **kw: {
            "argv": [sys.executable, "-u", str(neon_script)],
            "env": dict(os.environ),
            "mcp_servers": [],
        },
        agy_scope_spawner=_plain_scope_spawner,
    )

    async def scenario() -> None:
        tail_task = asyncio.create_task(channels.tail_tick(h))
        try:
            assert "fork" in host_mod.IMPLEMENTED_VERBS

            # 1. Claude base launch -> Host.fork via Host.dispatch inherits model/effort/cwd/birth snapshot.
            c_base = await h.launch(
                cwd=str(tmp_path),
                model="anthropic/claude-opus-4-6",
                effort="medium",
                system_prompt="base claude prompt",
                await_confirmation=True,
            )
            c_base_id = c_base["execution_id"]
            c_base_sid = c_base["native_uuid"]

            # Fork as canonical Manager or Manager sub-session is refused.
            for forbidden_role in ("manager", "manager_sub"):
                with pytest.raises(ValueError, match="Manager"):
                    await h.fork(source_execution_id=c_base_id, role=forbidden_role)

            c_child = await h.dispatch(
                {
                    "method": "fork",
                    "params": {
                        "source_execution_id": c_base_id,
                        "await_confirmation": True,
                    },
                }
            )
            c_child_id = c_child["execution_id"]
            c_child_sid = c_child["native_uuid"]
            assert c_child_id != c_base_id
            assert c_child["model"] == "anthropic/claude-opus-4-6"
            child_row = eng.read("SELECT cwd, effort, requested_model, model, run_dir FROM sessions WHERE id = ?", (c_child_id,))[0]
            assert child_row["cwd"] == str(tmp_path)
            assert child_row["effort"] == "medium"
            assert child_row["requested_model"] == "anthropic/claude-opus-4-6"
            assert child_row["model"] == "anthropic/claude-opus-4-6"
            assert (Path(child_row["run_dir"]) / "prompt.md").read_text(encoding="utf-8") == "base claude prompt"
            fork_kw = builder_seen[-1]
            assert fork_kw["fork_from"] == c_base_sid
            assert fork_kw["snapshot_source"] == c_base["run_dir"]
            assert fork_kw["model"] == "claude-opus-4-6"
            assert any(c.get("phase") == "start" and c.get("source") == c_base_id for c in x12_calls)

            # Base with NULL confirmed model refuses model_not_known when model omitted.
            with eng.write("state") as tx:
                session_writers.clear_model(tx, session=c_base_id, generation=1)
            with pytest.raises(host_mod.SendBusy) as mk_exc:
                await h.fork(source_execution_id=c_base_id)
            assert mk_exc.value.code == "model_not_known"

            # Base missing birth snapshot refuses snapshot_missing.
            (Path(c_base["run_dir"]) / "launch.json").unlink()
            with pytest.raises(host_mod.SendBusy) as sm_exc:
                await h.fork(source_execution_id=c_base_id, model="anthropic/claude-opus-4-6")
            assert sm_exc.value.code == "snapshot_missing"

            # 2. Neon base launch -> Runtime.fork inherits canonical model/effort/cwd/system-prompt and registers X12 native_source.
            x12_calls.clear()
            n_base = await h.antigravity.launch(
                cwd=str(tmp_path),
                model="antigravity/gemini-4-neon",
                effort="high",
                system_prompt="base neon prompt",
            )
            n_base_id = n_base["execution_id"]
            assert n_base["engine_session_id"] == "conv-base-1"

            n_child = await h.antigravity.fork(source_execution_id=n_base_id)
            n_child_id = n_child["execution_id"]
            assert n_child["engine_session_id"] == "conv-child-2"
            assert n_child["model"] == "antigravity/gemini-4-neon"
            nc_row = eng.read("SELECT cwd, effort, requested_model, model, run_dir FROM sessions WHERE id = ?", (n_child_id,))[0]
            assert (nc_row["cwd"], nc_row["effort"], nc_row["requested_model"], nc_row["model"]) == (
                str(tmp_path),
                "high",
                "antigravity/gemini-4-neon",
                "antigravity/gemini-4-neon",
            )
            assert (Path(nc_row["run_dir"]) / "system-prompt.txt").read_text(encoding="utf-8") == "base neon prompt"
            assert any(c.get("phase") == "start" and c.get("source") == "conv-base-1" for c in x12_calls)

            # Neon fork with missing system-prompt.txt refuses snapshot_missing.
            (Path(n_base["run_dir"]) / "system-prompt.txt").unlink()
            with pytest.raises(host_mod.SendBusy) as nsm_exc:
                await h.antigravity.fork(source_execution_id=n_base_id)
            assert nsm_exc.value.code == "snapshot_missing"

            # Clean up all 4 live sessions.
            for cid, csid in ((c_base_id, c_base_sid), (c_child_id, c_child_sid)):
                await _stop_claude_and_drain(h, cid, csid, 1)
            for nid in (n_base_id, n_child_id):
                await _close_neon_and_drain(h, nid, nid[4:], 1)
        finally:
            tail_task.cancel()
            await asyncio.gather(tail_task, return_exceptions=True)

    try:
        asyncio.run(scenario())
    finally:
        h.close_stores()
        eng.close()


def test_narrow_d3_resume_refuses_caller_cwd_system_prompt_and_missing_snapshot_and_drops_effort_defaults(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _bind_fillers(tmp_path, monkeypatch, name="_f1_d3_narrow")
    # Zero effort defaults on Host.launch and Runtime.launch! Host.launch takes None only to name a missing
    # effort as an invalid_argument refusal (instead of a TypeError the wire envelope hid); it never fills one.
    assert inspect.signature(host_mod.Host.launch).parameters["effort"].default is None
    assert inspect.signature(antigravity.Runtime.launch).parameters["effort"].default is inspect.Parameter.empty
    assert "cwd" not in inspect.signature(host_mod.Host.resume).parameters
    assert "system_prompt" not in inspect.signature(host_mod.Host.resume).parameters
    assert "cwd" not in inspect.signature(antigravity.Runtime._attach).parameters
    assert "system_prompt" not in inspect.signature(antigravity.Runtime._attach).parameters

    eng = _open_engine(tmp_path)
    claude_script = _fake_claude_script(tmp_path)
    neon_script = _fake_neon_script(tmp_path)
    resume_seen: list[dict[str, Any]] = []

    def claude_builder(gen_dir, **kw):
        resume_seen.append(dict(kw))
        return {"argv": [sys.executable, "-u", str(claude_script)], "env": dict(os.environ)}

    h = host_mod.Host(
        root=tmp_path / "host",
        socket_path=tmp_path / "host.sock",
        engine_store=eng,
        launch_builder=claude_builder,
        agy_launch_builder=lambda **kw: {
            "argv": [sys.executable, "-u", str(neon_script)],
            "env": dict(os.environ),
            "mcp_servers": [],
        },
        agy_scope_spawner=_plain_scope_spawner,
    )

    async def scenario() -> None:
        tail_task = asyncio.create_task(channels.tail_tick(h))
        try:
            # Caller cwd/system_prompt on resume/load are refused over dispatch.
            for bad_key in ("cwd", "system_prompt"):
                with pytest.raises(host_mod.SendBusy) as exc:
                    await h.dispatch({"method": "resume", "params": {"execution_id": "cc-x", "expect_generation": 1, bad_key: str(tmp_path)}})
                assert exc.value.code == "invalid_argument"
                for op in ("resume", "load"):
                    with pytest.raises(host_mod.SendBusy) as nexc:
                        await h.dispatch(
                            {
                                "method": "antigravity",
                                "params": {"operation": op, "execution_id": "agy-x", "expect_generation": 1, bad_key: str(tmp_path)},
                            }
                        )
                    assert nexc.value.code == "invalid_argument"

            # Launch Claude g=1, stop & drain.
            c_res = await h.launch(
                cwd=str(tmp_path),
                model="anthropic/claude-opus-4-6",
                effort="high",
                system_prompt="persisted claude prompt",
                auto_initialize=False,
            )
            c_exec = c_res["execution_id"]
            c_sid = c_res["native_uuid"]
            with eng.write("state") as tx:
                session_writers.confirm_model(tx, session=c_exec, generation=1, model="anthropic/claude-opus-4-6")
            await _stop_claude_and_drain(h, c_exec, c_sid, 1)

            # Remove prompt.md -> snapshot_missing BEFORE advancing generation!
            prompt_md = Path(c_res["run_dir"]) / "prompt.md"
            prompt_md.unlink()
            with pytest.raises(host_mod.SendBusy) as c_sm:
                await h.resume(execution_id=c_exec, expect_generation=1, auto_initialize=False)
            assert c_sm.value.code == "snapshot_missing"
            assert eng.read("SELECT generation FROM sessions WHERE id = ?", (c_exec,))[0]["generation"] == 1

            # Restore prompt.md -> narrow resume with explicit effort override succeeds from next_res!
            prompt_md.write_text("persisted claude prompt", encoding="utf-8")
            c_res2 = await h.resume(execution_id=c_exec, expect_generation=1, effort="low", auto_initialize=False)
            assert c_res2["generation"] == 2
            assert resume_seen[-1]["cwd"] == str(tmp_path)
            assert resume_seen[-1]["effort"] == "low"
            assert resume_seen[-1]["system_prompt"] == "persisted claude prompt"
            assert resume_seen[-1]["model"] == "claude-opus-4-6"
            assert eng.read("SELECT effort, cwd FROM sessions WHERE id = ?", (c_exec,))[0]["effort"] == "low"

            # Lifecycle §4.3: stop and drain the generation; resume needs no retired flag clear.
            n_res = await h.antigravity.launch(
                cwd=str(tmp_path),
                model="antigravity/gemini-4-neon",
                effort="xhigh",
                system_prompt="persisted neon prompt",
                auto_setup=False,
            )
            n_exec = n_res["execution_id"]
            n_sid = n_exec[4:]
            with eng.write("state") as tx:
                session_writers.confirm_model(tx, session=n_exec, generation=1, model="antigravity/gemini-4-neon")
            await _close_neon_and_drain(h, n_exec, n_sid, 1)
            sp_txt = Path(n_res["run_dir"]) / "system-prompt.txt"
            sp_txt.unlink()
            with pytest.raises(host_mod.SendBusy) as n_sm:
                await h.antigravity.resume(execution_id=n_exec, expect_generation=1, auto_setup=False)
            assert n_sm.value.code == "snapshot_missing"
            assert eng.read("SELECT generation FROM sessions WHERE id = ?", (n_exec,))[0]["generation"] == 1

            sp_txt.write_text("persisted neon prompt", encoding="utf-8")
            n_res2 = await h.antigravity.resume(execution_id=n_exec, expect_generation=1, auto_setup=False)
            assert n_res2["generation"] == 2
            assert h.antigravity.sessions[n_sid].system_prompt == "persisted neon prompt"

            await _stop_claude_and_drain(h, c_exec, c_sid, 2)
            await _close_neon_and_drain(h, n_exec, n_sid, 2)
        finally:
            tail_task.cancel()
            await asyncio.gather(tail_task, return_exceptions=True)

    try:
        asyncio.run(scenario())
    finally:
        h.close_stores()
        eng.close()


def test_b2a_canonical_model_normalization_host_neon_manager_and_readback(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _bind_fillers(tmp_path, monkeypatch, name="_f1_b2a_norm")
    # 1. claude_manager_headless.build_launch_params normalizes bare model -> canonical via oc_backend.
    params = claude_manager_headless.build_launch_params(
        "mgr prompt",
        native_uuid=str(uuid.uuid4()),
        cwd=str(tmp_path),
        model="claude-opus-4-6",
        effort="high",
    )
    assert params["model"] == "anthropic/claude-opus-4-6"
    assert params["effort"] == "high"

    # 2. Bare model on Host.launch / Runtime.launch is refused (zero bare fallback).
    eng = _open_engine(tmp_path)
    unknown_script = _fake_claude_script(tmp_path, applied_model="claude-unrecognized-99", filename="fake_unknown.py")
    h = host_mod.Host(
        root=tmp_path / "host",
        socket_path=tmp_path / "host.sock",
        engine_store=eng,
        launch_builder=lambda gen_dir, **kw: {"argv": [sys.executable, "-u", str(unknown_script)], "env": dict(os.environ)},
        agy_scope_spawner=_plain_scope_spawner,
    )

    async def scenario() -> None:
        tail_task = asyncio.create_task(channels.tail_tick(h))
        try:
            with pytest.raises(oc_backend.SeatError) as c_bare:
                await h.launch(cwd=str(tmp_path), model="claude-opus-4-6", effort="high", system_prompt="", auto_initialize=False)
            assert c_bare.value.code == "invalid_model"

            with pytest.raises(oc_backend.SeatError) as n_bare:
                await h.antigravity.launch(cwd=str(tmp_path), model="gemini-4-neon", effort="xhigh", auto_setup=False)
            assert n_bare.value.code == "invalid_model"

            # 3. Unrecognized Claude readback model leaves sessions.model = NULL AND fails protected readback not_proved!
            res = await h.launch(
                cwd=str(tmp_path),
                model="anthropic/claude-opus-4-6",
                effort="high",
                system_prompt="",
                await_confirmation=True,
            )
            exec_id = res["execution_id"]
            sid = res["native_uuid"]
            assert res["model"] is None
            assert eng.read("SELECT model FROM sessions WHERE id = ?", (exec_id,))[0]["model"] is None

            ok, applied, code, _detail = host_mod.validate_protected_readback(
                {
                    "status": "success",
                    "response": {
                        "response": {
                            "applied": {
                                "model": "claude-unrecognized-99",
                                "effort": "high",
                                "apiProvider": "firstParty",
                            },
                            "errors": [],
                            "withheld": False,
                            "served_settings_state": "ok",
                            "sources": [{"source": "flagSettings"}],
                        }
                    },
                },
                frozenset(),
                {"models": {"anthropic/claude-opus-4-6": {"family": "claude"}}, "rules": {}},
            )
            assert ok is False
            assert applied is None
            assert code == "not_proved"

            await _stop_claude_and_drain(h, exec_id, sid, 1)
        finally:
            tail_task.cancel()
            await asyncio.gather(tail_task, return_exceptions=True)

    try:
        asyncio.run(scenario())
    finally:
        h.close_stores()
        eng.close()


def test_b2b_claude_await_confirmation_x4_and_neon_sync_setup_acp_cleanup(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    x4_calls: list[dict[str, Any]] = []
    x12_calls: list[dict[str, Any]] = []
    refuse_x4_phase: dict[str, str | None] = {"phase": "initialize"}

    def _x4(
        tx: Any,
        *,
        phase: str,
        session: str,
        generation: int,
        expected_identity: str | None = None,
        expected_scope: str | None = None,
        reply: Any = None,
    ) -> None:
        x4_calls.append(
            {
                "phase": phase,
                "session": session,
                "generation": generation,
                "expected_identity": expected_identity,
                "expected_scope": expected_scope,
                "reply": reply,
            }
        )
        if refuse_x4_phase["phase"] == phase:
            raise StateRefused("login_account_mismatch", f"x4 refused at {phase}")

    def _x12(tx: Any, **kw: Any) -> None:
        x12_calls.append(dict(kw))

    _bind_fillers(tmp_path, monkeypatch, name="_f1f2_b2b", x4=_x4, x12=_x12, x12_modules=["purge"])
    eng = _open_engine(tmp_path)
    claude_script = _fake_claude_script(tmp_path)
    bad_neon_script = _fake_neon_script(tmp_path, fail_on_method="session/new", filename="fake_neon_fail.py")
    h = host_mod.Host(
        root=tmp_path / "host",
        socket_path=tmp_path / "host.sock",
        engine_store=eng,
        launch_builder=lambda gen_dir, **kw: {"argv": [sys.executable, "-u", str(claude_script)], "env": dict(os.environ)},
        agy_launch_builder=lambda **kw: {
            "argv": [sys.executable, "-u", str(bad_neon_script)],
            "env": dict(os.environ),
            "mcp_servers": [],
        },
        agy_scope_spawner=_plain_scope_spawner,
    )

    async def scenario() -> None:
        tail_task = asyncio.create_task(channels.tail_tick(h))
        try:
            # IPC callers cannot disable auto_initialize or auto_setup!
            with pytest.raises(host_mod.SendBusy) as c_ipc:
                await h.dispatch(
                    {
                        "method": "launch",
                        "params": {
                            "cwd": str(tmp_path),
                            "model": "anthropic/claude-opus-4-6",
                            "effort": "high",
                            "system_prompt": "",
                            "auto_initialize": False,
                        },
                    }
                )
            assert c_ipc.value.code == "invalid_argument"

            with pytest.raises(host_mod.SendBusy) as n_ipc:
                await h.dispatch(
                    {
                        "method": "antigravity",
                        "params": {
                            "operation": "launch",
                            "cwd": str(tmp_path),
                            "model": "antigravity/gemini-4-neon",
                            "effort": "xhigh",
                            "auto_setup": False,
                        },
                    }
                )
            assert n_ipc.value.code == "invalid_argument"

            # 1. Claude F1 X4 refusal during initialize stops child, closes failed start with before_process_ran=False,
            #    leaves ready=False & model=NULL, and propagates when await_confirmation=True.
            uid_fail = str(uuid.uuid4())
            exec_fail = f"cc-{uid_fail}"
            with pytest.raises(StateRefused) as x4_exc:
                await h.launch(
                    native_uuid=uid_fail,
                    cwd=str(tmp_path),
                    model="anthropic/claude-opus-4-6",
                    effort="high",
                    system_prompt="",
                    await_confirmation=True,
                )
            assert x4_exc.value.code == "login_account_mismatch"
            assert any(c["phase"] == "initialize" and c["session"] == exec_fail for c in x4_calls)
            fail_row = eng.read("SELECT model, pid, pid_start, boot_id, live_state, stop_act_generation FROM sessions WHERE id = ?", (exec_fail,))[0]
            assert fail_row["model"] is None
            assert (fail_row["live_state"], fail_row["stop_act_generation"]) == ("stopped", 1)  # Lifecycle §4.1.
            assert proc_mod.read_process(fail_row["pid"], fail_row["pid_start"], fail_row["boot_id"]) == "gone"
            assert not any(c.get("outcome") == "failed_start" for c in x12_calls)
            if uid_fail in h.sessions:
                await asyncio.wait_for(h.sessions[uid_fail].drained_event.wait(), timeout=5.0)

            # 2. Claude await_confirmation=True succeeds when X4 admits initialize; ordinary send is written
            #    and X4 is not called at send (one-input hold deleted whole by a5b6aa1c1, [ap:DDYLG4] rev 3).
            refuse_x4_phase["phase"] = "send"
            res_ok = await h.launch(
                cwd=str(tmp_path),
                model="anthropic/claude-opus-4-6",
                effort="high",
                system_prompt="",
                await_confirmation=True,
            )
            exec_ok = res_ok["execution_id"]
            sid_ok = res_ok["native_uuid"]
            assert res_ok["model"] == "anthropic/claude-opus-4-6"
            assert res_ok["route_supported"] is True
            sess_ok = h.sessions[sid_ok]
            assert sess_ok.ready is True

            from engine import state as engine_state

            w = {"pid": os.getpid(), "pid_start": 1, "boot_id": "boot-x4"}
            with eng.write(engine_state.start_write_modules()) as tx:
                if tx.execute("SELECT 1 FROM sessions WHERE id = 'ses_x4_s'").fetchone() is None:
                    session_writers.start(
                        tx,
                        core_row={
                            "id": "ses_x4_s",
                            "engine": "opencode",
                            "program": None,
                            "socket": None,
                            "parent": None,
                            "role": "worker",
                            "model": None,
                            "requested_model": "gpt-6",
                            "generation": None,
                            "pid": None,
                            "pid_start": None,
                            "boot_id": None,
                            "binding_sha256": None,
                            "spool": None,
                            "read_offset": None,
                            "seat": None,
                            "holds_seat": 0,
                            "covered_seq": 0,
                            "program_kind": "freestanding",
                            "run_dir": None,
                            "close_on_done": 0,
                        },
                    )
                msg, _ = messages.insert_message(
                    tx, key="k-x4-send", kind="steer", sender="ses_x4_s", to=exec_ok, body="hi", delivery="steer"
                )
                tx.execute(
                    "UPDATE messages SET state='passing', passed_to=?, native_id='nid-x4', generation=1, "
                    "marked_at=?, claim_pid=?, claim_start=?, claim_boot=?, claims=1 WHERE id=?",
                    (exec_ok, time.time(), w["pid"], w["pid_start"], w["boot_id"], msg["id"]),
                )
            send_ans = await sess_ok.send(
                generation=1, message_id=int(msg["id"]), native_id="nid-x4", witness=w, text="hi", delivery="steer"
            )
            assert send_ans["status"] == "written"
            assert [c["phase"] for c in x4_calls if c["session"] == exec_ok] == ["initialize"]

            # 3. Neon synchronous setup_acp failure stops child, calls close_failed_start(before_process_ran=False)
            #    under close_write_modules() (zero X12 failed_start), leaves model=NULL & setup_complete=False, and raises!
            x12_calls.clear()
            n_uid = str(uuid.uuid4())
            n_exec = f"agy-{n_uid}"
            with pytest.raises(RuntimeError, match="injected_acp_failure"):
                await h.antigravity.launch(
                    native_uuid=n_uid,
                    cwd=str(tmp_path),
                    model="antigravity/gemini-4-neon",
                    effort="xhigh",
                    system_prompt="neon fail",
                )
            n_row = eng.read("SELECT model, pid, pid_start, boot_id, live_state, stop_act_generation FROM sessions WHERE id = ?", (n_exec,))[0]
            assert n_row["model"] is None
            assert (n_row["live_state"], n_row["stop_act_generation"]) == ("stopped", 1)  # Lifecycle §4.1.
            assert proc_mod.read_process(n_row["pid"], n_row["pid_start"], n_row["boot_id"]) == "gone"
            assert not any(c.get("outcome") == "failed_start" for c in x12_calls)
            if n_uid in h.antigravity.sessions:
                assert h.antigravity.sessions[n_uid].setup_complete is False
                await asyncio.wait_for(h.antigravity.sessions[n_uid].drained_event.wait(), timeout=5.0)

            await h.stop_session(exec_ok, 1, stop_grace_s=1.0, kill_grace_s=1.0)
            await asyncio.wait_for(sess_ok.drained_event.wait(), timeout=5.0)
        finally:
            tail_task.cancel()
            await asyncio.gather(tail_task, return_exceptions=True)

    try:
        asyncio.run(scenario())
    finally:
        h.close_stores()
        eng.close()


def test_u1_pre_exec_vs_post_spawn_close_failed_start_and_drain_x12(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    x12_events: list[dict[str, Any]] = []

    def _x12(tx: Any, **kw: Any) -> None:
        x12_events.append(
            {
                "phase": kw.get("phase"),
                "outcome": kw.get("outcome"),
                "session": kw.get("session"),
                "generation": kw.get("generation"),
            }
        )

    _bind_fillers(tmp_path, monkeypatch, name="_f1f2_u1", x12=_x12, x12_modules=["purge"])
    eng = _open_engine(tmp_path)

    async def scenario() -> None:
        # Case 1 (pre-exec): Claude launch_builder raises -> before_process_ran=True -> X12(failed_start) + drained_generation=1!
        h_build = host_mod.Host(
            root=tmp_path / "h1",
            socket_path=tmp_path / "h1.sock",
            engine_store=eng,
            launch_builder=lambda *a, **kw: (_ for _ in ()).throw(RuntimeError("build_boom")),
        )
        try:
            uid1 = str(uuid.uuid4())
            with pytest.raises(RuntimeError, match="build_boom"):
                await h_build.launch(
                    native_uuid=uid1,
                    cwd=str(tmp_path),
                    model="anthropic/claude-opus-4-6",
                    effort="high",
                    system_prompt="",
                    auto_initialize=False,
                )
            row1 = eng.read("SELECT live_state, stop_act_generation, drained_generation FROM sessions WHERE id = ?", (f"cc-{uid1}",))[0]
            assert (row1["live_state"], row1["stop_act_generation"]) == ("stopped", 1)  # Lifecycle §4.1.
            assert any(
                e["phase"] == "outcome" and e["outcome"] == "failed_start" and e["session"] == f"cc-{uid1}"
                for e in x12_events
            )
        finally:
            h_build.close_stores()

        # Case 2 (pre-exec): Claude Popen raises FileNotFoundError -> before_process_ran=True -> X12(failed_start)!
        x12_events.clear()
        h_popen = host_mod.Host(
            root=tmp_path / "h2",
            socket_path=tmp_path / "h2.sock",
            engine_store=eng,
            launch_builder=lambda gen_dir, **kw: {"argv": [str(tmp_path / "definitely-missing-binary")], "env": dict(os.environ)},
        )
        try:
            uid2 = str(uuid.uuid4())
            with pytest.raises(FileNotFoundError):
                await h_popen.launch(
                    native_uuid=uid2,
                    cwd=str(tmp_path),
                    model="anthropic/claude-opus-4-6",
                    effort="high",
                    system_prompt="",
                    auto_initialize=False,
                )
            row2 = eng.read("SELECT live_state, stop_act_generation, drained_generation FROM sessions WHERE id = ?", (f"cc-{uid2}",))[0]
            assert (row2["live_state"], row2["stop_act_generation"]) == ("stopped", 1)  # Lifecycle §4.1.
            assert any(
                e["phase"] == "outcome" and e["outcome"] == "failed_start" and e["session"] == f"cc-{uid2}"
                for e in x12_events
            )
        finally:
            h_popen.close_stores()

        # Case 3 (post-spawn): capture_witness raises AFTER Popen -> before_process_ran=False -> ZERO X12(failed_start)!
        x12_events.clear()
        spawned_pids: list[int] = []
        orig_capture = channels.capture_witness

        def boom_capture(pid: int, **kw: Any):
            spawned_pids.append(pid)
            raise RuntimeError("witness_boom_after_popen")

        monkeypatch.setattr(channels, "capture_witness", boom_capture)
        h_post = host_mod.Host(
            root=tmp_path / "h3",
            socket_path=tmp_path / "h3.sock",
            engine_store=eng,
            launch_builder=lambda gen_dir, **kw: {"argv": [sys.executable, "-c", "import time; time.sleep(30)"], "env": dict(os.environ)},
        )
        try:
            uid3 = str(uuid.uuid4())
            with pytest.raises(RuntimeError, match="witness_boom_after_popen"):
                await h_post.launch(
                    native_uuid=uid3,
                    cwd=str(tmp_path),
                    model="anthropic/claude-opus-4-6",
                    effort="high",
                    system_prompt="",
                    auto_initialize=False,
                )
            row3 = eng.read("SELECT live_state, stop_act_generation, drained_generation FROM sessions WHERE id = ?", (f"cc-{uid3}",))[0]
            assert (row3["live_state"], row3["stop_act_generation"]) == ("stopped", 1)  # Lifecycle §4.1.
            assert row3["drained_generation"] is None
            assert not any(e["outcome"] == "failed_start" and e["session"] == f"cc-{uid3}" for e in x12_events)
        finally:
            monkeypatch.setattr(channels, "capture_witness", orig_capture)
            for pid in spawned_pids:
                try:
                    os.kill(pid, 9)
                    os.waitpid(pid, 0)
                except OSError:
                    pass
            h_post.close_stores()

        # Case 4 (Neon pre-exec vs uncertain): spawn_in_transient_scope(use_exec_gate=True) failing busctl sets
        # before_process_ran=True -> X12(failed_start); use_exec_gate=False sets False -> zero X12(failed_start)!
        def failing_busctl(argv, **kw):
            return subprocess.CompletedProcess(argv, 1, stdout="", stderr="AccessDenied")

        for use_gate in (True, False):
            x12_events.clear()

            def gated_spawner(argv, *, scope_unit, cwd, env, stdin, stdout, stderr, pass_fds=(), _gate=use_gate):
                return antigravity.spawn_in_transient_scope(
                    argv,
                    scope_unit=scope_unit,
                    cwd=cwd,
                    env=env,
                    stdin=stdin,
                    stdout=stdout,
                    stderr=stderr,
                    pass_fds=pass_fds,
                    busctl_runner=failing_busctl,
                    use_exec_gate=_gate,
                )

            h_n = host_mod.Host(
                root=tmp_path / f"hn_{use_gate}",
                socket_path=tmp_path / f"hn_{use_gate}.sock",
                engine_store=eng,
                agy_launch_builder=lambda **kw: {
                    "argv": [sys.executable, "-c", "import time; time.sleep(30)"],
                    "env": dict(os.environ),
                    "mcp_servers": [],
                },
                agy_scope_spawner=gated_spawner,
            )
            try:
                nuid = str(uuid.uuid4())
                with pytest.raises(RuntimeError, match="StartTransientUnit failed"):
                    await h_n.antigravity.launch(
                        native_uuid=nuid,
                        cwd=str(tmp_path),
                        model="antigravity/gemini-4-neon",
                        effort="xhigh",
                        auto_setup=False,
                    )
                nrow = eng.read("SELECT live_state, stop_act_generation, drained_generation FROM sessions WHERE id = ?", (f"agy-{nuid}",))[0]
                assert (nrow["live_state"], nrow["stop_act_generation"]) == ("stopped", 1)  # Lifecycle §4.1.
                if use_gate:
                    assert any(
                        e["phase"] == "outcome" and e["outcome"] == "failed_start" and e["session"] == f"agy-{nuid}"
                        for e in x12_events
                    )
                else:
                    assert not any(e["outcome"] == "failed_start" and e["session"] == f"agy-{nuid}" for e in x12_events)
            finally:
                h_n.close_stores()

        # Case 5 (drain X12): Claude & Neon normal exits invoke X12(outcome='drained') under drain_write_modules()!
        x12_events.clear()
        h_dr = host_mod.Host(
            root=tmp_path / "h_dr",
            socket_path=tmp_path / "h_dr.sock",
            engine_store=eng,
            launch_builder=lambda gen_dir, **kw: {"argv": [sys.executable, "-c", "import time; time.sleep(30)"], "env": dict(os.environ)},
            agy_launch_builder=lambda **kw: {
                "argv": [sys.executable, "-c", "import time; time.sleep(30)"],
                "env": dict(os.environ),
                "mcp_servers": [],
            },
            agy_scope_spawner=_plain_scope_spawner,
        )
        try:
            c_res = await h_dr.launch(
                cwd=str(tmp_path),
                model="anthropic/claude-opus-4-6",
                effort="high",
                system_prompt="",
                auto_initialize=False,
            )
            await _stop_claude_and_drain(h_dr, c_res["execution_id"], c_res["native_uuid"], 1)
            assert any(e["outcome"] == "drained" and e["session"] == c_res["execution_id"] for e in x12_events)

            n_res = await h_dr.antigravity.launch(
                cwd=str(tmp_path),
                model="antigravity/gemini-4-neon",
                effort="xhigh",
                auto_setup=False,
            )
            n_exec = n_res["execution_id"]
            await _close_neon_and_drain(h_dr, n_exec, n_exec[4:], 1)
            assert any(e["outcome"] == "drained" and e["session"] == n_exec for e in x12_events)
        finally:
            h_dr.close_stores()

    try:
        asyncio.run(scenario())
    finally:
        eng.close()
