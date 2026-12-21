"""Item 1 (Lane A) P1 proofs: cold-stopped deaf generations reported/recovered and CLI --replace-live.

P1a drives real EngineStore/Host/NativeSession/Native child processes, FIFOs, room and recovery seams
through two cold stops, standing seats, owed and due mail, healthy live refusal, and startup-versus-live
reporting. P1b drives oc_seat.main through the actual resume parser (--replace-live) against a real host
socket with valid caller authority, generation advance, old PID drain, and no-flag frontend_alive refusal.
"""
from __future__ import annotations

import asyncio
import hashlib
import io
import json
import os
from pathlib import Path
import signal
import sys
import types
import uuid
from typing import Any

import pytest

_SCRIPTS = str(Path(__file__).resolve().parent)
if _SCRIPTS not in sys.path:
    sys.path.insert(0, _SCRIPTS)

import _test_u3_host_fixture
import oc_backend
import oc_seat
import oc_session_recover
from claude_headless import accounts, adoption, antigravity, channels, host as host_mod
from engine import identity
from engine.identity import INIT_CGROUP_NS
from engine.room import Room
from engine.state import process as proc_mod, sessions as session_writers
from engine.store import Store as EngineStore


_CLAUDE_CHILD = r'''
import json, sys
model = sys.argv[1] if len(sys.argv) > 1 else "claude-opus-4-6"
for line in sys.stdin:
    try:
        msg = json.loads(line)
    except Exception:
        continue
    if not isinstance(msg, dict) or msg.get("type") != "control_request":
        continue
    rid = msg.get("request_id")
    sub = (msg.get("request") or {}).get("subtype")
    if sub == "get_settings":
        body = {
            "applied": {"model": model, "effort": "high", "apiProvider": "firstParty"},
            "errors": [],
            "withheld": False,
            "served_settings_state": "ineligible",
            "sources": [{"source": "flagSettings"}],
        }
    else:
        body = {}
    print(
        json.dumps(
            {
                "type": "control_response",
                "response": {"subtype": "success", "request_id": rid, "response": body},
            }
        ),
        flush=True,
    )
'''


_NEON_CHILD = r'''
import json, pathlib, signal, sys

cg_events = pathlib.Path(sys.argv[1]) if len(sys.argv) > 1 else None
sid = sys.argv[2] if len(sys.argv) > 2 else "neon-session"
state = {"model": "gemini-4-neon", "thought_level": "xhigh"}


def config_options():
    return [
        {"id": "model", "currentValue": state["model"], "options": [{"value": state["model"]}]},
        {"id": "thought_level", "currentValue": state["thought_level"], "options": [{"value": state["thought_level"]}]},
    ]


def on_term(signum, frame):
    if cg_events is not None and cg_events.exists():
        cg_events.write_text("populated 0\nfrozen 0\n", encoding="utf-8")
    sys.exit(0)


signal.signal(signal.SIGTERM, on_term)

for line in sys.stdin:
    try:
        msg = json.loads(line)
    except Exception:
        continue
    if not isinstance(msg, dict):
        continue
    method = msg.get("method")
    if method is None:
        continue
    rid = msg.get("id")
    params = msg.get("params") or {}
    if method == "initialize":
        result = {"protocolVersion": 1}
    elif method in ("session/new", "session/resume", "session/fork", "session/load"):
        got = params.get("sessionId") if method != "session/new" else None
        result = {"sessionId": got or sid, "configOptions": config_options()}
    elif method == "session/set_config_option":
        cid = params.get("configId")
        val = params.get("value")
        if isinstance(cid, str) and isinstance(val, str):
            state[cid] = val
        result = {"configOptions": config_options()}
    elif method == "session/prompt":
        result = {"stopReason": "end_turn"}
    else:
        result = {}
    print(json.dumps({"jsonrpc": "2.0", "id": rid, "result": result}), flush=True)
'''


def _sha256(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def _fake_auth_reader(_config_dir: str | None) -> dict[str, Any]:
    return {
        "loggedIn": True,
        "authMethod": "claude.ai",
        "apiProvider": "firstParty",
        "email": "test@example.test",
        "accountId": "acct-uuid-test",
        "subscriptionType": "max",
        "loginExpiresAt": None,
    }


def _fake_bound_usage_reader(_config_dir: str | None, *, login_expires_at: Any) -> dict[str, Any]:
    return {
        "ok": True,
        "auth_refused": False,
        "profile_ok": True,
        "usage_ok": True,
        "scope": "acct-uuid-test/org-uuid-test",
        "profile_email": "test@example.test",
        "profile_identity": accounts.email_identity("test@example.test"),
        "usage": {"seven_day": {"utilization": 12.0}, "five_hour": {"utilization": 5.0}},
        "profile_error": None,
        "usage_error": None,
    }


def _open_engine(tmp_path: Path) -> EngineStore:
    eng = _test_u3_host_fixture.open_union_engine_store(tmp_path / "engine.sqlite3")
    cfg_dir = tmp_path / "claude-login"
    cfg_dir.mkdir(exist_ok=True)
    _test_u3_host_fixture.seed_login_selection(
        eng,
        config_dir=str(cfg_dir),
        identity_value=accounts.email_identity("test@example.test"),
        scope="acct-uuid-test/org-uuid-test",
    )
    return eng


def _bind_item1_ownership(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    *,
    x1_calls: list[dict[str, Any]] | None = None,
    x20_calls: list[dict[str, Any]] | None = None,
) -> Path:
    """Private ownership config: F1 X1 stub (Host preflight is the seam) and an F5 X1/X20 double recording calls."""
    mod_name = "_test_lane_a_item1_f1_f5"
    mod = types.ModuleType(mod_name)

    def _f1_x1(tx: Any, **kw: Any) -> None:
        return None

    def _f5_x1(tx: Any, *, phase: str, mode: str, caller: str | None = None, **kw: Any) -> None:
        if x1_calls is not None:
            x1_calls.append(
                {
                    "phase": phase,
                    "mode": mode,
                    "caller": caller,
                    "session": kw.get("session"),
                }
            )
        return None

    def _f5_x20(tx: Any, *, session: str, expected_generation: int, attested_peer: str) -> None:
        if x20_calls is not None:
            x20_calls.append(
                {
                    "session": session,
                    "expected_generation": expected_generation,
                    "attested_peer": attested_peer,
                }
            )
        raise AssertionError("X20 must not run for a non-crash deaf replacement")

    mod.make_f1 = lambda ctx: {"X1": _f1_x1}
    mod.make_f5 = lambda ctx: {"X1": _f5_x1, "X20": _f5_x20}
    monkeypatch.setitem(sys.modules, mod_name, mod)

    cfg = tmp_path / "lane_a_ownership.toml"
    cfg.write_text(
        "message_key_families = []\n\n"
        "[[extension_fillers]]\n"
        'piece = "F1"\n'
        f'factory = "{mod_name}:make_f1"\n'
        'interfaces = ["X1"]\n'
        "store_modules = []\n\n"
        "[[extension_fillers]]\n"
        'piece = "F5"\n'
        f'factory = "{mod_name}:make_f5"\n'
        'interfaces = ["X1", "X20"]\n'
        'store_modules = ["supervision"]\n\n'
        "[[non_session_actors]]\n"
        'id = "job:oc-session-recover"\n'
        'kind = "job"\n'
        'unit = "oc-session-recover.service"\n'
        'acts = ["own_failure", "notice", "session_recover", "desk_escalate"]\n',
        encoding="utf-8",
    )
    monkeypatch.setattr(identity, "DEFAULT_OWNERSHIP_CONFIG", cfg)
    return cfg


def _bind_attested_job_peer(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """SO_PEERPIDFD peer attestation sees this test process as system.slice/oc-session-recover.service."""
    fake_proc = tmp_path / "attested_proc"
    (fake_proc / "self").mkdir(parents=True)
    (fake_proc / "self" / "fdinfo").symlink_to("/proc/self/fdinfo")
    pdir = fake_proc / str(os.getpid())
    (pdir / "ns").mkdir(parents=True)
    (pdir / "ns" / "cgroup").symlink_to(INIT_CGROUP_NS)
    (pdir / "cgroup").write_text("0::/system.slice/oc-session-recover.service\n", encoding="utf-8")
    (pdir / "environ").write_bytes(b"PATH=/usr/bin\x00")
    monkeypatch.setattr(identity, "_PROC_ROOT", fake_proc)


def _write_claude_child(tmp_path: Path) -> Path:
    script = tmp_path / "claude_deaf_child.py"
    script.write_text(_CLAUDE_CHILD, encoding="utf-8")
    return script


def _claude_builder(script: Path):
    def _build(gen_dir: Path, **kw: Any) -> dict[str, Any]:
        model = kw.get("model") or "claude-opus-4-6"
        return {"argv": [sys.executable, "-u", str(script), str(model)], "env": dict(os.environ)}

    return _build


def _write_neon_child(tmp_path: Path) -> Path:
    script = tmp_path / "neon_deaf_child.py"
    script.write_text(_NEON_CHILD, encoding="utf-8")
    return script


def _fake_scope_spawner(cgroup_root: Path):
    import subprocess

    def _spawn(argv: list[str], *, scope_unit: str, cwd: str, env: dict[str, str], stdin: Any, stdout: Any, stderr: Any, pass_fds: tuple[int, ...] = ()) -> Any:
        scope_path = f"/engine-room.slice/{scope_unit}"
        scope_dir = cgroup_root / scope_path.lstrip("/")
        scope_dir.mkdir(parents=True, exist_ok=True)
        (scope_dir / "cgroup.events").write_text("populated 1\nfrozen 0\n", encoding="utf-8")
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
        return (child, scope_path)

    return _spawn


def _neon_builder(script: Path, cgroup_root: Path):
    def _build(*, execution_id: str, generation: int, run_dir: Path, host_socket: Any = None, binding: str | None = None, **kw: Any) -> dict[str, Any]:
        sid = execution_id[4:] if execution_id.startswith("agy-") else execution_id
        unit = antigravity.neon_scope_unit_name(sid, generation)
        ev_file = cgroup_root / "engine-room.slice" / unit / "cgroup.events"
        return {
            "argv": [sys.executable, "-u", str(script), str(ev_file), f"conv-{sid}"],
            "env": dict(os.environ),
            "mcp_servers": [],
        }

    return _build


def _seed_owed_message(eng: EngineStore, sid: str, key: str) -> None:
    with eng.write("state") as tx:
        tx.execute(
            'INSERT INTO messages(key, kind, sender, "to", body, wake, delivery, created_at, state, claims, passed_to, passed_seq) '
            "VALUES (?, 'steer', 'job:oc-boom', ?, 'owed work', 'now', 'steer', 100.0, 'passed', 1, ?, 1)",
            (key, sid, sid),
        )


def _seed_waiting_message(eng: EngineStore, sid: str, key: str) -> None:
    with eng.write("state") as tx:
        tx.execute(
            'INSERT INTO messages(key, kind, sender, "to", body, wake, delivery, created_at, state, claims) '
            "VALUES (?, 'steer', 'job:oc-boom', ?, 'due mail', 'now', 'steer', 100.0, 'waiting', 0)",
            (key, sid),
        )


def _seed_primary_caller(eng: EngineStore, sid: str, *, binding: str) -> None:
    with eng.write("state") as tx:
        tx.execute(
            """INSERT INTO sessions(
                   id, engine, role, model, requested_model, generation,
                   pid, pid_start, boot_id, binding_sha256, run_dir, cwd, effort,
                   seat, holds_seat, covered_seq, program_kind, close_on_done,
                   started_at, live_state, last_activity_at
               ) VALUES (
                   ?, 'claude', 'manager', 'anthropic/claude-opus-5-5', 'anthropic/claude-opus-5-5', 1,
                   NULL, NULL, NULL, ?, '/tmp/run/primary', '/tmp', 'high',
                   'role:primary', 1, 0, 'freestanding', 0,
                   100.0, 'running', 100.0
               )""",
            (sid, _sha256(binding)),
        )


async def _cold_stop(host: Any) -> None:
    """Stop the host process without a warm restart record: cancel its I/O tasks, detach, close its stores; children stay alive."""
    sessions = [*host.sessions.values(), *host.antigravity.sessions.values()]
    tasks: list[asyncio.Task[Any]] = []
    for sess in sessions:
        tasks.extend(list(getattr(sess, "tasks", ()) or ()))
        tasks.extend(list(getattr(sess, "control_tasks", ()) or ()))
    for task in tasks:
        task.cancel()
    if tasks:
        await asyncio.gather(*tasks, return_exceptions=True)
    loop = asyncio.get_running_loop()
    for sess in sessions:
        proc = getattr(sess, "process", None)
        if proc is None:
            continue
        proc.close_readers()
        if proc.pidfd is not None:
            try:
                loop.remove_reader(proc.pidfd)
            except Exception:
                pass
            try:
                os.close(proc.pidfd)
            except OSError:
                pass
            proc.pidfd = None
    host.close_stores()


async def _wait_models(eng: EngineStore, session_ids: list[str], *, generation: int, timeout: float = 5.0) -> None:
    deadline = asyncio.get_running_loop().time() + timeout
    while True:
        rows = {
            row["id"]: dict(row)
            for row in eng.read(
                f"SELECT id, generation, model FROM sessions WHERE id IN ({','.join('?' for _ in session_ids)})",
                tuple(session_ids),
            )
        }
        if all(
            isinstance(rows.get(sid), dict)
            and rows[sid]["generation"] == generation
            and isinstance(rows[sid]["model"], str)
            and bool(rows[sid]["model"])
            for sid in session_ids
        ):
            return
        if asyncio.get_running_loop().time() >= deadline:
            raise AssertionError(f"generation {generation} models not confirmed: {rows}")
        await asyncio.sleep(0.02)


def _live_entries(sessions: list[tuple[str, str]], generation: int) -> list[dict[str, Any]]:
    return sorted(
        [
            {"execution_id": sid, "generation": generation, "engine": engine}
            for sid, engine in sessions
        ],
        key=lambda item: item["execution_id"],
    )


def _seat_main(argv: list[str]) -> int:
    try:
        return oc_seat.main(argv)
    except SystemExit as exc:
        raise AssertionError(f"oc_seat.main({argv!r}) exited through SystemExit({exc.code!r})") from None


def _reap_session_pids(eng: EngineStore, session_ids: list[str]) -> None:
    for sid in session_ids:
        try:
            rows = eng.read("SELECT pid FROM sessions WHERE id = ?", (sid,))
        except Exception:
            rows = []
        if not rows:
            continue
        pid = rows[0]["pid"]
        if isinstance(pid, int) and pid > 0:
            try:
                os.kill(pid, signal.SIGKILL)
            except (ProcessLookupError, PermissionError):
                pass
            try:
                os.waitpid(pid, 0)
            except ChildProcessError:
                pass


def test_p1a_cold_stopped_deaf_generations_reported_and_replaced_without_crash_ledger(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    x1_calls: list[dict[str, Any]] = []
    x20_calls: list[dict[str, Any]] = []
    _bind_item1_ownership(tmp_path, monkeypatch, x1_calls=x1_calls, x20_calls=x20_calls)
    _bind_attested_job_peer(tmp_path, monkeypatch)
    eng = _open_engine(tmp_path)
    cgroup_root = tmp_path / "cgroup"
    (cgroup_root / "engine-room.slice").mkdir(parents=True)
    monkeypatch.setitem(antigravity.Native.__init__.__kwdefaults__, "cgroup_root", cgroup_root)
    claude_script = _write_claude_child(tmp_path)
    neon_script = _write_neon_child(tmp_path)
    claude_builder = _claude_builder(claude_script)
    neon_builder = _neon_builder(neon_script, cgroup_root)
    scope_spawner = _fake_scope_spawner(cgroup_root)
    host_root = tmp_path / "host"
    session_ids: list[str] = []

    async def scenario() -> None:
        h1 = host_mod.Host(
            root=host_root,
            socket_path=tmp_path / "h1.sock",
            engine_store=eng,
            launch_builder=claude_builder,
            agy_launch_builder=neon_builder,
            agy_scope_spawner=scope_spawner,
            auth_reader=_fake_auth_reader,
            bound_usage_reader=_fake_bound_usage_reader,
            cgroup_root=cgroup_root,
        )
        tail1 = asyncio.create_task(channels.tail_tick(h1))
        res_worker = await h1.launch(
            native_uuid=str(uuid.uuid4()),
            cwd=str(tmp_path),
            model="anthropic/claude-opus-4-6",
            effort="high",
            system_prompt="",
            role="worker",
            auto_initialize=False,
        )
        exec_worker = res_worker["execution_id"]
        with eng.write("state") as tx:
            session_writers.confirm_model(tx, session=exec_worker, generation=1, model="anthropic/claude-opus-4-6")

        res_desk = await h1.launch(
            native_uuid=str(uuid.uuid4()),
            cwd=str(tmp_path),
            model="anthropic/claude-opus-4-6",
            effort="high",
            system_prompt="",
            role="standing",
            seat="role:desk",
            auto_initialize=False,
        )
        exec_desk = res_desk["execution_id"]
        with eng.write("state") as tx:
            session_writers.confirm_model(tx, session=exec_desk, generation=1, model="anthropic/claude-opus-4-6")
            tx.execute("UPDATE sessions SET holds_seat = 1 WHERE id = ?", (exec_desk,))

        res_neon = await h1.antigravity.launch(
            native_uuid=str(uuid.uuid4()),
            cwd=str(tmp_path),
            model="antigravity/gemini-4-neon",
            effort="xhigh",
            role="standing",
            seat="role:inbox",
            auto_setup=True,
        )
        exec_neon = res_neon["execution_id"]
        with eng.write("state") as tx:
            tx.execute("UPDATE sessions SET holds_seat = 1 WHERE id = ?", (exec_neon,))
        session_ids.extend([exec_worker, exec_desk, exec_neon])
        sessions_by_id = {
            exec_worker: ("claude", res_worker["pid"], res_worker["process_witness"]),
            exec_desk: ("claude", res_desk["pid"], res_desk["process_witness"]),
            exec_neon: ("antigravity", res_neon["pid"], res_neon["process_witness"]),
        }
        engines = {sid: engine for sid, (engine, _pid, _w) in sessions_by_id.items()}

        _seed_owed_message(eng, exec_worker, "p1a-owed-worker")
        _seed_waiting_message(eng, exec_desk, "p1a-due-desk")
        _seed_waiting_message(eng, exec_neon, "p1a-due-neon")
        x1_calls.clear()
        x20_calls.clear()
        tail1.cancel()
        await asyncio.gather(tail1, return_exceptions=True)

        # Cold stop 1: h1 goes away without a warm restart record; the child processes stay alive.
        await _cold_stop(h1)

        h2 = host_mod.Host(
            root=host_root,
            socket_path=tmp_path / "h2.sock",
            engine_store=eng,
            launch_builder=claude_builder,
            agy_launch_builder=neon_builder,
            agy_scope_spawner=scope_spawner,
            auth_reader=_fake_auth_reader,
            bound_usage_reader=_fake_bound_usage_reader,
            cgroup_root=cgroup_root,
        )
        try:
            health2 = h2.health()
            warm2 = health2["warm"]
            assert "input_not_known" in warm2, f"startup warm report lacks input_not_known: {sorted(warm2)}"
            assert not (set(session_ids) & set(warm2["adopted"])), (
                f"deaf adopted streams misreported as writable adopted: {warm2}"
            )
            assert sorted(warm2["input_not_known"]) == sorted(session_ids)
            assert health2["input_not_known"] == _live_entries(
                list(engines.items()), 1
            ), f"live input_not_known missing deaf residents: {health2['input_not_known']}"

            await adoption.start(h2)
            tail2 = asyncio.create_task(channels.tail_tick(h2))
            sock2 = tmp_path / "h2.sock"
            server2 = await asyncio.start_unix_server(h2.connection, path=str(sock2))
            try:
                buf1 = io.StringIO()
                rc1, results1 = await asyncio.to_thread(
                    oc_session_recover.run_once,
                    store=eng,
                    socket_path=sock2,
                    env={},
                    out=buf1,
                )
                assert rc1 == 0, buf1.getvalue()
                assert [r["session"] for r in results1] == sorted(session_ids), (
                    f"unexpected deaf pass results: {results1}\n{buf1.getvalue()}"
                )
                assert all(r["status"] == "resumed" and r["new_generation"] == 2 for r in results1), results1

                health2_after = h2.health()
                assert health2_after["input_not_known"] == []
                assert sorted(health2_after["warm"]["input_not_known"]) == sorted(session_ids), (
                    "startup warm.input_not_known must remain the boot adoption record"
                )
                await _wait_models(eng, [exec_worker, exec_desk], generation=2)

                for sid in session_ids:
                    _engine, old_pid, old_witness = sessions_by_id[sid]
                    row = dict(eng.read("SELECT * FROM sessions WHERE id = ?", (sid,))[0])
                    assert row["generation"] == 2, row
                    assert row["drained_generation"] == 1, row
                    assert row["stop_act_generation"] is None, row
                    assert row["live_state"] == "running", row
                    assert isinstance(row["model"], str) and row["model"], row
                    assert row["pid"] is not None and row["pid"] != old_pid, row
                    assert (
                        proc_mod.read_process(
                            old_witness["pid"], old_witness["pid_start"], old_witness["boot_id"]
                        )
                        == "gone"
                    )
                assert eng.read("SELECT COUNT(*) AS n FROM recovered_generations")[0]["n"] == 0
                assert x20_calls == [], x20_calls
                record_calls = [call for call in x1_calls if call["phase"] == "record"]
                assert record_calls, "expected F5 X1 record hooks during deaf replacement"
                assert all(call["caller"] is None for call in record_calls), record_calls

                # Healthy writable live generations are refused for replace_deaf; model/effort/non-recovery rules stay.
                with pytest.raises(host_mod.SendBusy) as healthy_exc:
                    await h2.resume(
                        execution_id=exec_worker,
                        expect_generation=2,
                        recovery=True,
                        attested_peer="job:oc-session-recover",
                        replace_deaf=True,
                        auto_initialize=False,
                    )
                assert healthy_exc.value.code == "frontend_alive"
                with pytest.raises(host_mod.SendBusy) as neon_healthy_exc:
                    await h2.antigravity.resume(
                        execution_id=exec_neon,
                        expect_generation=2,
                        recovery=True,
                        attested_peer="job:oc-session-recover",
                        replace_deaf=True,
                        auto_setup=False,
                    )
                assert neon_healthy_exc.value.code == "frontend_alive"
                with pytest.raises(host_mod.SendBusy) as bad_arg_exc:
                    await h2.resume(
                        execution_id=exec_worker,
                        expect_generation=2,
                        replace_deaf=True,
                        auto_initialize=False,
                    )
                assert bad_arg_exc.value.code == "invalid_argument"
                with pytest.raises(host_mod.SendBusy) as neon_bad_arg_exc:
                    await h2.antigravity.resume(
                        execution_id=exec_neon,
                        expect_generation=2,
                        replace_deaf=True,
                        auto_setup=False,
                    )
                assert neon_bad_arg_exc.value.code == "invalid_argument"
            finally:
                server2.close()
                await server2.wait_closed()
                tail2.cancel()
                await asyncio.gather(tail2, return_exceptions=True)

            # Cold stop 2: h2 goes away without a warm restart record; g2 children stay alive.
            for sid in session_ids:
                row = dict(eng.read("SELECT pid, pid_start, boot_id FROM sessions WHERE id = ?", (sid,))[0])
                sessions_by_id[sid] = (engines[sid], row["pid"], {
                    "pid": row["pid"], "pid_start": row["pid_start"], "boot_id": row["boot_id"]
                })
            await _cold_stop(h2)
        except BaseException:
            try:
                h2.close_stores()
            except Exception:
                pass
            raise

        h3 = host_mod.Host(
            root=host_root,
            socket_path=tmp_path / "h3.sock",
            engine_store=eng,
            launch_builder=claude_builder,
            agy_launch_builder=neon_builder,
            agy_scope_spawner=scope_spawner,
            auth_reader=_fake_auth_reader,
            bound_usage_reader=_fake_bound_usage_reader,
            cgroup_root=cgroup_root,
        )
        try:
            health3 = h3.health()
            warm3 = health3["warm"]
            assert not (set(session_ids) & set(warm3["adopted"]))
            assert sorted(warm3["input_not_known"]) == sorted(session_ids)
            assert health3["input_not_known"] == _live_entries(list(engines.items()), 2)

            await adoption.start(h3)
            tail3 = asyncio.create_task(channels.tail_tick(h3))
            sock3 = tmp_path / "h3.sock"
            server3 = await asyncio.start_unix_server(h3.connection, path=str(sock3))
            try:
                buf2 = io.StringIO()
                rc2, results2 = await asyncio.to_thread(
                    oc_session_recover.run_once,
                    store=eng,
                    socket_path=sock3,
                    env={},
                    out=buf2,
                )
                assert rc2 == 0, buf2.getvalue()
                assert [r["session"] for r in results2] == sorted(session_ids), (
                    f"unexpected second-pass results: {results2}\n{buf2.getvalue()}"
                )
                assert all(r["status"] == "resumed" and r["new_generation"] == 3 for r in results2), results2
                assert h3.health()["input_not_known"] == []
                assert sorted(h3.health()["warm"]["input_not_known"]) == sorted(session_ids)
                await _wait_models(eng, [exec_worker, exec_desk], generation=3)

                for sid in session_ids:
                    _engine, old_pid, old_witness = sessions_by_id[sid]
                    row = dict(eng.read("SELECT * FROM sessions WHERE id = ?", (sid,))[0])
                    assert row["generation"] == 3, row
                    assert row["drained_generation"] == 2, row
                    assert row["stop_act_generation"] is None, row
                    assert row["live_state"] == "running", row
                    assert row["pid"] is not None and row["pid"] != old_pid, row
                    assert (
                        proc_mod.read_process(
                            old_witness["pid"], old_witness["pid_start"], old_witness["boot_id"]
                        )
                        == "gone"
                    )
                assert eng.read("SELECT COUNT(*) AS n FROM recovered_generations")[0]["n"] == 0
                assert x20_calls == [], x20_calls
            finally:
                server3.close()
                await server3.wait_closed()
                tail3.cancel()
                await asyncio.gather(tail3, return_exceptions=True)
            await _cold_stop(h3)
        except BaseException:
            try:
                h3.close_stores()
            except Exception:
                pass
            raise

    try:
        asyncio.run(scenario())
    finally:
        _reap_session_pids(eng, session_ids)
        eng.close()


def test_p1b_cli_resume_replace_live_replaces_deaf_generation_and_no_flag_refuses(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    x20_calls: list[dict[str, Any]] = []
    _bind_item1_ownership(tmp_path, monkeypatch, x20_calls=x20_calls)
    eng = _open_engine(tmp_path)
    claude_script = _write_claude_child(tmp_path)
    claude_builder = _claude_builder(claude_script)
    host_root = tmp_path / "host"
    uid = str(uuid.uuid4())
    session_ids: list[str] = []

    async def scenario() -> None:
        h1 = host_mod.Host(
            root=host_root,
            socket_path=tmp_path / "h1.sock",
            engine_store=eng,
            launch_builder=claude_builder,
            auth_reader=_fake_auth_reader,
            bound_usage_reader=_fake_bound_usage_reader,
        )
        res1 = await h1.launch(
            native_uuid=uid,
            cwd=str(tmp_path),
            model="anthropic/claude-opus-5-5",
            effort="high",
            system_prompt="",
            role="worker",
            auto_initialize=False,
        )
        exec_id = res1["execution_id"]
        session_ids.append(exec_id)
        g1_pid = res1["pid"]
        g1_witness = res1["process_witness"]
        with eng.write("state") as tx:
            session_writers.confirm_model(tx, session=exec_id, generation=1, model="anthropic/claude-opus-5-5")

        await _cold_stop(h1)

        h2 = host_mod.Host(
            root=host_root,
            socket_path=tmp_path / "h2.sock",
            engine_store=eng,
            launch_builder=claude_builder,
            auth_reader=_fake_auth_reader,
            bound_usage_reader=_fake_bound_usage_reader,
        )
        tail_task: asyncio.Task[Any] | None = None
        server: asyncio.AbstractServer | None = None
        try:
            await adoption.start(h2)
            tail_task = asyncio.create_task(channels.tail_tick(h2))
            sock = tmp_path / "h2.sock"
            server = await asyncio.start_unix_server(h2.connection, path=str(sock))
            monkeypatch.setattr(host_mod, "SOCKET_PATH", sock)
            monkeypatch.setattr(oc_backend, "host_socket", lambda: sock)
            monkeypatch.setattr(oc_seat, "_open_store_and_room", lambda *a, **kw: (eng, Room(eng), False))

            binding = "p1b-primary-binding"
            _seed_primary_caller(eng, "cc-p1b-primary", binding=binding)
            for var in identity.SESSION_ENV_VARS:
                monkeypatch.delenv(var, raising=False)
            monkeypatch.setenv("CC_CONTEXT_EXECUTION_ID", "cc-p1b-primary")
            monkeypatch.setenv("CC_CONTEXT_GENERATION", "1")
            monkeypatch.setenv("CC_CONTEXT_BINDING", binding)

            # Without --replace-live a live deaf generation still refuses frontend_alive.
            capsys.readouterr()
            rc_refused = await asyncio.to_thread(_seat_main, ["resume", exec_id, "--json"])
            refused_out = capsys.readouterr()
            assert rc_refused != 0, refused_out.out + refused_out.err
            refused_receipt = json.loads(refused_out.out.strip().splitlines()[-1])
            assert refused_receipt["outcome"] == "failed", refused_receipt
            assert refused_receipt["error"]["code"] == "frontend_alive", refused_receipt
            assert eng.read("SELECT generation FROM sessions WHERE id = ?", (exec_id,))[0]["generation"] == 1

            # Actual --replace-live parser: valid role:primary caller authority drives the real host socket.
            capsys.readouterr()
            rc = await asyncio.to_thread(_seat_main, ["resume", exec_id, "--replace-live"])
            live_out = capsys.readouterr()
            assert rc == 0, live_out.out + live_out.err

            row = dict(eng.read("SELECT * FROM sessions WHERE id = ?", (exec_id,))[0])
            assert row["generation"] == 2, row
            assert row["drained_generation"] == 1, row
            assert row["stop_act_generation"] is None, row
            assert row["pid"] is not None and row["pid"] != g1_pid, row
            assert (
                proc_mod.read_process(g1_witness["pid"], g1_witness["pid_start"], g1_witness["boot_id"])
                == "gone"
            )
            sess2 = h2.sessions[uid]
            assert sess2.generation == 2
            assert sess2.input_stream_known is True
            await _wait_models(eng, [exec_id], generation=2)
            assert h2.health()["input_not_known"] == []
            assert h2.health()["warm"]["input_not_known"] == [exec_id]  # startup record, not live state

            # No flag on the healthy writable live generation still refuses frontend_alive without advancing.
            capsys.readouterr()
            rc_refused2 = await asyncio.to_thread(_seat_main, ["resume", exec_id, "--json"])
            refused_out2 = capsys.readouterr()
            assert rc_refused2 != 0, refused_out2.out + refused_out2.err
            refused_receipt2 = json.loads(refused_out2.out.strip().splitlines()[-1])
            assert refused_receipt2["outcome"] == "failed", refused_receipt2
            assert refused_receipt2["error"]["code"] == "frontend_alive", refused_receipt2
            assert eng.read("SELECT generation FROM sessions WHERE id = ?", (exec_id,))[0]["generation"] == 2

            assert x20_calls == [], x20_calls
            server.close()
            await server.wait_closed()
            server = None
            tail_task.cancel()
            await asyncio.gather(tail_task, return_exceptions=True)
            tail_task = None
            await _cold_stop(h2)
        except BaseException:
            if server is not None:
                server.close()
                await server.wait_closed()
            if tail_task is not None:
                tail_task.cancel()
                await asyncio.gather(tail_task, return_exceptions=True)
            try:
                h2.close_stores()
            except Exception:
                pass
            raise

    try:
        asyncio.run(scenario())
    finally:
        _reap_session_pids(eng, session_ids)
        eng.close()
