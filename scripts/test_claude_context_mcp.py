"""Offline MCP protocol and real private-SQLite context tests; no host or native CLI is used."""
from __future__ import annotations

import ast
import hashlib
import io
import json
import os
from pathlib import Path
import socket
import subprocess
import sys

import pytest

import _test_u3_host_fixture
import agy_context_mcp as neon
import claude_context_mcp as adapter
from engine.room import Room
from test_u23_c1a_host_and_mcp import _seed_row


CALL = {"jsonrpc": "2.0", "id": "context", "method": "tools/call",
        "params": {"name": "context_status", "arguments": {}}}
TOKEN = "private-context-binding-for-offline-tests"


@pytest.fixture
def context_world(tmp_path):
    store = _test_u3_host_fixture.open_union_engine_store(tmp_path / "engine.sqlite3")
    yield store
    store.close()


def _bound(store, tmp_path, engine="claude", **fields):
    sid = _seed_row(
        store, tmp_path, engine=engine,
        binding_sha256=hashlib.sha256(TOKEN.encode()).hexdigest(),
        context_tokens=18337, context_window=1000000, context_at=123.5, **fields,
    )
    prefix = "CC" if engine == "claude" else "AGY"
    env = {
        f"{prefix}_CONTEXT_EXECUTION_ID": sid,
        f"{prefix}_CONTEXT_GENERATION": "1",
        f"{prefix}_CONTEXT_BINDING": TOKEN,
    }
    return adapter.context_binding_from_env(env, engine=engine)


@pytest.mark.parametrize("engine", ["claude", "antigravity"])
def test_both_adapters_read_real_room_without_any_socket(context_world, tmp_path, monkeypatch, engine):
    env = _bound(context_world, tmp_path, engine)

    def forbidden_connect(*args, **kwargs):
        raise AssertionError("The context adapter must not connect a socket.")

    monkeypatch.setattr(socket.socket, "connect", forbidden_connect)
    handle = adapter.handle_message if engine == "claude" else neon.handle
    response = handle(CALL, env, room=Room(context_world))
    result = response["result"]
    report = result["structuredContent"]
    assert result["isError"] is False
    assert json.loads(result["content"][0]["text"]) == report
    assert report["context_tokens"] == 18337
    assert report["context_window"] == 1000000
    assert report["context_at"] == 123.5
    assert report["generation"] == 1 and report["role"] == "worker"
    assert report["engine"] == engine and report["state"] == "ok"
    assert TOKEN not in json.dumps(response)
    for module in (adapter, neon):
        source = Path(module.__file__).read_text(encoding="utf-8")
        imports = [node for node in ast.walk(ast.parse(source)) if isinstance(node, ast.ImportFrom)]
        assert all(node.module != "claude_headless.client" for node in imports)
        assert not hasattr(module, "Client")


@pytest.mark.parametrize("field", ["context_tokens", "context_window", "context_at"])
def test_missing_context_is_not_known_and_never_zeroed(context_world, tmp_path, field):
    env = _bound(context_world, tmp_path)
    sid = env["CC_CONTEXT_EXECUTION_ID"]
    with context_world.write("state") as tx:
        tx.execute(f"UPDATE sessions SET {field} = NULL WHERE id = ?", (sid,))
    report = adapter.handle_message(CALL, env, room=Room(context_world))["result"]["structuredContent"]
    assert report["state"] == "not_known" and report[field] is None
    assert report["ok"] is True


@pytest.mark.parametrize("engine", ["claude", "antigravity"])
# [ap:40QKKD] rev 5 §2.1/§4.3/§5.1: close_requested retired; check_caller no longer refuses stopped rows.
@pytest.mark.parametrize("failure", ["stale_generation", "binding_mismatch", "no_session_row"])
def test_i3_refusals_are_structured_tool_errors(context_world, tmp_path, engine, failure):
    env = _bound(context_world, tmp_path, engine)
    prefix = "CC" if engine == "claude" else "AGY"
    sid = env[f"{prefix}_CONTEXT_EXECUTION_ID"]
    if failure == "stale_generation":
        env[f"{prefix}_CONTEXT_GENERATION"] = "2"
    elif failure == "binding_mismatch":
        env[f"{prefix}_CONTEXT_BINDING"] = "another-private-context-binding-for-tests"
    else:
        with context_world.write("state") as tx:
            tx.execute("DELETE FROM sessions WHERE id = ?", (sid,))
    handle = adapter.handle_message if engine == "claude" else neon.handle
    result = handle(CALL, env, room=Room(context_world))["result"]
    assert result["isError"] is True
    assert result["structuredContent"]["ok"] is False
    assert result["structuredContent"]["code"] == failure
    assert TOKEN not in json.dumps(result)


@pytest.mark.parametrize("engine", ["claude", "antigravity"])
def test_stopped_session_stays_valid_for_i3_context_reads(context_world, tmp_path, engine):
    # [ap:40QKKD] rev 5 §2.1/§4.3/§5.1: act-stopped session remains valid for I-3 context_status reads.
    env = _bound(context_world, tmp_path, engine)
    prefix = "CC" if engine == "claude" else "AGY"
    sid = env[f"{prefix}_CONTEXT_EXECUTION_ID"]
    with context_world.write("state") as tx:
        tx.execute(
            "UPDATE sessions SET live_state = 'stopped', stop_act_generation = 1 WHERE id = ?",
            (sid,),
        )
    handle = adapter.handle_message if engine == "claude" else neon.handle
    result = handle(CALL, env, room=Room(context_world))["result"]
    assert result["isError"] is False
    report = result["structuredContent"]
    assert report["ok"] is True
    assert report["state"] == "ok"
    assert report["context_tokens"] == 18337
    assert TOKEN not in json.dumps(result)


def test_room_error_envelope_is_not_replaced_with_empty_context(context_world, tmp_path, monkeypatch):
    env = _bound(context_world, tmp_path)
    failure = {"ok": False, "code": "unknown_coverage", "message": "Private schema is unavailable."}
    monkeypatch.setattr(Room, "session", lambda *args, **kwargs: failure)
    result = adapter.handle_message(CALL, env, room=Room(context_world))["result"]
    assert result["isError"] is True and result["structuredContent"] == failure


def test_protocol_framing_and_closed_tool_arguments(context_world, tmp_path):
    env = _bound(context_world, tmp_path)
    requests = [
        {"id": 1, "method": "initialize", "params": {"protocolVersion": "2025-06-18"}},
        {"method": "notifications/initialized"},
        {"id": 2, "method": "tools/list"},
        {"id": 3, "method": "ping"},
        {"id": 4, "method": "tools/call", "params": {"name": "context_status", "arguments": {"session": "other"}}},
        CALL,
    ]
    input_bytes = b"\n".join(json.dumps(value).encode() for value in requests) + b"\n"
    output = io.StringIO()
    adapter.serve(env, stdin=io.BytesIO(input_bytes), stdout=output, room=Room(context_world))
    replies = [json.loads(line) for line in output.getvalue().splitlines()]
    assert [reply["id"] for reply in replies] == [1, 2, 3, 4, "context"]
    assert replies[0]["result"]["protocolVersion"] == "2025-06-18"
    assert replies[1]["result"]["tools"][0]["inputSchema"]["additionalProperties"] is False
    assert replies[2]["result"] == {}
    assert replies[3]["error"]["code"] == -32602
    assert replies[4]["result"]["structuredContent"]["context_tokens"] == 18337


@pytest.mark.parametrize("engine,module", [("claude", adapter), ("antigravity", neon)])
def test_real_stdio_child_reads_only_private_store(context_world, tmp_path, engine, module):
    bound = _bound(context_world, tmp_path, engine)
    env = dict(os.environ)
    for name in adapter.identity.SESSION_ENV_VARS:
        env.pop(name, None)
    env.update(bound)
    env["OC_ENGINE_DIR"] = str(tmp_path)
    process = subprocess.run(
        [sys.executable, "-B", str(Path(module.__file__).resolve())],
        input=(json.dumps(CALL) + "\n").encode(), capture_output=True, env=env,
    )
    assert process.returncode == 0, process.stderr.decode()
    report = json.loads(process.stdout)["result"]["structuredContent"]
    assert report["ok"] and report["context_tokens"] == 18337
    assert TOKEN.encode() not in process.stdout + process.stderr


def test_startup_identity_has_no_precedence_or_fallback():
    with pytest.raises(adapter.identity.IdentityRefused, match="no_identity"):
        adapter.context_binding_from_env({})
    with pytest.raises(adapter.identity.IdentityRefused, match="several_identities"):
        adapter.context_binding_from_env({"CC_CONTEXT_EXECUTION_ID": "cc-first", "OPENCODE_SESSION_ID": "ses_second"})


def test_message_reader_preserves_its_existing_bounded_framing():
    reader = adapter.MessageReader(io.BytesIO(b"x" * 200 + b'\n{"id":1}\n'), 64)
    assert reader.next_line() == ("oversize", None)
    assert reader.next_line() == (b'{"id":1}', None)
    assert reader.next_line() == (None, None)
