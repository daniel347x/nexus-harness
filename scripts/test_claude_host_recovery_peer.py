"""Unit 3 3k (K1 / CH-R) tests: Host.connection kernel SO_PEERPIDFD (77) peer attestation for recovery resumes."""
from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import types
from typing import Any
import uuid

import pytest

_SCRIPTS = str(Path(__file__).resolve().parent)
if _SCRIPTS not in sys.path:
    sys.path.insert(0, _SCRIPTS)

import _test_u3_host_fixture
from claude_headless import accounts, antigravity, channels, client as client_mod, host as host_mod
from engine import identity
from engine.identity import INIT_CGROUP_NS
from engine.state import messages, sessions as session_writers
from engine.store import Store as EngineStore


def _fake_auth_reader(_config_dir: str | None) -> dict:
    return {
        "loggedIn": True,
        "authMethod": "claude.ai",
        "apiProvider": "firstParty",
        "email": "test@example.test",
        "subscriptionType": "max",
    }


def _fake_bound_usage_reader(_config_dir: str | None, *, login_expires_at) -> dict:
    return {
        "ok": True,
        "auth_refused": False,
        "profile_ok": True,
        "usage_ok": True,
        "scope": "acct/org",
        "usage": {"five_hour": {"utilization": 10.0}, "seven_day": {"utilization": 20.0}},
    }


def _open_engine(tmp_path: Path) -> EngineStore:
    eng = _test_u3_host_fixture.open_union_engine_store(tmp_path / "engine.sqlite3")
    cfg_dir = tmp_path / "claude-login"
    cfg_dir.mkdir(exist_ok=True)
    _test_u3_host_fixture.seed_login_selection(
        eng,
        config_dir=str(cfg_dir),
        identity_value=accounts.email_identity("test@example.test"),
    )
    return eng


def _fake_claude_script(tmp_path: Path, *, applied_model: str = "claude-opus-4-6") -> Path:
    script = tmp_path / "fake_claude_rec.py"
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
    script = tmp_path / "fake_neon_rec.py"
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
        "    if m == 'initialize':\n"
        "        print(json.dumps({'jsonrpc':'2.0','id':rid,'result':{'agentCapabilities':{}}}), flush=True)\n"
        "    elif m in ('session/new', 'session/resume', 'session/load'):\n"
        "        opts = [\n"
        "            {'id':'model','currentValue':MODEL,'options':[{'value':MODEL}]},\n"
        "            {'id':'thought_level','currentValue':EFFORT,'options':[{'value':EFFORT}]},\n"
        "        ]\n"
        "        print(json.dumps({'jsonrpc':'2.0','id':rid,'result':{'sessionId':'conv-rec-1','configOptions':opts}}), flush=True)\n"
        "    elif m == 'session/set_config_option':\n"
        "        opts = [\n"
        "            {'id':'model','currentValue':MODEL,'options':[{'value':MODEL}]},\n"
        "            {'id':'thought_level','currentValue':EFFORT,'options':[{'value':EFFORT}]},\n"
        "        ]\n"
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


def _bind_ownership_with_f1_f5(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    *,
    name: str,
    acts: list[str] | None = None,
    events: list[tuple[str, dict[str, Any]]] | None = None,
    unit: str = "oc-session-recover.service",
    actor_id: str = "job:oc-session-recover",
) -> Path:
    recorded = events if events is not None else []
    mod = types.ModuleType(name)

    def _x1(tx: Any, *, phase: str, caller: str | None = None, **kw: Any) -> None:
        recorded.append((f"X1:{phase}", {"caller": caller, "session": kw.get("session")}))

    def _x20(tx: Any, *, session: str, expected_generation: int, attested_peer: str) -> None:
        recorded.append(
            (
                "X20",
                {
                    "session": session,
                    "expected_generation": expected_generation,
                    "attested_peer": attested_peer,
                },
            )
        )

    mod.make_f1 = lambda ctx: {"X1": _x1}
    mod.make_f5 = lambda ctx: {"X20": _x20}
    monkeypatch.setitem(sys.modules, name, mod)
    eff_acts = ["own_failure", "notice", "session_recover"] if acts is None else list(acts)
    acts_toml = ", ".join(json.dumps(a) for a in eff_acts)
    cfg = tmp_path / f"{name}.toml"
    cfg.write_text(
        "message_key_families = []\n\n"
        f'[[extension_fillers]]\npiece = "F1"\nfactory = "{name}:make_f1"\ninterfaces = ["X1"]\nstore_modules = []\n\n'
        f'[[extension_fillers]]\npiece = "F5"\nfactory = "{name}:make_f5"\ninterfaces = ["X20"]\nstore_modules = []\n\n'
        '[[extension_fillers]]\npiece = "F4"\nfactory = "engine.app.fillers:build_f4_fillers"\n'
        'interfaces = ["X14"]\nstore_modules = []\n\n'
        f'[[non_session_actors]]\nid = {json.dumps(actor_id)}\nkind = "job"\nunit = {json.dumps(unit)}\nacts = [{acts_toml}]\n',
        encoding="utf-8",
    )
    monkeypatch.setattr(identity, "DEFAULT_OWNERSHIP_CONFIG", cfg)
    return cfg


def _configure_attested_proc(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    *,
    unit: str = "oc-session-recover.service",
    cgroup_line: str | None = None,
    environ_bytes: bytes = b"PATH=/usr/bin\x00HOME=/tmp\x00",
) -> Path:
    """Point identity._PROC_ROOT at a fake proc whose self/fdinfo delegates to the real kernel pidfd."""
    fake_proc = tmp_path / "attested_proc"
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


def _seed_due_work(eng: EngineStore, target_session: str, key: str = "due-work") -> None:
    with eng.write("state") as tx:
        if tx.execute("SELECT 1 FROM sessions WHERE id = 'ses_sender'").fetchone() is None:
            session_writers.start(
                tx,
                core_row={
                    "id": "ses_sender",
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
        messages.insert_message(
            tx,
            key=key,
            kind="steer",
            sender="ses_sender",
            to=target_session,
            body="continue work",
            delivery="steer",
        )


def test_recovery_resume_attests_peer_and_passes_attested_peer(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    events: list[tuple[str, dict[str, Any]]] = []
    _bind_ownership_with_f1_f5(tmp_path, monkeypatch, name="_f1f5_rec_claude", events=events)
    _configure_attested_proc(tmp_path, monkeypatch)
    eng = _open_engine(tmp_path)
    script = _fake_claude_script(tmp_path)

    with tempfile.TemporaryDirectory(prefix="oc-rec-c-") as sock_dir:
        sock_path = Path(sock_dir) / "h.sock"
        h = host_mod.Host(
            root=tmp_path / "host",
            socket_path=sock_path,
            engine_store=eng,
            auth_reader=_fake_auth_reader,
            bound_usage_reader=_fake_bound_usage_reader,
            launch_builder=lambda gen_dir, **kw: {"argv": [sys.executable, "-u", str(script)], "env": dict(os.environ)},
        )

        async def scenario() -> None:
            tail_task = asyncio.create_task(channels.tail_tick(h))
            server = await asyncio.start_unix_server(h.connection, path=str(sock_path))
            try:
                uid = str(uuid.uuid4())
                res1 = await h.launch(
                    native_uuid=uid,
                    cwd=str(tmp_path),
                    model="anthropic/claude-opus-4-6",
                    effort="high",
                    system_prompt="recovery prompt",
                    auto_initialize=False,
                )
                exec_id = res1["execution_id"]
                with eng.write("state") as tx:
                    session_writers.confirm_model(tx, session=exec_id, generation=1, model="anthropic/claude-opus-4-6")
                _seed_due_work(eng, exec_id, key="due-claude-1")

                sess1 = h.sessions[uid]
                await h.stop_session(exec_id, 1, stop_grace_s=1.0, kill_grace_s=1.0)
                await asyncio.wait_for(sess1.drained_event.wait(), timeout=5.0)

                events.clear()
                cli = client_mod.Client(sock_path)
                # Recovery resume with model/effort override must be refused before store/spawn.
                with pytest.raises(client_mod.HostError) as ov_exc:
                    await cli.acall(
                        "resume",
                        execution_id=exec_id,
                        expect_generation=1,
                        recovery=True,
                        effort="low",
                    )
                assert ov_exc.value.code == "invalid_argument"
                assert eng.read("SELECT generation FROM sessions WHERE id = ?", (exec_id,))[0]["generation"] == 1

                # Narrow 3-field recovery resume over real Unix socket with kernel SO_PEERPIDFD 77 attestation.
                res2 = await cli.acall(
                    "resume",
                    execution_id=exec_id,
                    expect_generation=1,
                    recovery=True,
                )
                assert res2["generation"] == 2
                assert any(
                    ev == "X20"
                    and payload["session"] == exec_id
                    and payload["expected_generation"] == 1
                    and payload["attested_peer"] == "job:oc-session-recover"
                    for ev, payload in events
                )
                assert any(
                    ev == "X1:gate" and payload["caller"] == "job:oc-session-recover" for ev, payload in events
                )
                assert any(
                    ev == "X1:record" and payload["caller"] == "job:oc-session-recover" for ev, payload in events
                )

                sess2 = h.sessions[uid]
                await h.stop_session(exec_id, 2, stop_grace_s=1.0, kill_grace_s=1.0)
                await asyncio.wait_for(sess2.drained_event.wait(), timeout=5.0)
            finally:
                server.close()
                await server.wait_closed()
                tail_task.cancel()
                await asyncio.gather(tail_task, return_exceptions=True)

        try:
            asyncio.run(scenario())
        finally:
            h.close_stores()
            eng.close()


def test_unattested_recovery_refused_before_store_or_spawn(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    events: list[tuple[str, dict[str, Any]]] = []
    _bind_ownership_with_f1_f5(tmp_path, monkeypatch, name="_f1f5_rec_unatt", events=events)
    eng = _open_engine(tmp_path)
    spawn_calls: list[str] = []

    def claude_builder(gen_dir, **kw):
        spawn_calls.append(f"claude:g{kw.get('generation')}")
        return {"argv": [sys.executable, "-c", "import time; time.sleep(60)"], "env": dict(os.environ)}

    def neon_builder(**kw):
        spawn_calls.append(f"neon:g{kw.get('generation')}")
        return {"argv": [sys.executable, "-c", "import time; time.sleep(60)"], "env": dict(os.environ), "mcp_servers": []}

    with tempfile.TemporaryDirectory(prefix="oc-rec-u-") as sock_dir:
        sock_path = Path(sock_dir) / "h.sock"
        h = host_mod.Host(
            root=tmp_path / "host",
            socket_path=sock_path,
            engine_store=eng,
            auth_reader=_fake_auth_reader,
            bound_usage_reader=_fake_bound_usage_reader,
            launch_builder=claude_builder,
            agy_launch_builder=neon_builder,
            agy_scope_spawner=_plain_scope_spawner,
        )

        async def scenario() -> None:
            server = await asyncio.start_unix_server(h.connection, path=str(sock_path))
            try:
                uid_c = str(uuid.uuid4())
                res_c = await h.launch(
                    native_uuid=uid_c,
                    cwd=str(tmp_path),
                    model="anthropic/claude-opus-4-6",
                    effort="high",
                    system_prompt="p",
                    auto_initialize=False,
                )
                exec_c = res_c["execution_id"]
                sess_c = h.sessions[uid_c]
                await h.stop_session(exec_c, 1, stop_grace_s=1.0, kill_grace_s=1.0)
                await asyncio.wait_for(sess_c.drained_event.wait(), timeout=5.0)
                _seed_due_work(eng, exec_c, key="due-unatt-c")

                uid_n = str(uuid.uuid4())
                res_n = await h.antigravity.launch(
                    native_uuid=uid_n,
                    cwd=str(tmp_path),
                    model="antigravity/gemini-4-neon",
                    effort="xhigh",
                    system_prompt="p",
                    auto_setup=False,
                )
                exec_n = res_n["execution_id"]
                sess_n = h.antigravity.sessions[uid_n]
                await h.antigravity.close(execution_id=exec_n, generation=1, stop_grace_s=1.0, kill_grace_s=1.0)
                await asyncio.wait_for(sess_n.drained_event.wait(), timeout=5.0)
                with eng.write("state") as tx:
                    tx.execute("UPDATE sessions SET close_requested_at = NULL, close_requested_by = NULL WHERE id = ?", (exec_n,))
                _seed_due_work(eng, exec_n, key="due-unatt-n")

                spawn_calls.clear()
                events.clear()
                cli = client_mod.Client(sock_path)

                # Real test process is NOT in /system.slice/oc-session-recover.service -> not_attested.
                with pytest.raises(client_mod.HostError) as c_exc:
                    await cli.acall("resume", execution_id=exec_c, expect_generation=1, recovery=True)
                assert c_exc.value.code == "not_attested"

                with pytest.raises(client_mod.HostError) as n_exc:
                    await cli.acall(
                        "antigravity",
                        operation="resume",
                        execution_id=exec_n,
                        expect_generation=1,
                        recovery=True,
                    )
                assert n_exc.value.code == "not_attested"

                # Spoofing attested_peer in IPC params is refused.
                with pytest.raises(client_mod.HostError) as spoof_exc:
                    await cli.acall(
                        "resume",
                        execution_id=exec_c,
                        expect_generation=1,
                        attested_peer="job:oc-session-recover",
                    )
                assert spoof_exc.value.code == "invalid_argument"

                # Peer in a listed unit whose acts omit session_recover -> act_not_listed.
                _bind_ownership_with_f1_f5(
                    tmp_path,
                    monkeypatch,
                    name="_f1f5_rec_noact",
                    acts=["own_failure", "notice"],
                    events=events,
                )
                _configure_attested_proc(tmp_path, monkeypatch)
                with pytest.raises(client_mod.HostError) as act_exc:
                    await cli.acall("resume", execution_id=exec_c, expect_generation=1, recovery=True)
                assert act_exc.value.code == "act_not_listed"

                # Zero store mutations (generation still 1) and zero spawns occurred!
                assert spawn_calls == []
                assert events == []
                assert eng.read("SELECT generation FROM sessions WHERE id = ?", (exec_c,))[0]["generation"] == 1
                assert eng.read("SELECT generation FROM sessions WHERE id = ?", (exec_n,))[0]["generation"] == 1
            finally:
                server.close()
                await server.wait_closed()

        try:
            asyncio.run(scenario())
        finally:
            h.close_stores()
            eng.close()


def test_ordinary_resume_passes_no_attested_peer(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    events: list[tuple[str, dict[str, Any]]] = []
    _bind_ownership_with_f1_f5(tmp_path, monkeypatch, name="_f1f5_rec_ord", events=events)
    eng = _open_engine(tmp_path)
    script = _fake_claude_script(tmp_path)

    with tempfile.TemporaryDirectory(prefix="oc-rec-o-") as sock_dir:
        sock_path = Path(sock_dir) / "h.sock"
        h = host_mod.Host(
            root=tmp_path / "host",
            socket_path=sock_path,
            engine_store=eng,
            auth_reader=_fake_auth_reader,
            bound_usage_reader=_fake_bound_usage_reader,
            launch_builder=lambda gen_dir, **kw: {"argv": [sys.executable, "-u", str(script)], "env": dict(os.environ)},
        )

        async def scenario() -> None:
            tail_task = asyncio.create_task(channels.tail_tick(h))
            server = await asyncio.start_unix_server(h.connection, path=str(sock_path))
            try:
                uid = str(uuid.uuid4())
                res1 = await h.launch(
                    native_uuid=uid,
                    cwd=str(tmp_path),
                    model="anthropic/claude-opus-4-6",
                    effort="high",
                    system_prompt="ord prompt",
                    auto_initialize=False,
                )
                exec_id = res1["execution_id"]
                with eng.write("state") as tx:
                    session_writers.confirm_model(tx, session=exec_id, generation=1, model="anthropic/claude-opus-4-6")
                sess1 = h.sessions[uid]
                await h.stop_session(exec_id, 1, stop_grace_s=1.0, kill_grace_s=1.0)
                await asyncio.wait_for(sess1.drained_event.wait(), timeout=5.0)

                events.clear()
                # Ordinary (non-recovery) resume on unattested socket succeeds without calling X20 and passes caller=None.
                res2 = await client_mod.Client(sock_path).acall(
                    "resume",
                    execution_id=exec_id,
                    expect_generation=1,
                )
                assert res2["generation"] == 2
                assert not any(ev == "X20" for ev, _ in events)
                assert any(ev == "X1:gate" and payload["caller"] is None for ev, payload in events)
                assert any(ev == "X1:record" and payload["caller"] is None for ev, payload in events)

                sess2 = h.sessions[uid]
                await h.stop_session(exec_id, 2, stop_grace_s=1.0, kill_grace_s=1.0)
                await asyncio.wait_for(sess2.drained_event.wait(), timeout=5.0)
            finally:
                server.close()
                await server.wait_closed()
                tail_task.cancel()
                await asyncio.gather(tail_task, return_exceptions=True)

        try:
            asyncio.run(scenario())
        finally:
            h.close_stores()
            eng.close()


def test_neon_recovery_resume_attests_and_passes_attested_peer(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    events: list[tuple[str, dict[str, Any]]] = []
    _bind_ownership_with_f1_f5(tmp_path, monkeypatch, name="_f1f5_rec_neon", events=events)
    _configure_attested_proc(tmp_path, monkeypatch)
    eng = _open_engine(tmp_path)
    script = _fake_neon_script(tmp_path)

    with tempfile.TemporaryDirectory(prefix="oc-rec-n-") as sock_dir:
        sock_path = Path(sock_dir) / "h.sock"
        h = host_mod.Host(
            root=tmp_path / "host",
            socket_path=sock_path,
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
            server = await asyncio.start_unix_server(h.connection, path=str(sock_path))
            try:
                uid = str(uuid.uuid4())
                res1 = await h.antigravity.launch(
                    native_uuid=uid,
                    cwd=str(tmp_path),
                    model="antigravity/gemini-4-neon",
                    effort="xhigh",
                    system_prompt="neon rec prompt",
                    auto_setup=True,
                )
                exec_id = res1["execution_id"]
                assert res1["model"] == "antigravity/gemini-4-neon"
                _seed_due_work(eng, exec_id, key="due-neon-1")

                sess1 = h.antigravity.sessions[uid]
                await h.antigravity.close(execution_id=exec_id, generation=1, stop_grace_s=1.0, kill_grace_s=1.0)
                await asyncio.wait_for(sess1.drained_event.wait(), timeout=5.0)
                with eng.write("state") as tx:
                    tx.execute("UPDATE sessions SET close_requested_at = NULL, close_requested_by = NULL WHERE id = ?", (exec_id,))

                events.clear()
                cli = client_mod.Client(sock_path)

                # load with recovery=True is refused invalid_argument.
                with pytest.raises(client_mod.HostError) as load_exc:
                    await cli.acall(
                        "antigravity",
                        operation="load",
                        execution_id=exec_id,
                        expect_generation=1,
                        recovery=True,
                    )
                assert load_exc.value.code == "invalid_argument"

                # Narrow 3-field Neon recovery resume over real Unix socket with SO_PEERPIDFD 77 attestation.
                res2 = await cli.acall(
                    "antigravity",
                    operation="resume",
                    execution_id=exec_id,
                    expect_generation=1,
                    recovery=True,
                )
                assert res2["generation"] == 2
                assert res2["model"] == "antigravity/gemini-4-neon"
                assert any(
                    ev == "X20"
                    and payload["session"] == exec_id
                    and payload["expected_generation"] == 1
                    and payload["attested_peer"] == "job:oc-session-recover"
                    for ev, payload in events
                )
                assert any(
                    ev == "X1:gate" and payload["caller"] == "job:oc-session-recover" for ev, payload in events
                )
                assert any(
                    ev == "X1:record" and payload["caller"] == "job:oc-session-recover" for ev, payload in events
                )

                sess2 = h.antigravity.sessions[uid]
                await h.antigravity.close(execution_id=exec_id, generation=2, stop_grace_s=1.0, kill_grace_s=1.0)
                await asyncio.wait_for(sess2.drained_event.wait(), timeout=5.0)
            finally:
                server.close()
                await server.wait_closed()
                tail_task.cancel()
                await asyncio.gather(tail_task, return_exceptions=True)

        try:
            asyncio.run(scenario())
        finally:
            h.close_stores()
            eng.close()
