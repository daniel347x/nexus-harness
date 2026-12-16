"""Offline Chunk A proofs on private stores, injected auth readers and inert native boundaries."""
from __future__ import annotations

import asyncio
import hashlib
import json
import os
from pathlib import Path
import uuid

import pytest

import _test_u3_host_fixture
from claude_headless import adoption, channels, host as host_mod
from engine.room import Room
from engine.state import StateRefused, sessions
from test_u3_h6_native_producers import (
    REAL_PREFLIGHT,
    _h6_auth_reader,
    _h6_bound_usage_reader,
    _seed_h6_login,
    _stage_oc_config,
)


def _no_spawn(*args, **kwargs):
    raise AssertionError("A refused start must not reach a native spawn.")


def _offline_world(tmp_path, monkeypatch):
    store = _test_u3_host_fixture.open_union_engine_store(tmp_path / "engine.sqlite3")
    _seed_h6_login(store)
    config = _stage_oc_config(tmp_path, monkeypatch)
    host = host_mod.Host(
        root=tmp_path / "host",
        socket_path=tmp_path / "host.sock",
        engine_store=store,
        launch_builder=_no_spawn,
        agy_launch_builder=_no_spawn,
        agy_scope_spawner=_no_spawn,
        auth_reader=_h6_auth_reader,
        bound_usage_reader=_h6_bound_usage_reader,
        f1_config_path=config,
    )
    return store, host


def _seed_row(store, tmp_path, *, engine="claude", **overrides):
    prefix = "cc-" if engine == "claude" else "agy-"
    model = "anthropic/claude-opus-4-6" if engine == "claude" else "antigravity/gemini-4-neon"
    row = {
        "id": prefix + str(uuid.uuid4()),
        "engine": engine,
        "role": "worker",
        "model": model,
        "requested_model": model,
        "generation": 1,
        "holds_seat": 0,
        "covered_seq": 0,
        "close_on_done": 0,
        "program_kind": "freestanding",
        "excluded_families": "[]",
        "cwd": str(tmp_path),
        "effort": "high",
    }
    if engine == "claude":
        row.update(
            login=REAL_PREFLIGHT["login"],
            login_dir=REAL_PREFLIGHT["login_dir"],
            login_scope=REAL_PREFLIGHT["login_scope"],
        )
    row.update(overrides)
    login_fields = {key: row.pop(key) for key in ("login", "login_dir", "login_scope") if key in row}
    with store.write("state") as tx:
        tx.execute(
            f"INSERT INTO sessions ({', '.join(row)}) VALUES ({', '.join('?' for _ in row)})",
            tuple(row.values()),
        )
    if login_fields:
        with store.write("login") as tx:
            tx.execute(
                f"UPDATE sessions SET {', '.join(f'{key} = ?' for key in login_fields)} WHERE id = ?",
                (*login_fields.values(), row["id"]),
            )
    return row["id"]


def _birth_snapshot(tmp_path):
    directory = tmp_path / "birth"
    directory.mkdir()
    for name, text in (
        ("prompt.md", "Private test prompt."),
        ("system-prompt.txt", "Private Neon test prompt."),
        ("settings.json", "{}"),
        ("mcp.json", '{"mcpServers": {}}'),
        ("launch.json", "{}"),
    ):
        (directory / name).write_text(text, encoding="utf-8")
    return directory


@pytest.mark.parametrize("engine", ["claude", "antigravity"])
@pytest.mark.parametrize("operation", ["launch", "fork"])
@pytest.mark.parametrize("failure", ["not_holder", "stale_generation", "not_a_forking_role"])
def test_native_start_authority_is_checked_inside_sessions_start(
    tmp_path, monkeypatch, engine, operation, failure
):
    store, host = _offline_world(tmp_path, monkeypatch)
    token = "private-caller-binding-for-chunk-a-tests"
    caller = _seed_row(
        store,
        tmp_path,
        role="worker",
        binding_sha256=hashlib.sha256(token.encode()).hexdigest(),
    )
    source = _seed_row(
        store,
        tmp_path,
        engine=engine,
        run_dir=str(_birth_snapshot(tmp_path)),
        drained_generation=1,
        engine_session_id="private-native-base" if engine == "antigravity" else None,
    )
    caller_check = {
        "caller": caller,
        "env": {
            "CC_CONTEXT_EXECUTION_ID": caller,
            "CC_CONTEXT_GENERATION": "2" if failure == "stale_generation" else "1",
            "CC_CONTEXT_BINDING": token,
        },
    }
    required = "program:[ap:TESTA1]" if failure == "not_holder" else None
    params = {
        "native_uuid": str(uuid.uuid4()),
        "caller_check": caller_check,
        "require_seat": required,
        "role": "conductor_fork" if failure == "not_a_forking_role" else "worker",
    }
    if operation == "fork":
        params["source_execution_id"] = source
    else:
        params.update(
            cwd=str(tmp_path),
            model="anthropic/claude-opus-4-6" if engine == "claude" else "antigravity/gemini-4-neon",
            effort="high",
            system_prompt="Private authority test.",
        )
    seen = []
    real_start = sessions.start

    def observed_start(tx, **kwargs):
        seen.append(kwargs)
        return real_start(tx, **kwargs)

    monkeypatch.setattr(sessions, "start", observed_start)
    before = len(store.read("SELECT id FROM sessions"))

    async def scenario():
        with pytest.raises(StateRefused) as refused:
            if engine == "claude":
                await host.dispatch(operation, params)
            else:
                await host.dispatch("antigravity", {"operation": operation, **params})
        assert refused.value.code == failure

    try:
        asyncio.run(scenario())
        assert len(seen) == 1
        assert seen[0]["caller_check"] == caller_check
        assert seen[0]["require_seat"] == required
        assert len(store.read("SELECT id FROM sessions")) == before
        assert not host.sessions and not host.antigravity.sessions
    finally:
        host.close_stores()
        store.close()


def test_adoption_compares_canonical_store_model_with_bare_native_model(tmp_path, monkeypatch):
    store, host = _offline_world(tmp_path, monkeypatch)
    generation_dir = tmp_path / "adopted-generation"
    generation_dir.mkdir(mode=0o700)
    os.mkfifo(generation_dir / "stdin.fifo", 0o600)
    (generation_dir / "stdout.bin").touch()
    (generation_dir / "stderr.bin").touch()
    sid = _seed_row(
        store,
        tmp_path,
        pid=123,
        pid_start=1,
        boot_id="private-ended-generation",
        spool=str(generation_dir / "stdout.bin"),
        read_offset=0,
        run_dir=str(tmp_path),
    )
    row = dict(store.read("SELECT * FROM sessions WHERE id = ?", (sid,))[0])
    session = adoption.build(host, row, alive=False, input_stream_known=False)
    try:
        assert session.applied_model == "claude-opus-4-6"
        assert not session.verify_model_witness("claude-opus-4-6")
        session._project_frame(
            {"type": "assistant", "message": {"model": "claude-opus-4-6", "usage": {"input_tokens": 7}}},
            "",
            120,
        )
        assert Room(store).session(sid, live=False)["data"]["model"] == "anthropic/claude-opus-4-6"
        assert store.read("SELECT read_offset FROM sessions WHERE id = ?", (sid,))[0]["read_offset"] == 120
    finally:
        session.process.close_readers()
        host.close_stores()
        store.close()


def test_canonical_model_is_also_normalized_at_native_session_boundary(tmp_path):
    session = host_mod.NativeSession(
        None,
        sid="private",
        execution_id="cc-private",
        generation=1,
        process=None,
        spool_path=str(tmp_path / "stdout.bin"),
        run_dir=str(tmp_path),
        applied_model="anthropic/claude-opus-4-6",
    )
    assert session.applied_model == "claude-opus-4-6"
    assert not session.verify_model_witness("claude-opus-4-6")


def test_neon_context_launch_uses_tracked_adapter_and_explicit_i3_env(tmp_path, monkeypatch):
    from claude_headless import antigravity, launch

    monkeypatch.setattr(launch, "resolve_workflowy_endpoint", lambda: {"url": "http://127.0.0.1:1/mcp"})
    monkeypatch.setattr(launch, "_resolve_bearer", lambda env: "private-offline-bearer")
    sid = "agy-" + str(uuid.uuid4())
    binding = "private-neon-context-binding-for-tests"
    spec = antigravity.build_launch(
        execution_id=sid, generation=7, binding=binding,
        run_dir=tmp_path, host_socket=tmp_path / "unused.sock",
    )
    server = next(server for server in spec["mcp_servers"] if server["name"] == "context")
    script = Path(server["args"][-1])
    assert server["args"][0] == "-B"
    assert script == Path(antigravity.__file__).resolve().parent.parent / "agy_context_mcp.py"
    assert script.is_file()
    assert {entry["name"]: entry["value"] for entry in server["env"]} == {
        "AGY_CONTEXT_EXECUTION_ID": sid,
        "AGY_CONTEXT_GENERATION": "7",
        "AGY_CONTEXT_BINDING": binding,
    }
