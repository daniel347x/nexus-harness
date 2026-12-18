"""C1 · Neon PreToolUse delete-guard + Runtime.dispatch(operation='_hook') real-boundary tests.

Proves end-to-end on private tmp_path + Store.open(tmp_path / 'engine.sqlite3', create=True)
with real AF_UNIX host socket and real agy_hooks.py subprocess invocations (zero live stores,
zero fake sys.modules, zero sleeps):
- Verified Antigravity hooks.md PreToolUse wire schema (toolCall.id, name=='run_command',
  args.CommandLine, cwd, strict exit-0 protojson {"decision":"deny"|"allow"})
- Neon I-3 attested denial notice (delete-guard:<agy-id>:<toolCall.id>, sender==<agy-id>),
  idempotency on same toolCall.id, distinct notice on new toolCall.id, missing toolCall.id
  denying without hashing, and notice failure logging loudly without overturning denial
- Mandatory fail-closed exit-0 deny in agy_hooks.py on PreToolUse binding/transport/IPC/host
  or invalid-decision errors while keeping exit-1 on non-PreToolUse errors
- Constant-time hmac.compare_digest binding verification (including adopted sessions via
  sessions.binding_sha256), malformed run_command args fail-closed denial, strict hook-payload
  cwd enforcement (cwd_not_in_hook_payload, zero sess.cwd/row fallback), and direct declared
  delete_guard.Decision attribute reads (zero fail-open getattr probes)
- CQ-3 workspace hooks.json placement (strictly inside session_dir/workspace, zero binding,
  zero timeout; explicit external --cwd writes no hooks.json anywhere and adds no refusal)
- External verb contract preserved ('_hook' absent from ANTIGRAVITY_OPERATIONS / Host.health)
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import os
from pathlib import Path
import secrets
import sqlite3
import subprocess
import sys
import types
from typing import Any
import uuid

import pytest

_SCRIPTS = str(Path(__file__).resolve().parent)
if _SCRIPTS not in sys.path:
    sys.path.insert(0, _SCRIPTS)

import _test_u3_host_fixture
from claude_headless import antigravity, channels, delete_guard, host as host_mod
from claude_headless.errors import EXECUTION_NOT_FOUND, error_code
from engine.operations import set_delete_guard_mode
from engine.room import Room
from engine.state import process as proc_mod, sessions as session_writers
from engine.store import Store as EngineStore
import oc_delete_guard


HOOK_SCRIPT = Path(__file__).resolve().parent / "claude_headless" / "agy_hooks.py"


def _seed_delete_guard_mode(store: EngineStore, mode: str = "enforce") -> None:
    with store.write("state") as tx:
        tx.execute(
            "INSERT OR IGNORE INTO sessions ("
            "  id, engine, role, seat, holds_seat, seat_number, covered_seq, close_on_done"
            ") VALUES ('mgr-c1', 'opencode', 'manager', 'role:primary', 1, 1, 0, 0)"
        )
    set_delete_guard_mode(store, mode=mode, expected_version=0, caller="mgr-c1", env={}, now=100.0)


def _fake_scope_spawner(cgroup_root: Path):
    def _spawn(argv, *, scope_unit, cwd, env, stdin, stdout, stderr, pass_fds=()):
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


def _stub_builder(
    *,
    execution_id: str,
    generation: int,
    run_dir: Path,
    host_socket: Path,
    binding: str,
) -> dict[str, Any]:
    del execution_id, generation, run_dir, host_socket, binding
    env = dict(os.environ)
    env["AGY_SCRIPTS"] = _SCRIPTS
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    return {
        "argv": [sys.executable, "-c", "import sys; sys.stdin.read()"],
        "env": env,
        "mcp_servers": [],
    }


def _make_host(tmp_path: Path, eng: EngineStore) -> host_mod.Host:
    sock_path = tmp_path / "h.sock"
    h = host_mod.Host(
        root=tmp_path / "host-root",
        socket_path=sock_path,
        engine_store=eng,
    )
    cgroup_root = tmp_path / "cgroup"
    cgroup_root.mkdir(exist_ok=True)
    h.antigravity.builder = _stub_builder
    h.antigravity.scope_spawner = _fake_scope_spawner(cgroup_root)
    h.antigravity.cgroup_root = cgroup_root
    return h


def _terminate_sessions(h: host_mod.Host) -> None:
    for sess in list(h.antigravity.sessions.values()):
        proc = getattr(sess, "process", None)
        if proc is not None:
            try:
                proc.terminate()
            except Exception:
                pass
            child = getattr(proc, "child", None)
            if child is not None:
                try:
                    child.kill()
                except Exception:
                    pass
                try:
                    child.wait(timeout=5)
                except Exception:
                    pass
            try:
                proc.close_readers()
            except Exception:
                pass
    h.antigravity._hook_executor.shutdown(wait=True)
    if getattr(h, "host_lock", None) is not None:
        os.close(h.host_lock)
        h.host_lock = None
    h.store.db.close()


def _pretool_payload(
    *,
    tool_name: str = "run_command",
    command: Any = 'rm -rf "$HOME"',
    call_id: str | None = "toolu_neon_01",
    cwd: str | None = "/tmp",
    args_override: Any = None,
) -> dict[str, Any]:
    tool_call: dict[str, Any] = {
        "name": tool_name,
        "args": {"CommandLine": command} if args_override is None else args_override,
    }
    if call_id is not None:
        tool_call["id"] = call_id
    payload: dict[str, Any] = {
        "conversationId": "conv-neon-test",
        "workspacePaths": [cwd] if isinstance(cwd, str) else [],
        "hookEventName": "PreToolUse",
        "stepIdx": 7,
        "toolCall": tool_call,
    }
    if cwd is not None:
        payload["cwd"] = cwd
    return payload


def test_neon_pretooluse_end_to_end_via_hooks_json_and_socket_denies_and_commits_i3_notice(
    tmp_path: Path,
) -> None:
    """Real hooks.json command -> agy_hooks.py -> AF_UNIX host -> _hook -> delete_guard -> I-3 notice."""
    eng = _test_u3_host_fixture.open_union_engine_store(tmp_path / "engine.sqlite3")
    _seed_delete_guard_mode(eng, "enforce")
    h = _make_host(tmp_path, eng)

    async def _run() -> None:
        server = await asyncio.start_unix_server(h.connection, path=str(h.socket_path))
        try:
            launched = await h.antigravity.launch(
                model="antigravity/gemini-4-neon",
                effort="xhigh",
                system_prompt="neon c1 test",
                role="worker",
                auto_setup=False,
            )
            exec_id = launched["execution_id"]
            sid = exec_id[4:]
            sess = h.antigravity.sessions[sid]
            assert isinstance(sess.binding, str) and len(sess.binding) >= 32

            # Verify CQ-3 materialized .agents/hooks.json strictly inside session_dir/workspace.
            session_dir = Path(launched["run_dir"])
            hooks_path = session_dir / "workspace" / ".agents" / "hooks.json"
            assert hooks_path.is_file()
            hooks_text = hooks_path.read_text(encoding="utf-8")
            assert sess.binding not in hooks_text
            hooks_doc = json.loads(hooks_text)
            assert set(hooks_doc.keys()) == {"engine-room"}
            pre_groups = hooks_doc["engine-room"]["PreToolUse"]
            assert len(pre_groups) == 1
            assert pre_groups[0]["matcher"] == "run_command"
            assert len(pre_groups[0]["hooks"]) == 1
            handler = pre_groups[0]["hooks"][0]
            assert handler["type"] == "command"
            assert "timeout" not in handler
            hook_cmd = handler["command"]

            hook_env = {
                **os.environ,
                "AGY_CONTEXT_EXECUTION_ID": exec_id,
                "AGY_CONTEXT_GENERATION": "1",
                "AGY_CONTEXT_BINDING": sess.binding,
                "AGY_CONTEXT_HOST_SOCKET": str(h.socket_path),
                "AGY_SCRIPTS": _SCRIPTS,
                "PYTHONDONTWRITEBYTECODE": "1",
            }

            async def _invoke_hook(payload: dict[str, Any]) -> subprocess.CompletedProcess[str]:
                return await asyncio.to_thread(
                    subprocess.run,
                    ["sh", "-c", hook_cmd],
                    input=json.dumps(payload),
                    text=True,
                    capture_output=True,
                    env=hook_env,
                    cwd=str(hooks_path.parent),
                    check=False,
                )

            # 1. Dangerous run_command with toolCall.id -> exit 0 protojson deny + I-3 notice in messages.
            res1 = await _invoke_hook(_pretool_payload(call_id="toolu_neon_1", cwd=str(tmp_path)))
            assert res1.returncode == 0, res1.stderr
            out1 = json.loads(res1.stdout)
            assert set(out1.keys()) == {"decision", "reason"}
            assert out1["decision"] == "deny"
            assert "Refused by the delete guard" in out1["reason"]

            key1 = f"delete-guard:{exec_id}:toolu_neon_1"
            row1 = Room.over(eng).message_by_key(key1)
            assert row1["ok"] is True
            assert row1["data"]["kind"] == "notice"
            assert row1["data"]["to"] == "role:desk"
            assert row1["data"]["delivery"] == "queue"
            assert row1["data"]["sender"] == exec_id

            # 2. Retry with identical toolCall.id -> deny, idempotent (still 1 row).
            res1b = await _invoke_hook(_pretool_payload(call_id="toolu_neon_1", cwd=str(tmp_path)))
            assert res1b.returncode == 0
            assert json.loads(res1b.stdout)["decision"] == "deny"
            rows_after_dup = eng.read(
                "SELECT id, key, sender FROM messages WHERE key LIKE ? ORDER BY id ASC",
                (f"delete-guard:{exec_id}:%",),
            )
            assert len(rows_after_dup) == 1

            # 3. Second distinct toolCall.id -> deny, commits second distinct notice.
            res2 = await _invoke_hook(_pretool_payload(call_id="toolu_neon_2", cwd=str(tmp_path)))
            assert res2.returncode == 0
            assert json.loads(res2.stdout)["decision"] == "deny"
            rows_after_new = eng.read(
                "SELECT id, key, sender FROM messages WHERE key LIKE ? ORDER BY id ASC",
                (f"delete-guard:{exec_id}:%",),
            )
            assert {r["key"] for r in rows_after_new} == {
                f"delete-guard:{exec_id}:toolu_neon_1",
                f"delete-guard:{exec_id}:toolu_neon_2",
            }

            # 4. Missing toolCall.id -> still denies without hashing command text or writing any notice.
            before_missing = eng.read("SELECT COUNT(*) AS n FROM messages")[0]["n"]
            res_no_id = await _invoke_hook(_pretool_payload(call_id=None, cwd=str(tmp_path)))
            assert res_no_id.returncode == 0
            assert json.loads(res_no_id.stdout)["decision"] == "deny"
            assert eng.read("SELECT COUNT(*) AS n FROM messages")[0]["n"] == before_missing
            assert eng.read("SELECT COUNT(*) AS n FROM messages WHERE key LIKE 'delete-guard:%'")[0]["n"] == 2

            # 5. Non-run_command tool -> allow, zero extra notices.
            res_other = await _invoke_hook(
                _pretool_payload(tool_name="read_file", command="ignored", call_id="toolu_read_1")
            )
            assert res_other.returncode == 0
            assert json.loads(res_other.stdout) == {"decision": "allow"}
            assert eng.read("SELECT COUNT(*) AS n FROM messages")[0]["n"] == before_missing

            # 6. Safe run_command -> allow, zero extra notices.
            res_safe = await _invoke_hook(
                _pretool_payload(command="ls -la", call_id="toolu_safe_1", cwd=str(tmp_path))
            )
            assert res_safe.returncode == 0
            assert json.loads(res_safe.stdout) == {"decision": "allow"}
            assert eng.read("SELECT COUNT(*) AS n FROM messages")[0]["n"] == before_missing
        finally:
            server.close()
            await server.wait_closed()

    try:
        asyncio.run(_run())
    finally:
        _terminate_sessions(h)
        eng.close()


def test_neon_pretooluse_notice_failure_logs_and_never_overturns_denial(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """SQLite error or unavailable engine_store during denial notice never overturns PreToolUse denial."""
    eng = _test_u3_host_fixture.open_union_engine_store(tmp_path / "engine.sqlite3")
    _seed_delete_guard_mode(eng, "enforce")
    h = _make_host(tmp_path, eng)

    async def _run() -> None:
        launched = await h.antigravity.launch(
            model="antigravity/gemini-4-neon",
            effort="xhigh",
            system_prompt="neon notice failure test",
            role="worker",
            auto_setup=False,
        )
        exec_id = launched["execution_id"]
        sess = h.antigravity.sessions[exec_id[4:]]
        assert sess.binding is not None

        def _boom(*args: Any, **kwargs: Any) -> dict[str, Any]:
            raise sqlite3.OperationalError("database is locked")

        monkeypatch.setattr(oc_delete_guard, "send_denial_notice", _boom)
        with caplog.at_level("ERROR"):
            reply = await h.antigravity.dispatch(
                operation="_hook",
                execution_id=exec_id,
                generation=1,
                binding=sess.binding,
                raw=json.dumps(_pretool_payload(call_id="toolu_sql_err", cwd=str(tmp_path))),
            )
        parsed = json.loads(reply["response_text"])
        assert parsed["decision"] == "deny"
        assert "Refused by the delete guard" in parsed["reason"]
        assert any("database is locked" in rec.getMessage() for rec in caplog.records)
        assert eng.read("SELECT COUNT(*) AS n FROM messages WHERE key LIKE 'delete-guard:%'")[0]["n"] == 0

    try:
        asyncio.run(_run())
    finally:
        _terminate_sessions(h)
        eng.close()


def test_agy_hooks_main_fail_closed_on_pretooluse_errors_and_exit1_on_other_events(
    tmp_path: Path,
) -> None:
    """agy_hooks.py fails closed (exit 0 + protojson deny) on PreToolUse errors and exit 1 otherwise."""
    valid_exec = f"agy-{uuid.uuid4()}"
    valid_binding = secrets.token_urlsafe(32)
    missing_sock = str(tmp_path / "does-not-exist.sock")
    base_env = {
        **os.environ,
        "AGY_SCRIPTS": _SCRIPTS,
        "PYTHONDONTWRITEBYTECODE": "1",
    }

    # (a) Host socket unreachable on PreToolUse -> exit 0, strict protojson deny.
    res_unreach = subprocess.run(
        [sys.executable, "-B", str(HOOK_SCRIPT)],
        input=json.dumps(_pretool_payload(call_id="toolu_unreach")),
        text=True,
        capture_output=True,
        env={
            **base_env,
            "AGY_CONTEXT_EXECUTION_ID": valid_exec,
            "AGY_CONTEXT_GENERATION": "1",
            "AGY_CONTEXT_BINDING": valid_binding,
            "AGY_CONTEXT_HOST_SOCKET": missing_sock,
        },
        check=False,
    )
    assert res_unreach.returncode == 0
    out_unreach = json.loads(res_unreach.stdout)
    assert set(out_unreach.keys()) == {"decision", "reason"}
    assert out_unreach["decision"] == "deny"
    assert "Refused by delete guard: Neon hook could not reach host" in out_unreach["reason"]

    # (b) Missing/invalid AGY_CONTEXT_* binding on PreToolUse -> exit 0, strict protojson deny.
    env_no_bind = {k: v for k, v in base_env.items() if not k.startswith("AGY_CONTEXT_")}
    res_no_bind = subprocess.run(
        [sys.executable, "-B", str(HOOK_SCRIPT)],
        input=json.dumps(_pretool_payload(call_id="toolu_nobind")),
        text=True,
        capture_output=True,
        env=env_no_bind,
        check=False,
    )
    assert res_no_bind.returncode == 0
    out_no_bind = json.loads(res_no_bind.stdout)
    assert out_no_bind["decision"] == "deny"
    assert "Refused by delete guard: Neon hook could not reach host" in out_no_bind["reason"]

    # (c) Host unreachable on PostToolUse (non-PreToolUse) -> exit 1 preserved.
    res_post = subprocess.run(
        [sys.executable, "-B", str(HOOK_SCRIPT)],
        input=json.dumps({"hookEventName": "PostToolUse", "conversationId": "conv-1"}),
        text=True,
        capture_output=True,
        env={
            **base_env,
            "AGY_CONTEXT_EXECUTION_ID": valid_exec,
            "AGY_CONTEXT_GENERATION": "1",
            "AGY_CONTEXT_BINDING": valid_binding,
            "AGY_CONTEXT_HOST_SOCKET": missing_sock,
        },
        check=False,
    )
    assert res_post.returncode == 1
    assert res_post.stdout == ""

    # (d) Live host returning invalid PreToolUse decision (missing 'decision') -> exit 0 fail-closed deny.
    bad_sock = tmp_path / "bad.sock"

    async def _run_bad_reply_server() -> subprocess.CompletedProcess[str]:
        from claude_headless import wire

        async def _handler(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
            try:
                await wire.read_packet(reader)
                await wire.write_packet(writer, {"ok": True, "result": {"response_text": "{}"}})
            finally:
                writer.close()
                await writer.wait_closed()

        srv = await asyncio.start_unix_server(_handler, path=str(bad_sock))
        try:
            return await asyncio.to_thread(
                subprocess.run,
                [sys.executable, "-B", str(HOOK_SCRIPT)],
                input=json.dumps(_pretool_payload(call_id="toolu_bad_resp")),
                text=True,
                capture_output=True,
                env={
                    **base_env,
                    "AGY_CONTEXT_EXECUTION_ID": valid_exec,
                    "AGY_CONTEXT_GENERATION": "1",
                    "AGY_CONTEXT_BINDING": valid_binding,
                    "AGY_CONTEXT_HOST_SOCKET": str(bad_sock),
                },
                check=False,
            )
        finally:
            srv.close()
            await srv.wait_closed()

    res_bad = asyncio.run(_run_bad_reply_server())
    assert res_bad.returncode == 0
    out_bad = json.loads(res_bad.stdout)
    assert out_bad["decision"] == "deny"
    assert "Refused by delete guard: Neon hook could not reach host" in out_bad["reason"]


def test_runtime_hook_validation_binding_generation_adopted_and_malformed_args(
    tmp_path: Path,
) -> None:
    """_hook enforces binding/generation loudly, verifies adopted binding_sha256, and denies malformed args."""
    eng = _test_u3_host_fixture.open_union_engine_store(tmp_path / "engine.sqlite3")
    _seed_delete_guard_mode(eng, "enforce")
    h = _make_host(tmp_path, eng)

    async def _run() -> None:
        launched = await h.antigravity.launch(
            model="antigravity/gemini-4-neon",
            effort="xhigh",
            system_prompt="neon validation test",
            role="worker",
            auto_setup=False,
        )
        exec_id = launched["execution_id"]
        sess = h.antigravity.sessions[exec_id[4:]]
        good_binding = sess.binding
        assert isinstance(good_binding, str)

        # 1. Wrong binding -> SendBusy('binding_mismatch').
        with pytest.raises(host_mod.SendBusy) as exc_bind:
            await h.antigravity.dispatch(
                operation="_hook",
                execution_id=exec_id,
                generation=1,
                binding="wrong-" + good_binding,
                raw=json.dumps(_pretool_payload()),
            )
        assert exc_bind.value.code == "binding_mismatch"

        # 2. Wrong generation -> SendBusy('generation_mismatch').
        with pytest.raises(host_mod.SendBusy) as exc_gen:
            await h.antigravity.dispatch(
                operation="_hook",
                execution_id=exec_id,
                generation=2,
                binding=good_binding,
                raw=json.dumps(_pretool_payload()),
            )
        assert exc_gen.value.code == "generation_mismatch"

        # 3. Unknown execution -> EXECUTION_NOT_FOUND.
        with pytest.raises(ValueError) as exc_unknown:
            await h.antigravity.dispatch(
                operation="_hook",
                execution_id=f"agy-{uuid.uuid4()}",
                generation=1,
                binding=good_binding,
                raw=json.dumps(_pretool_payload()),
            )
        assert error_code(exc_unknown.value) == EXECUTION_NOT_FOUND

        # 4. Malformed run_command payloads -> fail-closed deny.
        for bad_payload in (
            _pretool_payload(args_override="not-a-dict"),
            _pretool_payload(args_override={}),
            _pretool_payload(args_override={"CommandLine": 123}),
            _pretool_payload(args_override={"CommandLine": "   "}),
        ):
            res = await h.antigravity.dispatch(
                operation="_hook",
                execution_id=exec_id,
                generation=1,
                binding=good_binding,
                raw=json.dumps(bad_payload),
            )
            parsed = json.loads(res["response_text"])
            assert parsed["decision"] == "deny"
            assert "Refused by the delete guard" in parsed["reason"]

        # 5. Adopted generation (in-memory sess.binding=None) verifies sessions.binding_sha256.
        sess.binding = None
        with pytest.raises(host_mod.SendBusy) as exc_adopted_bad:
            await h.antigravity.dispatch(
                operation="_hook",
                execution_id=exec_id,
                generation=1,
                binding="wrong-adopted-" + secrets.token_urlsafe(32),
                raw=json.dumps(_pretool_payload(call_id="toolu_adopted_bad", cwd=str(tmp_path))),
            )
        assert exc_adopted_bad.value.code == "binding_mismatch"

        res_adopted = await h.antigravity.dispatch(
            operation="_hook",
            execution_id=exec_id,
            generation=1,
            binding=good_binding,
            raw=json.dumps(_pretool_payload(call_id="toolu_adopted_ok", cwd=str(tmp_path))),
        )
        assert json.loads(res_adopted["response_text"])["decision"] == "deny"
        adopted_row = Room.over(eng).message_by_key(f"delete-guard:{exec_id}:toolu_adopted_ok")
        assert adopted_row["ok"] is True
        assert adopted_row["data"]["sender"] == exec_id

    try:
        asyncio.run(_run())
    finally:
        _terminate_sessions(h)
        eng.close()


def test_workspace_hooks_json_cq3_policy_private_vs_external_cwd(tmp_path: Path) -> None:
    """CQ-3: write .agents/hooks.json ONLY in session_dir/workspace; external --cwd writes nothing and does not refuse."""
    eng = _test_u3_host_fixture.open_union_engine_store(tmp_path / "engine.sqlite3")
    h = _make_host(tmp_path, eng)

    external_clean = tmp_path / "external_repo_clean"
    external_clean.mkdir()
    external_existing = tmp_path / "external_repo_existing"
    (external_existing / ".agents").mkdir(parents=True)
    sentinel_hooks = '{"custom-user-hook": {"Stop": []}}\n'
    (external_existing / ".agents" / "hooks.json").write_text(sentinel_hooks, encoding="utf-8")

    async def _run() -> None:
        # 1. Default workspace (cwd=None) -> creates session_dir/workspace/.agents/hooks.json.
        res_priv = await h.antigravity.launch(
            model="antigravity/gemini-4-neon",
            effort="xhigh",
            system_prompt="private ws",
            role="worker",
            auto_setup=False,
        )
        priv_hooks = Path(res_priv["run_dir"]) / "workspace" / ".agents" / "hooks.json"
        assert priv_hooks.is_file()

        # 2. Explicit external cwd with no .agents/ -> succeeds, creates NO hooks.json anywhere.
        res_ext1 = await h.antigravity.launch(
            model="antigravity/gemini-4-neon",
            effort="xhigh",
            cwd=str(external_clean),
            system_prompt="external clean",
            role="worker",
            auto_setup=False,
        )
        assert not (external_clean / ".agents").exists()
        assert not (Path(res_ext1["run_dir"]) / "workspace" / ".agents" / "hooks.json").exists()

        # 3. Explicit external cwd with pre-existing .agents/hooks.json -> succeeds, never clobbers it.
        res_ext2 = await h.antigravity.launch(
            model="antigravity/gemini-4-neon",
            effort="xhigh",
            cwd=str(external_existing),
            system_prompt="external existing",
            role="worker",
            auto_setup=False,
        )
        assert (external_existing / ".agents" / "hooks.json").read_text(encoding="utf-8") == sentinel_hooks
        assert not (Path(res_ext2["run_dir"]) / "workspace" / ".agents" / "hooks.json").exists()

    try:
        asyncio.run(_run())
    finally:
        _terminate_sessions(h)
        eng.close()


def test_internal_hook_excluded_from_external_antigravity_operations(tmp_path: Path) -> None:
    """Internal operation='_hook' is never advertised in ANTIGRAVITY_OPERATIONS or Host.health()."""
    eng = _test_u3_host_fixture.open_union_engine_store(tmp_path / "engine.sqlite3")
    h = _make_host(tmp_path, eng)
    try:
        assert "_hook" not in antigravity.ANTIGRAVITY_OPERATIONS
        assert "_hook" not in antigravity.IMPLEMENTED_OPERATIONS
        assert "_hook" not in h.health()["antigravity_operations"]
    finally:
        _terminate_sessions(h)
        eng.close()


def test_pretooluse_missing_or_blank_cwd_denies_with_cwd_not_in_hook_payload(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """PreToolUse run_command takes cwd ONLY from hook payload; absent/blank/non-str denies by name."""
    eng = _test_u3_host_fixture.open_union_engine_store(tmp_path / "engine.sqlite3")
    _seed_delete_guard_mode(eng, "enforce")
    h = _make_host(tmp_path, eng)
    check_calls: list[Any] = []

    def _spy_check(*args: Any, **kwargs: Any) -> Any:
        check_calls.append((args, kwargs))
        return None

    monkeypatch.setattr(antigravity, "check_delete", _spy_check)

    async def _run() -> None:
        launched = await h.antigravity.launch(
            model="antigravity/gemini-4-neon",
            effort="xhigh",
            system_prompt="neon missing cwd test",
            role="worker",
            auto_setup=False,
        )
        exec_id = launched["execution_id"]
        sess = h.antigravity.sessions[exec_id[4:]]
        good_binding = sess.binding
        assert isinstance(good_binding, str)

        # Live session (sess.cwd and sessions.cwd both populated): missing, empty, whitespace, non-string cwd.
        non_str_payload = _pretool_payload(command="ls -la", call_id="toolu_cwd_int", cwd="/tmp")
        non_str_payload["cwd"] = 123
        cases = (
            _pretool_payload(command="ls -la", call_id="toolu_cwd_missing", cwd=None),
            _pretool_payload(command="ls -la", call_id="toolu_cwd_empty", cwd=""),
            _pretool_payload(command="ls -la", call_id="toolu_cwd_blank", cwd="   \t "),
            non_str_payload,
            _pretool_payload(command='rm -rf "$HOME"', call_id="toolu_cwd_rm", cwd=None),
        )
        for bad_payload in cases:
            res = await h.antigravity.dispatch(
                operation="_hook",
                execution_id=exec_id,
                generation=1,
                binding=good_binding,
                raw=json.dumps(bad_payload),
            )
            parsed = json.loads(res["response_text"])
            assert set(parsed.keys()) == {"decision", "reason"}
            assert parsed["decision"] == "deny"
            assert "cwd_not_in_hook_payload" in parsed["reason"]

        # Adopted generation (sess.binding=None, sessions.cwd still in SQLite): still denies by name.
        sess.binding = None
        res_adopted = await h.antigravity.dispatch(
            operation="_hook",
            execution_id=exec_id,
            generation=1,
            binding=good_binding,
            raw=json.dumps(_pretool_payload(command="ls -la", call_id="toolu_cwd_adopted", cwd=None)),
        )
        parsed_adopted = json.loads(res_adopted["response_text"])
        assert set(parsed_adopted.keys()) == {"decision", "reason"}
        assert parsed_adopted["decision"] == "deny"
        assert "cwd_not_in_hook_payload" in parsed_adopted["reason"]

        # Never reached check_delete with a guessed cwd.
        assert check_calls == []

    try:
        asyncio.run(_run())
    finally:
        _terminate_sessions(h)
        eng.close()


def test_pretooluse_reads_declared_decision_attributes_directly_no_fail_open_probes(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """_hook and _send_delete_denial_notice read delete_guard.Decision directly and never fail open."""
    eng = _test_u3_host_fixture.open_union_engine_store(tmp_path / "engine.sqlite3")
    _seed_delete_guard_mode(eng, "enforce")
    h = _make_host(tmp_path, eng)

    async def _run() -> None:
        server = await asyncio.start_unix_server(h.connection, path=str(h.socket_path))
        try:
            launched = await h.antigravity.launch(
                model="antigravity/gemini-4-neon",
                effort="xhigh",
                system_prompt="neon decision attrs test",
                role="worker",
                auto_setup=False,
            )
            exec_id = launched["execution_id"]
            sess = h.antigravity.sessions[exec_id[4:]]
            good_binding = sess.binding
            assert isinstance(good_binding, str)

            # 1. Declared Decision(deny=True) reads decision.deny, decision.message, decision.record directly.
            def _declared_deny(command, cwd, **kwargs):
                dec = delete_guard.Decision(
                    deny=True,
                    message="Refused by the delete guard: declared Decision message",
                    record={"outcome": "guard_config_error"},
                )
                kwargs["notice_sender"](
                    session=kwargs["session"],
                    call_id=kwargs["call_id"],
                    command=command,
                    cwd=cwd,
                    decision=dec,
                )
                return dec

            monkeypatch.setattr(antigravity, "check_delete", _declared_deny)
            res_deny = await h.antigravity.dispatch(
                operation="_hook",
                execution_id=exec_id,
                generation=1,
                binding=good_binding,
                raw=json.dumps(_pretool_payload(call_id="toolu_decl_deny", cwd=str(tmp_path))),
            )
            out_deny = json.loads(res_deny["response_text"])
            assert out_deny == {
                "decision": "deny",
                "reason": "Refused by the delete guard: declared Decision message",
            }
            notice = Room.over(eng).message_by_key(f"delete-guard:{exec_id}:toolu_decl_deny")
            assert notice["ok"] is True
            assert "declared Decision message" in notice["data"]["body"]

            # 2. Declared Decision(deny=False) (e.g., shadow/admitted) allows.
            monkeypatch.setattr(
                antigravity,
                "check_delete",
                lambda *a, **kw: delete_guard.Decision(deny=False, message=None, record={"outcome": "would_refuse"}),
            )
            res_allow = await h.antigravity.dispatch(
                operation="_hook",
                execution_id=exec_id,
                generation=1,
                binding=good_binding,
                raw=json.dumps(_pretool_payload(call_id="toolu_decl_allow", cwd=str(tmp_path))),
            )
            assert json.loads(res_allow["response_text"]) == {"decision": "allow"}

            # 3. Non-Decision object lacking 'deny' raises loudly (never silently allows) and fails closed via agy_hooks.py.
            monkeypatch.setattr(
                antigravity,
                "check_delete",
                lambda *a, **kw: types.SimpleNamespace(message="missing deny attr", record={}),
            )
            with pytest.raises(TypeError, match="expected Decision"):
                await h.antigravity.dispatch(
                    operation="_hook",
                    execution_id=exec_id,
                    generation=1,
                    binding=good_binding,
                    raw=json.dumps(_pretool_payload(call_id="toolu_bad_obj", cwd=str(tmp_path))),
                )

            hook_res = await asyncio.to_thread(
                subprocess.run,
                [sys.executable, "-B", str(HOOK_SCRIPT)],
                input=json.dumps(_pretool_payload(call_id="toolu_bad_obj_cli", cwd=str(tmp_path))),
                text=True,
                capture_output=True,
                env={
                    **os.environ,
                    "AGY_CONTEXT_EXECUTION_ID": exec_id,
                    "AGY_CONTEXT_GENERATION": "1",
                    "AGY_CONTEXT_BINDING": good_binding,
                    "AGY_CONTEXT_HOST_SOCKET": str(h.socket_path),
                    "AGY_SCRIPTS": _SCRIPTS,
                    "PYTHONDONTWRITEBYTECODE": "1",
                },
                check=False,
            )
            assert hook_res.returncode == 0
            hook_out = json.loads(hook_res.stdout)
            assert hook_out["decision"] == "deny"
            assert "Refused by delete guard" in hook_out["reason"]

            # 4. _send_delete_denial_notice also rejects non-Decision objects loudly instead of getattr probing.
            with pytest.raises(TypeError, match="expected Decision"):
                h.antigravity._send_delete_denial_notice(
                    execution_id=exec_id,
                    generation=1,
                    binding=good_binding,
                    call_id="toolu_bad_notice",
                    command='rm -rf "$HOME"',
                    cwd=str(tmp_path),
                    decision=types.SimpleNamespace(message="not a Decision"),  # type: ignore[arg-type]
                )
        finally:
            server.close()
            await server.wait_closed()

    try:
        asyncio.run(_run())
    finally:
        _terminate_sessions(h)
        eng.close()


def test_live_private_fork_duplicate_hooks_production_bridge_preinvocation_and_pretooluse(
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """B4(b) production-bridge proof for live private-workspace forks (p3_3):

    Proves end-to-end across real AF_UNIX host socket, real Runtime._handle_hook, real DeliveryQueue,
    real delete_guard, and two separate agy_hooks.py subprocess invocations — one from an isolated
    older-snapshot directory (mirroring base_ws/.agents/hooks.json with no sibling modules beside it,
    importing Client via child's AGY_SCRIPTS) and one from the current snapshot (child_ws/.agents/hooks.json):
    - Duplicate PreInvocation emits pending DeliveryQueue injectSteps ONCE and returns {} on call #2
      (logging one benign watermark_not_advanced warning with zero double emission);
    - Duplicate PreToolUse(run_command) returns identical allow/deny and commits at most ONE keyed
      delete-guard denial notice in engine.sqlite3.
    """
    eng = _test_u3_host_fixture.open_union_engine_store(tmp_path / "engine.sqlite3")
    _seed_delete_guard_mode(eng, "enforce")
    h = _make_host(tmp_path, eng)

    # Isolated older-snapshot agy_hooks.py copy (no sibling claude_headless modules beside it).
    old_snap_hook = tmp_path / "old-snapshot" / "scripts" / "claude_headless" / "agy_hooks.py"
    old_snap_hook.parent.mkdir(parents=True, exist_ok=True)
    old_snap_hook.write_text(HOOK_SCRIPT.read_text(encoding="utf-8"), encoding="utf-8")

    child_cid = str(uuid.uuid4())
    artifact_dir = tmp_path / "brain" / child_cid
    step_output = artifact_dir / ".system_generated" / "steps" / "2" / "output.txt"
    step_output.parent.mkdir(parents=True, exist_ok=True)
    retained_payload_text = "WF_RETAINED_BRIDGE_MARKER_" + ("X" * 4096)
    step_output.write_text(retained_payload_text, encoding="utf-8")

    async def _run() -> None:
        server = await asyncio.start_unix_server(h.connection, path=str(h.socket_path))
        try:
            launched = await h.antigravity.launch(
                model="antigravity/gemini-4-neon",
                effort="xhigh",
                system_prompt="neon fork bridge test",
                role="worker",
                auto_setup=False,
            )
            exec_id = launched["execution_id"]
            sid = exec_id[4:]
            sess = h.antigravity.sessions[sid]
            sess.engine_session_id = child_cid
            assert isinstance(sess.binding, str)

            hook_env = {
                **os.environ,
                "AGY_CONTEXT_EXECUTION_ID": exec_id,
                "AGY_CONTEXT_GENERATION": "1",
                "AGY_CONTEXT_BINDING": sess.binding,
                "AGY_CONTEXT_HOST_SOCKET": str(h.socket_path),
                "AGY_SCRIPTS": _SCRIPTS,
                "PYTHONDONTWRITEBYTECODE": "1",
            }

            async def _invoke(script: Path, payload: dict[str, Any]) -> subprocess.CompletedProcess[str]:
                return await asyncio.to_thread(
                    subprocess.run,
                    [sys.executable, "-B", str(script)],
                    input=json.dumps(payload),
                    text=True,
                    capture_output=True,
                    env=hook_env,
                    check=False,
                )

            # 1. Seed one retained oversized Workflowy tool result via real PostToolUse -> DeliveryQueue.
            post_payload = {
                "hookEventName": "PostToolUse",
                "conversationId": child_cid,
                "artifactDirectoryPath": str(artifact_dir),
                "stepIdx": 2,
                "toolCall": {
                    "id": "call_wf_fork_bridge_1",
                    "name": "mcp_workflowy_node",
                    "args": {"verb": "read", "params": {"node_handle": "[ap:TEST01]"}},
                },
                "result": "The tool's output was truncated due to being too long.",
            }
            res_post = await _invoke(HOOK_SCRIPT, post_payload)
            assert res_post.returncode == 0, res_post.stderr
            assert json.loads(res_post.stdout) == {}
            q_path = Path(sess.run_dir) / "queue.json"
            q_before = json.loads(q_path.read_text(encoding="utf-8"))
            assert q_before["watermark"] == -1
            assert [row["tool_call_id"] for row in q_before["pending"]] == ["call_wf_fork_bridge_1"]

            # 2. Duplicate PreInvocation (old base_ws snapshot first, then child_ws snapshot, same initialNumSteps).
            pre_inv_payload = {
                "hookEventName": "PreInvocation",
                "conversationId": child_cid,
                "rootConversationId": child_cid,
                "artifactDirectoryPath": str(artifact_dir),
                "transcriptPath": str(artifact_dir / ".system_generated" / "logs" / "transcript_full.jsonl"),
                "invocationNum": 0,
                "initialNumSteps": 3,
                "cwd": str(tmp_path),
            }
            with caplog.at_level("WARNING"):
                res_inv_1 = await _invoke(old_snap_hook, pre_inv_payload)
                res_inv_2 = await _invoke(HOOK_SCRIPT, pre_inv_payload)

            assert res_inv_1.returncode == 0, res_inv_1.stderr
            out_inv_1 = json.loads(res_inv_1.stdout)
            assert "injectSteps" in out_inv_1 and len(out_inv_1["injectSteps"]) >= 1
            joined_injected = "".join(step["userMessage"] for step in out_inv_1["injectSteps"])
            assert "WF_RETAINED_BRIDGE_MARKER_" in joined_injected

            assert res_inv_2.returncode == 0, res_inv_2.stderr
            assert json.loads(res_inv_2.stdout) == {}
            assert any("initialNumSteps=3 <= watermark=3" in rec.getMessage() for rec in caplog.records)

            q_after = json.loads(q_path.read_text(encoding="utf-8"))
            assert q_after["watermark"] == 3
            assert q_after["pending"] == []

            # 3. Duplicate PreToolUse(run_command): safe allow + dangerous deny commit at most ONE I-3 notice.
            safe_payload = _pretool_payload(command="ls -la", call_id="toolu_fork_safe_1", cwd=str(tmp_path))
            safe_payload["conversationId"] = child_cid
            res_safe_1 = await _invoke(old_snap_hook, safe_payload)
            res_safe_2 = await _invoke(HOOK_SCRIPT, safe_payload)
            assert res_safe_1.returncode == 0 and json.loads(res_safe_1.stdout) == {"decision": "allow"}
            assert res_safe_2.returncode == 0 and json.loads(res_safe_2.stdout) == {"decision": "allow"}
            assert eng.read("SELECT COUNT(*) AS n FROM messages WHERE key LIKE 'delete-guard:%'")[0]["n"] == 0

            deny_payload = _pretool_payload(command='rm -rf "$HOME"', call_id="toolu_fork_deny_1", cwd=str(tmp_path))
            deny_payload["conversationId"] = child_cid
            res_deny_1 = await _invoke(old_snap_hook, deny_payload)
            res_deny_2 = await _invoke(HOOK_SCRIPT, deny_payload)
            assert res_deny_1.returncode == 0 and json.loads(res_deny_1.stdout)["decision"] == "deny"
            assert res_deny_2.returncode == 0 and json.loads(res_deny_2.stdout)["decision"] == "deny"
            notices = eng.read(
                "SELECT key, sender, \"to\" FROM messages WHERE key LIKE 'delete-guard:%' ORDER BY id ASC"
            )
            assert len(notices) == 1
            assert notices[0]["key"] == f"delete-guard:{exec_id}:toolu_fork_deny_1"
            assert notices[0]["sender"] == exec_id
            assert notices[0]["to"] == "role:desk"
        finally:
            server.close()
            await server.wait_closed()

    try:
        asyncio.run(_run())
    finally:
        _terminate_sessions(h)
        eng.close()


def test_neon_pretooluse_managed_store_denies_with_purge_hint_and_zero_desk_notice(
    tmp_path: Path,
) -> None:
    """Real Neon hooks.json -> agy_hooks.py -> AF_UNIX host -> _hook denies managed_home_rel with purge hint and 0 Desk notices."""
    eng = _test_u3_host_fixture.open_union_engine_store(tmp_path / "engine.sqlite3")
    _seed_delete_guard_mode(eng, "enforce")
    h = _make_host(tmp_path, eng)

    async def _run() -> None:
        server = await asyncio.start_unix_server(h.connection, path=str(h.socket_path))
        try:
            launched = await h.antigravity.launch(
                model="antigravity/gemini-4-neon",
                effort="xhigh",
                system_prompt="neon managed store test",
                role="worker",
                auto_setup=False,
            )
            exec_id = launched["execution_id"]
            sid = exec_id[4:]
            sess = h.antigravity.sessions[sid]
            assert isinstance(sess.binding, str)

            hooks_path = Path(launched["run_dir"]) / "workspace" / ".agents" / "hooks.json"
            hook_cmd = json.loads(hooks_path.read_text(encoding="utf-8"))["engine-room"]["PreToolUse"][0]["hooks"][0]["command"]
            hook_env = {
                **os.environ,
                "AGY_CONTEXT_EXECUTION_ID": exec_id,
                "AGY_CONTEXT_GENERATION": "1",
                "AGY_CONTEXT_BINDING": sess.binding,
                "AGY_CONTEXT_HOST_SOCKET": str(h.socket_path),
                "AGY_SCRIPTS": _SCRIPTS,
                "PYTHONDONTWRITEBYTECODE": "1",
            }

            async def _invoke_hook(payload: dict[str, Any]) -> subprocess.CompletedProcess[str]:
                return await asyncio.to_thread(
                    subprocess.run,
                    ["sh", "-c", hook_cmd],
                    input=json.dumps(payload),
                    text=True,
                    capture_output=True,
                    env=hook_env,
                    cwd=str(hooks_path.parent),
                    check=False,
                )

            # 1. Managed brain scratch delete: exit 0 deny with History purge hint, no backup decide, 0 Desk notices.
            managed_cmd = f'rm -rf "{Path.home()}/.gemini/antigravity-cli/brain/58fc/scratch"'
            res_mgd = await _invoke_hook(
                _pretool_payload(command=managed_cmd, call_id="toolu_neon_managed_1", cwd=str(tmp_path))
            )
            assert res_mgd.returncode == 0, res_mgd.stderr
            out_mgd = json.loads(res_mgd.stdout)
            assert set(out_mgd.keys()) == {"decision", "reason"}
            assert out_mgd["decision"] == "deny"
            assert "oc.sh history purge --key K [--apply]" in out_mgd["reason"]
            assert "oc.sh backup decide" not in out_mgd["reason"]
            assert 'oc.sh ask "role:desk"' not in out_mgd["reason"]
            assert eng.read("SELECT COUNT(*) AS n FROM messages WHERE key LIKE 'delete-guard:%'")[0]["n"] == 0

            # 2. Protected-root control: rm -rf "$HOME" still denies AND commits its I-3 Desk notice.
            res_home = await _invoke_hook(
                _pretool_payload(command='rm -rf "$HOME"', call_id="toolu_neon_home_ctrl", cwd=str(tmp_path))
            )
            assert res_home.returncode == 0, res_home.stderr
            out_home = json.loads(res_home.stdout)
            assert out_home["decision"] == "deny"
            rows = eng.read("SELECT key, sender, \"to\", body FROM messages WHERE key LIKE 'delete-guard:%' ORDER BY id ASC")
            assert len(rows) == 1
            assert rows[0]["key"] == f"delete-guard:{exec_id}:toolu_neon_home_ctrl"
            assert rows[0]["sender"] == exec_id
            assert rows[0]["to"] == "role:desk"
            assert "Review with `oc.sh backup decide`" not in rows[0]["body"]
        finally:
            server.close()
            await server.wait_closed()

    try:
        asyncio.run(_run())
    finally:
        _terminate_sessions(h)
        eng.close()
