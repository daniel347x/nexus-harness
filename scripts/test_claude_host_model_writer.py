"""Unit 3 3b (U3-P1, U3-P13) tests: Claude & Neon sessions.model CAS writers, Neon immutability, no set_model."""
from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path
import sys
import types
import uuid

import pytest

_SCRIPTS = str(Path(__file__).resolve().parent)
if _SCRIPTS not in sys.path:
    sys.path.insert(0, _SCRIPTS)

from claude_headless import accounts, antigravity, channels, host as host_mod
from claude_headless.errors import UNKNOWN_METHOD, error_code
from engine import identity
from engine.state import schema as state_schema, sessions as session_writers
from engine.store import Store as EngineStore


def _bind_f1_x1(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, name: str = "_test_u3_model_f1") -> None:
    mod = types.ModuleType(name)
    mod.make_f1 = lambda ctx: {"X1": lambda tx, **kw: None}
    monkeypatch.setitem(sys.modules, name, mod)
    cfg = tmp_path / f"{name}.toml"
    cfg.write_text(
        'message_key_families = []\n\n'
        f'[[extension_fillers]]\npiece = "F1"\nfactory = "{name}:make_f1"\ninterfaces = ["X1"]\n',
        encoding="utf-8",
    )
    monkeypatch.setattr(identity, "DEFAULT_OWNERSHIP_CONFIG", cfg)


_LOGIN_EMAIL = "modelwriter@example.invalid"
_LOGIN_ID = accounts.email_identity(_LOGIN_EMAIL)
_LOGIN_SCOPE = "acct-mw/org-mw"


def _auth_reader(_config_dir):
    return {"loggedIn": True, "authMethod": "claude.ai", "apiProvider": "firstParty",
            "email": _LOGIN_EMAIL, "accountId": "acct-mw", "subscriptionType": "max", "loginExpiresAt": None}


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
    from engine.login import schema as login_schema
    from engine.neon_gate import schema as neon_gate_schema
    from engine.purge import schema as purge_schema
    from engine.supervision import schema as supervision_schema
    purge_schema.ensure(store)
    supervision_schema.ensure(store)
    login_schema.ensure(store)
    with store.write("login") as tx:
        tx.execute(
            "INSERT OR REPLACE INTO login_selection (engine, label, config_dir, identity, scope, version, selected_at) "
            "VALUES ('claude', 'mw-login', 'default', ?, ?, 1, '2026-12-16T00:00:00Z')",
            (_LOGIN_ID, _LOGIN_SCOPE),
        )
    neon_gate_schema.ensure(store)
    with store.write("neon_gate") as tx:
        tx.execute(
            "INSERT INTO neon_gate (id, state, set_at, set_by, version) "
            "VALUES (1, 'open', '2026-12-15T00:00:00Z', 'cc-test-seed', 1)"
        )
    return store


async def _wait_until(predicate, *, timeout: float = 5.0) -> None:
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout
    while not predicate():
        if loop.time() >= deadline:
            raise AssertionError("condition timed out")
        await asyncio.sleep(0.02)


def test_generation_writes_null_before_spawn(tmp_path, monkeypatch):
    _bind_f1_x1(tmp_path, monkeypatch, "_f1_model_null")
    eng = _open_engine(tmp_path)
    seen_model_at_spawn: list[object] = []

    def builder(gen_dir, **kw):
        row = eng.read("SELECT model, requested_model, pid FROM sessions WHERE id = ?", (f"cc-{kw['native_uuid']}",))[0]
        seen_model_at_spawn.append((row["model"], row["requested_model"], row["pid"]))
        return {"argv": [sys.executable, "-c", "import time; time.sleep(30)"], "env": dict(os.environ)}

    h = host_mod.Host(
        root=tmp_path / "host",
        socket_path=tmp_path / "host.sock",
        engine_store=eng,
        launch_builder=builder,
    )

    async def scenario():
        uid = str(uuid.uuid4())
        res = await h.launch(
            native_uuid=uid,
            cwd=str(tmp_path),
            model="anthropic/claude-opus-4-6",
            effort="high",
            system_prompt="",
            auto_initialize=False,
        )
        assert seen_model_at_spawn == [(None, "anthropic/claude-opus-4-6", None)]
        row = eng.read("SELECT model, requested_model FROM sessions WHERE id = ?", (res["execution_id"],))[0]
        assert row["model"] is None
        assert row["requested_model"] == "anthropic/claude-opus-4-6"
        sess = h.sessions[uid]
        await h.stop_session(res["execution_id"], 1, stop_grace_s=1.0, kill_grace_s=1.0)
        await asyncio.wait_for(sess.drained_event.wait(), timeout=5.0)

    try:
        asyncio.run(scenario())
    finally:
        h.close_stores()
        eng.close()


def test_claude_readback_applied_model_by_cas(tmp_path, monkeypatch):
    _bind_f1_x1(tmp_path, monkeypatch, "_f1_model_cas")
    eng = _open_engine(tmp_path)
    script = tmp_path / "claude_readback.py"
    script.write_text(
        "import json, sys\n"
        "for line in sys.stdin:\n"
        "    msg = json.loads(line)\n"
        "    if msg.get('type') == 'control_request':\n"
        "        rid = msg['request_id']\n"
        "        sub = msg['request']['subtype']\n"
        "        if sub == 'initialize':\n"
        "            print(json.dumps({'type':'control_response','response':{'subtype':'success','request_id':rid,'response':{}}}), flush=True)\n"
        "        elif sub == 'get_settings':\n"
        "            body = {'applied':{'model':'claude-sonnet-4-6','effort':'high','apiProvider':'firstParty'},'errors':[],'withheld':False,'served_settings_state':'ok','sources':[{'source':'flagSettings'}]}\n"
        "            print(json.dumps({'type':'control_response','response':{'subtype':'success','request_id':rid,'response':body}}), flush=True)\n",
        encoding="utf-8",
    )
    h = host_mod.Host(
        root=tmp_path / "host",
        socket_path=tmp_path / "host.sock",
        engine_store=eng,
        launch_builder=lambda gen_dir, **kw: {"argv": [sys.executable, "-u", str(script)], "env": dict(os.environ)},
    )

    async def scenario():
        tail_task = asyncio.create_task(channels.tail_tick(h))
        try:
            uid = str(uuid.uuid4())
            res = await h.launch(
                native_uuid=uid,
                cwd=str(tmp_path),
                model="anthropic/claude-sonnet-4-6",
                effort="high",
                system_prompt="",
                auto_initialize=True,
            )
            exec_id = res["execution_id"]
            await _wait_until(
                lambda: eng.read("SELECT model FROM sessions WHERE id = ?", (exec_id,))[0]["model"]
                == "anthropic/claude-sonnet-4-6"
            )

            # Second confirm_model CAS on same generation is a no-op because model IS NOT NULL.
            with eng.write("state") as tx:
                assert session_writers.confirm_model(tx, session=exec_id, generation=1, model="anthropic/claude-other") is False
            assert eng.read("SELECT model FROM sessions WHERE id = ?", (exec_id,))[0]["model"] == "anthropic/claude-sonnet-4-6"

            sess = h.sessions[uid]
            await h.stop_session(exec_id, 1, stop_grace_s=1.0, kill_grace_s=1.0)
            await asyncio.wait_for(sess.drained_event.wait(), timeout=5.0)
        finally:
            tail_task.cancel()
            await asyncio.gather(tail_task, return_exceptions=True)

    try:
        asyncio.run(scenario())
    finally:
        h.close_stores()
        eng.close()


def test_readback_without_model_leaves_null(tmp_path, monkeypatch):
    _bind_f1_x1(tmp_path, monkeypatch, "_f1_model_absent")
    eng = _open_engine(tmp_path)
    script = tmp_path / "claude_nomodel.py"
    script.write_text(
        "import json, sys\n"
        "for line in sys.stdin:\n"
        "    msg = json.loads(line)\n"
        "    if msg.get('type') == 'control_request':\n"
        "        rid = msg['request_id']\n"
        "        sub = msg['request']['subtype']\n"
        "        if sub == 'initialize':\n"
        "            print(json.dumps({'type':'control_response','response':{'subtype':'success','request_id':rid,'response':{}}}), flush=True)\n"
        "        elif sub == 'get_settings':\n"
        "            body = {'applied':{'effort':'high','apiProvider':'firstParty'},'errors':[],'withheld':False,'served_settings_state':'ok','sources':[{'source':'flagSettings'}]}\n"
        "            print(json.dumps({'type':'control_response','response':{'subtype':'success','request_id':rid,'response':body}}), flush=True)\n",
        encoding="utf-8",
    )
    h = host_mod.Host(
        root=tmp_path / "host",
        socket_path=tmp_path / "host.sock",
        engine_store=eng,
        launch_builder=lambda gen_dir, **kw: {"argv": [sys.executable, "-u", str(script)], "env": dict(os.environ)},
    )

    async def scenario():
        tail_task = asyncio.create_task(channels.tail_tick(h))
        try:
            uid = str(uuid.uuid4())
            res = await h.launch(
                native_uuid=uid,
                cwd=str(tmp_path),
                model="anthropic/claude-opus-4-6",
                effort="high",
                system_prompt="",
                auto_initialize=True,
            )
            exec_id = res["execution_id"]
            sess = h.sessions[uid]
            await _wait_until(lambda: sess.ready and not sess.control_tasks)
            row = eng.read("SELECT model, requested_model FROM sessions WHERE id = ?", (exec_id,))[0]
            assert row["model"] is None
            assert row["requested_model"] == "anthropic/claude-opus-4-6"
            await h.stop_session(exec_id, 1, stop_grace_s=1.0, kill_grace_s=1.0)
            await asyncio.wait_for(sess.drained_event.wait(), timeout=5.0)
        finally:
            tail_task.cancel()
            await asyncio.gather(tail_task, return_exceptions=True)

    try:
        asyncio.run(scenario())
    finally:
        h.close_stores()
        eng.close()


def test_witness_mismatch_sets_null_by_cas(tmp_path, monkeypatch):
    _bind_f1_x1(tmp_path, monkeypatch, "_f1_model_mismatch")
    eng = _open_engine(tmp_path)
    script = tmp_path / "claude_mismatch.py"
    script.write_text(
        "import json, sys\n"
        "for line in sys.stdin:\n"
        "    msg = json.loads(line)\n"
        "    if msg.get('type') == 'control_request':\n"
        "        rid = msg['request_id']\n"
        "        sub = msg['request']['subtype']\n"
        "        if sub == 'initialize':\n"
        "            print(json.dumps({'type':'control_response','response':{'subtype':'success','request_id':rid,'response':{}}}), flush=True)\n"
        "        elif sub == 'get_settings':\n"
        "            body = {'applied':{'model':'claude-opus-4-6','effort':'high','apiProvider':'firstParty'},'errors':[],'withheld':False,'served_settings_state':'ok','sources':[{'source':'flagSettings'}]}\n"
        "            print(json.dumps({'type':'control_response','response':{'subtype':'success','request_id':rid,'response':body}}), flush=True)\n"
        "            # Emit a completed assistant frame claiming a different executed model.\n"
        "            print(json.dumps({'type':'assistant','message':{'model':'claude-haiku-4-5','usage':{'input_tokens':10}}}), flush=True)\n",
        encoding="utf-8",
    )
    h = host_mod.Host(
        root=tmp_path / "host",
        socket_path=tmp_path / "host.sock",
        engine_store=eng,
        launch_builder=lambda gen_dir, **kw: {"argv": [sys.executable, "-u", str(script)], "env": dict(os.environ)},
    )

    async def scenario():
        tail_task = asyncio.create_task(channels.tail_tick(h))
        try:
            uid = str(uuid.uuid4())
            res = await h.launch(
                native_uuid=uid,
                cwd=str(tmp_path),
                model="anthropic/claude-opus-4-6",
                effort="high",
                system_prompt="",
                auto_initialize=True,
            )
            exec_id = res["execution_id"]
            sess = h.sessions[uid]
            # Wait until get_settings confirmed and the subsequent mismatched assistant frame cleared sessions.model to NULL.
            await _wait_until(
                lambda: sess.ready
                and not sess.control_tasks
                and eng.read("SELECT context_tokens, model FROM sessions WHERE id = ?", (exec_id,))[0]["context_tokens"] == 10
            )
            row = eng.read("SELECT model, context_tokens FROM sessions WHERE id = ?", (exec_id,))[0]
            assert row["context_tokens"] == 10
            assert row["model"] is None
            await h.stop_session(exec_id, 1, stop_grace_s=1.0, kill_grace_s=1.0)
            await asyncio.wait_for(sess.drained_event.wait(), timeout=5.0)
        finally:
            tail_task.cancel()
            await asyncio.gather(tail_task, return_exceptions=True)

    try:
        asyncio.run(scenario())
    finally:
        h.close_stores()
        eng.close()


def test_neon_config_option_update_preserves_immutable_setup_model(tmp_path):
    eng = _open_engine(tmp_path)
    script = tmp_path / "fake_agy_model.py"
    script.write_text(
        "import json, sys\n"
        "for line in sys.stdin:\n"
        "    msg = json.loads(line)\n"
        "    rid = msg.get('id')\n"
        "    m = msg.get('method')\n"
        "    if m == 'initialize':\n"
        "        print(json.dumps({'jsonrpc':'2.0','id':rid,'result':{'agentCapabilities':{}}}), flush=True)\n"
        "    elif m == 'session/new':\n"
        "        opts = [{'id':'model','currentValue':'gemini-4-neon','options':[{'value':'gemini-4-neon'}]},\n"
        "                {'id':'thought_level','currentValue':'xhigh','options':[{'value':'xhigh'}]}]\n"
        "        print(json.dumps({'jsonrpc':'2.0','id':rid,'result':{'sessionId':'conv-1','configOptions':opts}}), flush=True)\n"
        "    elif m == 'session/set_config_option':\n"
        "        opts = [{'id':'model','currentValue':'gemini-4-neon','options':[{'value':'gemini-4-neon'}]},\n"
        "                {'id':'thought_level','currentValue':'xhigh','options':[{'value':'xhigh'}]}]\n"
        "        print(json.dumps({'jsonrpc':'2.0','id':rid,'result':{'configOptions':opts}}), flush=True)\n"
        "        if msg['params']['configId'] == 'thought_level':\n"
        "            # Later config_option_update claims a different model; MUST NOT mutate sessions.model.\n"
        "            upd = {'jsonrpc':'2.0','method':'session/update','params':{'sessionId':'conv-1','update':{\n"
        "                'sessionUpdate':'config_option_update',\n"
        "                'configOptions':[{'id':'model','currentValue':'gemini-other'}]\n"
        "            }}}\n"
        "            print(json.dumps(upd), flush=True)\n"
        "            usage = {'jsonrpc':'2.0','method':'session/update','params':{'sessionId':'conv-1','update':{\n"
        "                'sessionUpdate':'usage_update','size':1048576,'used':4200\n"
        "            }}}\n"
        "            print(json.dumps(usage), flush=True)\n",
        encoding="utf-8",
    )

    def fake_spawner(argv, *, scope_unit, cwd, env, stdin, stdout, stderr, pass_fds=()):
        import subprocess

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

    h = host_mod.Host(
        root=tmp_path / "host",
        socket_path=tmp_path / "host.sock",
        engine_store=eng,
        agy_launch_builder=lambda **kw: {"argv": [sys.executable, "-u", str(script)], "env": dict(os.environ), "mcp_servers": []},
        agy_scope_spawner=fake_spawner,
    )

    async def scenario():
        tail_task = asyncio.create_task(channels.tail_tick(h))
        try:
            uid = str(uuid.uuid4())
            res = await h.antigravity.launch(
                native_uuid=uid,
                cwd=str(tmp_path),
                model="antigravity/gemini-4-neon",
                effort="xhigh",
                auto_setup=True,
            )
            exec_id = res["execution_id"]
            # Wait until the subsequent usage_update (after config_option_update) has been projected.
            await _wait_until(lambda: eng.read("SELECT context_tokens FROM sessions WHERE id = ?", (exec_id,))[0]["context_tokens"] == 4200)
            row = eng.read("SELECT model, engine_session_id, context_tokens, context_window FROM sessions WHERE id = ?", (exec_id,))[0]
            # Immutable setup receipt preserved despite later config_option_update!
            assert row["model"] == "antigravity/gemini-4-neon"
            assert row["engine_session_id"] == "conv-1"
            assert row["context_window"] == 1048576

            await h.antigravity.close(execution_id=exec_id, generation=1, stop_grace_s=1.0, kill_grace_s=1.0)
            sess = h.antigravity.sessions.get(uid)
            if sess is not None:
                await asyncio.wait_for(sess.drained_event.wait(), timeout=5.0)
        finally:
            tail_task.cancel()
            await asyncio.gather(tail_task, return_exceptions=True)

    try:
        asyncio.run(scenario())
    finally:
        h.close_stores()
        eng.close()


def test_no_set_model_control(tmp_path):
    eng = _open_engine(tmp_path)
    h = host_mod.Host(
        root=tmp_path / "host",
        socket_path=tmp_path / "host.sock",
        engine_store=eng,
    )

    async def scenario():
        assert "set_model" not in host_mod.IMPLEMENTED_VERBS
        assert "set_model" not in host_mod.CONTROL_VERBS
        assert "set_model" not in h.health()["implemented"]
        with pytest.raises(ValueError) as exc_info:
            await h.dispatch({"method": "set_model", "params": {"execution_id": "cc-1", "generation": 1, "model": "opus"}})
        assert error_code(exc_info.value) == UNKNOWN_METHOD

    try:
        asyncio.run(scenario())
    finally:
        h.close_stores()
        eng.close()
