"""Unit 3 H4 checkpoint C2b tests: O1 kernel SO_PEERPIDFD (option 77) launch peer attestation.

Proves Host.connection, Host.dispatch, Host.launch, Runtime.dispatch, and Runtime.launch over
real AF_UNIX socketpairs with kernel SO_PEERPIDFD attestation and strictly private tmp_path stores.
"""
from __future__ import annotations

import asyncio
import inspect
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import types
from typing import Any
import uuid

import pytest

_SCRIPTS = str(Path(__file__).resolve().parent)
if _SCRIPTS not in sys.path:
    sys.path.insert(0, _SCRIPTS)

from claude_headless import accounts, antigravity, channels, host as host_mod, wire
from engine import identity
from engine.identity import INIT_CGROUP_NS
from engine.login import schema as login_schema
from engine.state import schema as state_schema, sessions as session_writers
from engine.store import Store as EngineStore


_C2B_EMAIL = "c2b@example.invalid"
_C2B_ID = accounts.email_identity(_C2B_EMAIL)
_C2B_SCOPE = "acct-uuid-c2b/org-uuid-c2b"


def _c2b_auth_reader(_config_dir: str | None) -> dict[str, Any]:
    return {
        "loggedIn": True,
        "authMethod": "claude.ai",
        "apiProvider": "firstParty",
        "email": _C2B_EMAIL,
        "accountId": "acct-uuid-c2b",
        "subscriptionType": "max",
        "loginExpiresAt": None,
    }


def _c2b_bound_usage_reader(_config_dir: str | None) -> dict[str, Any]:
    return {
        "ok": True,
        "auth_refused": False,
        "profile_ok": True,
        "usage_ok": True,
        "scope": _C2B_SCOPE,
        "profile_email": _C2B_EMAIL,
        "profile_identity": _C2B_ID,
        "usage": {"seven_day": {"utilization": 0.12}, "five_hour": {"utilization": 0.05}},
        "profile_error": None,
        "usage_error": None,
    }


def _open_engine(tmp_path: Path) -> EngineStore:
    store = EngineStore.open(tmp_path / "engine.sqlite3", create=True)
    state_schema.ensure(store)
    login_schema.ensure(store)
    with store.write("login") as tx:
        tx.execute(
            "INSERT OR REPLACE INTO login_selection "
            "(engine, label, config_dir, identity, scope, version, selected_at, selected_by) "
            "VALUES ('claude', 'c2b-login', 'default', ?, ?, 1, '2026-12-16T00:00:00Z', 'cc-test-seed')",
            (_C2B_ID, _C2B_SCOPE),
        )
    from engine.neon_gate import schema as neon_gate_schema

    neon_gate_schema.ensure(store)
    with store.write("neon_gate") as tx:
        tx.execute(
            "INSERT INTO neon_gate (id, state, set_at, set_by, version) "
            "VALUES (1, 'open', '2026-12-15T00:00:00Z', 'cc-test-seed', 1)"
        )
    return store


def _fake_claude_script(tmp_path: Path, *, applied_model: str = "claude-opus-4-6") -> Path:
    script = tmp_path / "fake_claude_c2b.py"
    script.write_text(
        "import json, sys\n"
        f"MODEL = {applied_model!r}\n"
        "for line in sys.stdin:\n"
        "    line = line.strip()\n"
        "    if not line:\n"
        "        continue\n"
        "    msg = json.loads(line)\n"
        "    if msg.get('type') == 'control_request':\n"
        "        rid = msg['request_id']\n"
        "        sub = msg['request']['subtype']\n"
        "        if sub == 'initialize':\n"
        "            print(json.dumps({'type':'control_response','response':{'subtype':'success','request_id':rid,'response':{}}}), flush=True)\n"
        "        elif sub == 'get_settings':\n"
        "            body = {'applied':{'model':MODEL,'effort':'high'},'errors':[],'withheld':False,'apiProvider':'firstParty'}\n"
        "            print(json.dumps({'type':'control_response','response':{'subtype':'success','request_id':rid,'response':body}}), flush=True)\n",
        encoding="utf-8",
    )
    return script


def _fake_neon_script(tmp_path: Path, *, model: str = "gemini-4-neon", effort: str = "xhigh") -> Path:
    script = tmp_path / "fake_neon_c2b.py"
    script.write_text(
        "import json, sys\n"
        f"MODEL = {model!r}\n"
        f"EFFORT = {effort!r}\n"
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
        "    elif m == 'session/new':\n"
        "        print(json.dumps({'jsonrpc':'2.0','id':rid,'result':{'sessionId':'conv-c2b-1','configOptions':opts}}), flush=True)\n"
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


def _bind_ownership(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    *,
    name: str,
    events: list[tuple[str, dict[str, Any]]] | None = None,
) -> Path:
    recorded = events if events is not None else []
    mod = types.ModuleType(name)

    def _x1(tx: Any, *, phase: str, mode: str, caller: str | None = None, **kw: Any) -> None:
        recorded.append(
            (
                f"X1:{phase}",
                {"mode": mode, "caller": caller, "session": kw.get("session"), "engine": kw.get("engine")},
            )
        )

    mod.make_f1 = lambda ctx: {"X1": _x1}
    monkeypatch.setitem(sys.modules, name, mod)
    cfg = tmp_path / f"{name}.toml"
    cfg.write_text(
        "message_key_families = []\n\n"
        f'[[extension_fillers]]\npiece = "F1"\nfactory = "{name}:make_f1"\ninterfaces = ["X1"]\nstore_modules = []\n\n'
        '[[non_session_actors]]\nid = "job:oc-standing-recover"\nkind = "job"\n'
        'unit = "oc-standing-recover.service"\nacts = ["own_failure", "notice", "standing_recover", "close"]\n\n'
        '[[non_session_actors]]\nid = "job:oc-optimizer"\nkind = "job"\n'
        'unit = "oc-optimizer.service"\nacts = ["own_failure", "notice", "scheduled_start", "close"]\n\n'
        '[[non_session_actors]]\nid = "job:oc-engine-daily"\nkind = "job"\n'
        'unit = "oc-engine-daily.service"\nacts = ["own_failure", "scheduled_start", "close"]\n\n'
        '[[non_session_actors]]\nid = "job:oc-payload-proxy"\nkind = "job"\n'
        'unit = "oc-payload-proxy.service"\nacts = []\n\n'
        '[[non_session_actors]]\nid = "job:oc-session-recover"\nkind = "job"\n'
        'unit = "oc-session-recover.service"\nacts = ["own_failure", "notice", "session_recover"]\n\n'
        '[[non_session_actors]]\nid = "app:oc-manager-app"\nkind = "app"\n'
        'unit = "oc-manager-app.service"\nacts = ["own_failure", "new_manager"]\n',
        encoding="utf-8",
    )
    monkeypatch.setattr(identity, "DEFAULT_OWNERSHIP_CONFIG", cfg)
    return cfg


def _configure_attested_proc(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    *,
    unit: str,
    cgroup_line: str | None = None,
    environ_bytes: bytes = b"PATH=/usr/bin\x00HOME=/tmp\x00",
    subdir: str = "attested_proc",
) -> Path:
    """Point identity._PROC_ROOT at a private proc whose self/fdinfo delegates to the real kernel pidfd."""
    fake_proc = tmp_path / subdir
    self_dir = fake_proc / "self"
    self_dir.mkdir(parents=True, exist_ok=True)
    fdinfo_link = self_dir / "fdinfo"
    if fdinfo_link.exists() or fdinfo_link.is_symlink():
        fdinfo_link.unlink()
    fdinfo_link.symlink_to("/proc/self/fdinfo")

    pid_dir = fake_proc / str(os.getpid())
    ns_dir = pid_dir / "ns"
    ns_dir.mkdir(parents=True, exist_ok=True)
    ns_link = ns_dir / "cgroup"
    if ns_link.exists() or ns_link.is_symlink():
        ns_link.unlink()
    ns_link.symlink_to(INIT_CGROUP_NS)
    line = cgroup_line if cgroup_line is not None else f"0::/system.slice/{unit}\n"
    (pid_dir / "cgroup").write_text(line, encoding="utf-8")
    (pid_dir / "environ").write_bytes(environ_bytes)
    monkeypatch.setattr(identity, "_PROC_ROOT", fake_proc)
    return fake_proc


async def _rpc_over_socketpair(
    host: host_mod.Host,
    packet: dict[str, Any],
    *,
    verify_kernel_pidfd: bool = False,
) -> dict[str, Any]:
    """Drive Host.connection over a real AF_UNIX socketpair (real kernel SO_PEERPIDFD option 77)."""
    cli_sock, srv_sock = socket.socketpair(socket.AF_UNIX, socket.SOCK_STREAM)
    if verify_kernel_pidfd:
        raw_fd = srv_sock.getsockopt(socket.SOL_SOCKET, 77)
        try:
            assert isinstance(raw_fd, int) and raw_fd >= 0
            fdinfo_text = Path(f"/proc/self/fdinfo/{raw_fd}").read_text(encoding="utf-8")
            assert f"Pid:\t{os.getpid()}" in fdinfo_text
        finally:
            os.close(raw_fd)

    srv_reader, srv_writer = await asyncio.open_connection(sock=srv_sock)
    cli_reader, cli_writer = await asyncio.open_connection(sock=cli_sock)
    conn_task = asyncio.create_task(host.connection(srv_reader, srv_writer))
    try:
        await wire.write_packet(cli_writer, packet)
        response = await wire.read_packet(cli_reader)
    finally:
        cli_writer.close()
        try:
            await cli_writer.wait_closed()
        except ConnectionError:
            pass
        await conn_task
    return response


def test_claude_launch_attested_job_start_over_socketpair(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Claude launch(attested_job_start=True) attests peer via SO_PEERPIDFD(77) for standing_recover and scheduled_start."""
    events: list[tuple[str, dict[str, Any]]] = []
    _bind_ownership(tmp_path, monkeypatch, name="_c2b_claude_ok", events=events)
    eng = _open_engine(tmp_path)
    script = _fake_claude_script(tmp_path)
    h = host_mod.Host(
        root=tmp_path / "host",
        socket_path=tmp_path / "h.sock",
        engine_store=eng,
        auth_reader=_c2b_auth_reader,
        bound_usage_reader=_c2b_bound_usage_reader,
        launch_builder=lambda gen_dir, **kw: {
            "argv": [sys.executable, "-u", str(script)],
            "env": dict(os.environ),
        },
    )

    async def scenario() -> None:
        tail_task = asyncio.create_task(channels.tail_tick(h))
        try:
            for idx, (unit, expected_actor) in enumerate(
                [
                    ("oc-standing-recover.service", "job:oc-standing-recover"),
                    ("oc-optimizer.service", "job:oc-optimizer"),
                ]
            ):
                _configure_attested_proc(tmp_path, monkeypatch, unit=unit, subdir=f"proc_c_{idx}")
                events.clear()
                uid = str(uuid.uuid4())
                resp = await _rpc_over_socketpair(
                    h,
                    {
                        "method": "launch",
                        "params": {
                            "native_uuid": uid,
                            "cwd": str(tmp_path),
                            "model": "anthropic/claude-opus-4-6",
                            "effort": "high",
                            "system_prompt": "attested claude prompt",
                            "attested_job_start": True,
                        },
                    },
                    verify_kernel_pidfd=(idx == 0),
                )
                assert resp["ok"] is True, resp
                exec_id = resp["result"]["execution_id"]
                row = eng.read("SELECT started_by_job FROM sessions WHERE id = ?", (exec_id,))[0]
                assert row["started_by_job"] == expected_actor
                assert any(
                    ev == "X1:gate"
                    and payload["mode"] == "start"
                    and payload["session"] == exec_id
                    and payload["caller"] == expected_actor
                    for ev, payload in events
                )
                assert any(
                    ev == "X1:record"
                    and payload["mode"] == "start"
                    and payload["session"] == exec_id
                    and payload["caller"] == expected_actor
                    for ev, payload in events
                )
                sess = h.sessions[uid]
                await h.stop_session(exec_id, 1, stop_grace_s=1.0, kill_grace_s=1.0)
                await sess.drained_event.wait()
        finally:
            tail_task.cancel()
            await asyncio.gather(tail_task, return_exceptions=True)

    try:
        asyncio.run(scenario())
    finally:
        h.close_stores()
        eng.close()


def test_neon_launch_attested_job_start_over_socketpair(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Neon antigravity(operation='launch', attested_job_start=True) attests peer via SO_PEERPIDFD(77)."""
    events: list[tuple[str, dict[str, Any]]] = []
    _bind_ownership(tmp_path, monkeypatch, name="_c2b_neon_ok", events=events)
    eng = _open_engine(tmp_path)
    script = _fake_neon_script(tmp_path)
    h = host_mod.Host(
        root=tmp_path / "host",
        socket_path=tmp_path / "h.sock",
        engine_store=eng,
        agy_launch_builder=lambda **kw: {
            "argv": [sys.executable, "-u", str(script)],
            "env": dict(os.environ),
            "mcp_servers": [],
        },
        agy_scope_spawner=_plain_scope_spawner,
    )

    async def scenario() -> None:
        tail_task = asyncio.create_task(channels.tail_tick(h))
        try:
            for idx, (unit, expected_actor) in enumerate(
                [
                    ("oc-standing-recover.service", "job:oc-standing-recover"),
                    ("oc-engine-daily.service", "job:oc-engine-daily"),
                ]
            ):
                _configure_attested_proc(tmp_path, monkeypatch, unit=unit, subdir=f"proc_n_{idx}")
                events.clear()
                uid = str(uuid.uuid4())
                resp = await _rpc_over_socketpair(
                    h,
                    {
                        "method": "antigravity",
                        "params": {
                            "operation": "launch",
                            "native_uuid": uid,
                            "cwd": str(tmp_path),
                            "model": "antigravity/gemini-4-neon",
                            "effort": "xhigh",
                            "system_prompt": "attested neon prompt",
                            "attested_job_start": True,
                        },
                    },
                    verify_kernel_pidfd=(idx == 0),
                )
                assert resp["ok"] is True, resp
                exec_id = resp["result"]["execution_id"]
                row = eng.read("SELECT started_by_job FROM sessions WHERE id = ?", (exec_id,))[0]
                assert row["started_by_job"] == expected_actor
                assert any(
                    ev == "X1:gate"
                    and payload["mode"] == "start"
                    and payload["session"] == exec_id
                    and payload["caller"] == expected_actor
                    for ev, payload in events
                )
                assert any(
                    ev == "X1:record"
                    and payload["mode"] == "start"
                    and payload["session"] == exec_id
                    and payload["caller"] == expected_actor
                    for ev, payload in events
                )
                sess = h.antigravity.sessions[uid]
                await h.antigravity.close(execution_id=exec_id, generation=1, stop_grace_s=1.0, kill_grace_s=1.0)
                await sess.drained_event.wait()
        finally:
            tail_task.cancel()
            await asyncio.gather(tail_task, return_exceptions=True)

    try:
        asyncio.run(scenario())
    finally:
        h.close_stores()
        eng.close()


def test_attested_job_launch_refusals_before_store_or_spawn(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Unattested peer, P1 session env, app unit, or unlisted act refuses before any store or spawn touch."""
    events: list[tuple[str, dict[str, Any]]] = []
    _bind_ownership(tmp_path, monkeypatch, name="_c2b_refusals", events=events)
    eng = _open_engine(tmp_path)
    spawn_calls: list[str] = []

    def claude_builder(gen_dir, **kw):
        spawn_calls.append("claude")
        return {"argv": [sys.executable, "-c", "import sys; sys.stdin.read()"], "env": dict(os.environ)}

    def neon_builder(**kw):
        spawn_calls.append("neon")
        return {
            "argv": [sys.executable, "-c", "import sys; sys.stdin.read()"],
            "env": dict(os.environ),
            "mcp_servers": [],
        }

    h = host_mod.Host(
        root=tmp_path / "host",
        socket_path=tmp_path / "h.sock",
        engine_store=eng,
        auth_reader=_c2b_auth_reader,
        bound_usage_reader=_c2b_bound_usage_reader,
        launch_builder=claude_builder,
        agy_launch_builder=neon_builder,
        agy_scope_spawner=_plain_scope_spawner,
    )

    claude_pkt = {
        "method": "launch",
        "params": {
            "cwd": str(tmp_path),
            "model": "anthropic/claude-opus-4-6",
            "effort": "high",
            "system_prompt": "refused",
            "attested_job_start": True,
        },
    }
    neon_pkt = {
        "method": "antigravity",
        "params": {
            "operation": "launch",
            "cwd": str(tmp_path),
            "model": "antigravity/gemini-4-neon",
            "effort": "xhigh",
            "system_prompt": "refused",
            "attested_job_start": True,
        },
    }

    async def scenario() -> None:
        # 1. Real /proc: test process is not in /system.slice/<listed>.service -> not_attested.
        for pkt in (claude_pkt, neon_pkt):
            resp = await _rpc_over_socketpair(h, pkt, verify_kernel_pidfd=True)
            assert resp["ok"] is False
            assert resp["code"] == "not_attested"

        # 2. P1 invariant: listed job unit carrying a session env var -> not_attested.
        _configure_attested_proc(
            tmp_path,
            monkeypatch,
            unit="oc-standing-recover.service",
            environ_bytes=b"PATH=/usr/bin\x00CC_CONTEXT_EXECUTION_ID=cc-leak\x00",
            subdir="proc_p1",
        )
        for pkt in (claude_pkt, neon_pkt):
            resp = await _rpc_over_socketpair(h, pkt)
            assert resp["ok"] is False
            assert resp["code"] == "not_attested"

        # 3. Listed app:* unit (kind == 'app' != 'job') -> not_attested.
        _configure_attested_proc(
            tmp_path,
            monkeypatch,
            unit="oc-manager-app.service",
            subdir="proc_app",
        )
        for pkt in (claude_pkt, neon_pkt):
            resp = await _rpc_over_socketpair(h, pkt)
            assert resp["ok"] is False
            assert resp["code"] == "not_attested"

        # 4. Listed job:* units lacking 'scheduled_start' and 'standing_recover' -> act_not_listed.
        for unit, subdir in (
            ("oc-payload-proxy.service", "proc_noact_proxy"),
            ("oc-session-recover.service", "proc_noact_rec"),
        ):
            _configure_attested_proc(tmp_path, monkeypatch, unit=unit, subdir=subdir)
            for pkt in (claude_pkt, neon_pkt):
                resp = await _rpc_over_socketpair(h, pkt)
                assert resp["ok"] is False
                assert resp["code"] == "act_not_listed"

        assert spawn_calls == []
        assert events == []
        assert eng.read("SELECT COUNT(*) AS n FROM sessions")[0]["n"] == 0

    try:
        asyncio.run(scenario())
    finally:
        h.close_stores()
        eng.close()


def test_ipc_attested_peer_spoofing_direct_dispatch_mutual_exclusion_and_ordinary_launch(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """IPC attested_peer is refused, direct dispatch without attestation refuses, mutual exclusion holds, ordinary launch still works."""
    events: list[tuple[str, dict[str, Any]]] = []
    _bind_ownership(tmp_path, monkeypatch, name="_c2b_guards", events=events)
    eng = _open_engine(tmp_path)
    claude_script = _fake_claude_script(tmp_path)
    neon_script = _fake_neon_script(tmp_path)
    spawn_calls: list[str] = []

    def claude_builder(gen_dir, **kw):
        spawn_calls.append("claude")
        return {"argv": [sys.executable, "-u", str(claude_script)], "env": dict(os.environ)}

    def neon_builder(**kw):
        spawn_calls.append("neon")
        return {
            "argv": [sys.executable, "-u", str(neon_script)],
            "env": dict(os.environ),
            "mcp_servers": [],
        }

    h = host_mod.Host(
        root=tmp_path / "host",
        socket_path=tmp_path / "h.sock",
        engine_store=eng,
        auth_reader=_c2b_auth_reader,
        bound_usage_reader=_c2b_bound_usage_reader,
        launch_builder=claude_builder,
        agy_launch_builder=neon_builder,
        agy_scope_spawner=_plain_scope_spawner,
    )

    async def scenario() -> None:
        tail_task = asyncio.create_task(channels.tail_tick(h))
        try:
            # 1. Spoofing attested_peer in IPC params is refused (both without and with attested_job_start=True).
            _configure_attested_proc(tmp_path, monkeypatch, unit="oc-optimizer.service", subdir="proc_spoof")
            for pkt in (
                {
                    "method": "launch",
                    "params": {
                        "cwd": str(tmp_path),
                        "model": "anthropic/claude-opus-4-6",
                        "effort": "high",
                        "system_prompt": "spoof",
                        "attested_peer": "job:oc-optimizer",
                    },
                },
                {
                    "method": "launch",
                    "params": {
                        "cwd": str(tmp_path),
                        "model": "anthropic/claude-opus-4-6",
                        "effort": "high",
                        "system_prompt": "spoof",
                        "attested_job_start": True,
                        "attested_peer": "job:oc-optimizer",
                    },
                },
                {
                    "method": "antigravity",
                    "params": {
                        "operation": "launch",
                        "cwd": str(tmp_path),
                        "model": "antigravity/gemini-4-neon",
                        "effort": "xhigh",
                        "system_prompt": "spoof",
                        "attested_peer": "job:oc-optimizer",
                    },
                },
                {
                    "method": "antigravity",
                    "params": {
                        "operation": "launch",
                        "cwd": str(tmp_path),
                        "model": "antigravity/gemini-4-neon",
                        "effort": "xhigh",
                        "system_prompt": "spoof",
                        "attested_job_start": True,
                        "attested_peer": "job:oc-optimizer",
                    },
                },
            ):
                resp = await _rpc_over_socketpair(h, pkt)
                assert resp["ok"] is False
                assert resp["code"] == "invalid_argument"

            # 2. Direct Host.dispatch / Runtime.dispatch with attested_job_start=True and no attested_peer -> not_attested.
            with pytest.raises(host_mod.SendBusy) as exc_hd:
                await h.dispatch(
                    {
                        "method": "launch",
                        "params": {
                            "cwd": str(tmp_path),
                            "model": "anthropic/claude-opus-4-6",
                            "effort": "high",
                            "system_prompt": "direct",
                            "attested_job_start": True,
                        },
                    }
                )
            assert exc_hd.value.code == "not_attested"

            with pytest.raises(host_mod.SendBusy) as exc_rd:
                await h.antigravity.dispatch(
                    operation="launch",
                    cwd=str(tmp_path),
                    model="antigravity/gemini-4-neon",
                    effort="xhigh",
                    system_prompt="direct",
                    attested_job_start=True,
                )
            assert exc_rd.value.code == "not_attested"

            # 3. C0 mutual exclusivity: attested_job_start=True with a valid caller_check or non-None parent -> invalid_argument.
            with eng.write("state") as tx:
                session_writers.start(
                    tx,
                    core_row={
                        "id": "ses_caller",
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
            resp_cc = await _rpc_over_socketpair(
                h,
                {
                    "method": "launch",
                    "params": {
                        "cwd": str(tmp_path),
                        "model": "anthropic/claude-opus-4-6",
                        "effort": "high",
                        "system_prompt": "cc",
                        "attested_job_start": True,
                        "caller_check": {
                            "caller": "ses_caller",
                            "env": {"OPENCODE_SESSION_ID": "ses_caller"},
                        },
                    },
                },
            )
            assert resp_cc["ok"] is False
            assert resp_cc["code"] == "invalid_argument"
            assert "mutually exclusive" in resp_cc.get("message", "")

            resp_parent = await _rpc_over_socketpair(
                h,
                {
                    "method": "antigravity",
                    "params": {
                        "operation": "launch",
                        "cwd": str(tmp_path),
                        "model": "antigravity/gemini-4-neon",
                        "effort": "xhigh",
                        "system_prompt": "parent",
                        "attested_job_start": True,
                        "parent": "cc-11111111-1111-1111-1111-111111111111",
                    },
                },
            )
            assert resp_parent["ok"] is False
            assert resp_parent["code"] == "invalid_argument"

            assert spawn_calls == []
            assert eng.read("SELECT COUNT(*) AS n FROM sessions WHERE id != 'ses_caller'")[0]["n"] == 0

            # 4. Ordinary launches (attested_job_start omitted or False) succeed on real unattested /proc with started_by_job NULL.
            monkeypatch.setattr(identity, "_PROC_ROOT", Path("/proc"))
            events.clear()
            uid_c = str(uuid.uuid4())
            resp_c = await _rpc_over_socketpair(
                h,
                {
                    "method": "launch",
                    "params": {
                        "native_uuid": uid_c,
                        "cwd": str(tmp_path),
                        "model": "anthropic/claude-opus-4-6",
                        "effort": "high",
                        "system_prompt": "ordinary claude",
                        "attested_job_start": False,
                    },
                },
            )
            assert resp_c["ok"] is True, resp_c
            exec_c = resp_c["result"]["execution_id"]
            assert eng.read("SELECT started_by_job FROM sessions WHERE id = ?", (exec_c,))[0]["started_by_job"] is None
            assert any(ev == "X1:gate" and payload["session"] == exec_c and payload["caller"] is None for ev, payload in events)

            uid_n = str(uuid.uuid4())
            resp_n = await _rpc_over_socketpair(
                h,
                {
                    "method": "antigravity",
                    "params": {
                        "operation": "launch",
                        "native_uuid": uid_n,
                        "cwd": str(tmp_path),
                        "model": "antigravity/gemini-4-neon",
                        "effort": "xhigh",
                        "system_prompt": "ordinary neon",
                    },
                },
            )
            assert resp_n["ok"] is True, resp_n
            exec_n = resp_n["result"]["execution_id"]
            assert eng.read("SELECT started_by_job FROM sessions WHERE id = ?", (exec_n,))[0]["started_by_job"] is None
            assert any(ev == "X1:gate" and payload["session"] == exec_n and payload["caller"] is None for ev, payload in events)

            sess_c = h.sessions[uid_c]
            sess_n = h.antigravity.sessions[uid_n]
            await h.stop_session(exec_c, 1, stop_grace_s=1.0, kill_grace_s=1.0)
            await sess_c.drained_event.wait()
            await h.antigravity.close(execution_id=exec_n, generation=1, stop_grace_s=1.0, kill_grace_s=1.0)
            await sess_n.drained_event.wait()
        finally:
            tail_task.cancel()
            await asyncio.gather(tail_task, return_exceptions=True)

    try:
        asyncio.run(scenario())
    finally:
        h.close_stores()
        eng.close()


def test_c2b_structural_peerpidfd_and_sessions_start_contract() -> None:
    """Host.connection uses attested_peer_unit (never attested_unit); Host.launch/Runtime.launch pass attested_peer to sessions.start."""
    conn_src = inspect.getsource(host_mod.Host.connection)
    assert "engine_identity.attested_peer_unit(peer)" in conn_src
    assert "attested_unit(" not in conn_src

    for fn in (host_mod.Host.launch, antigravity.Runtime.launch):
        src = inspect.getsource(fn)
        assert "attested_peer=attested_peer if attested_job_start else None" in src
        assert "attested_job_start=attested_job_start" not in src
        assert "attested_unit(" not in src
