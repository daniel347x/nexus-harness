"""Unit 3 H6 native producers tests (Leg 1: Claude sealed one-shot writer + delete-guard denial identity).

Real-boundary proofs strictly on private `tmp_path` / `Store.memory()` with real AF_UNIX socketpairs,
real `config/field_ownership.toml` (F1/F2/F3/F5/F8), real `launch.build_launch`, real FIFO child
processes, and zero live stores, zero live Claude CLI, zero fake `sys.modules`, and zero sleeps.
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import os
from pathlib import Path
import socket
import sqlite3
import sys
from typing import Any
import uuid

import pytest

_SCRIPTS = str(Path(__file__).resolve().parent)
if _SCRIPTS not in sys.path:
    sys.path.insert(0, _SCRIPTS)

from claude_headless import channels, host as host_mod, launch as launch_mod, wire
from engine.alloc import schema as alloc_schema
from engine.app import schema as app_schema
from engine.desk import schema as desk_schema
from engine.login import fillers as login_fillers, schema as login_schema
from engine.mark import schema as mark_schema
from engine.operations import ensure as operations_ensure, set_delete_guard_mode
from engine.purge import schema as purge_schema
from engine.room import Room
from engine.state import schema as state_schema
from engine.store import Store as EngineStore
from engine.supervision import schema as supervision_schema
import oc_delete_guard
import workflowy_endpoint


WRITER_EMAIL = "writer@example.invalid"

DEFAULT_ACCOUNT: dict[str, Any] = {
    "label": "writer-acct",
    "config_dir": None,
    "identity": f"oauth:{WRITER_EMAIL}",
    "epoch": 1,
}

REAL_PREFLIGHT: dict[str, Any] = {
    "label": "writer-acct",
    "login": login_fillers.email_identity(WRITER_EMAIL),
    "login_dir": "default",
    "login_scope": "acct-uuid-h6/org-uuid-h6",
    "observed_scope": "acct-uuid-h6/org-uuid-h6",
    "profile_ok": True,
    "usage": {
        "seven_day": {"utilization": 12.0},
        "five_hour": {"utilization": 8.0},
    },
}


def _stage_oc_config(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    cfg = tmp_path / "oc_config.json"
    cfg.write_text(
        json.dumps(
            {
                "claude_max_seats": 50,
                "claude_quota_seven_day": 0.97,
                "max_live_manager_forks": 12,
                "fork_context_limit": 0.9,
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setattr(login_fillers, "DEFAULT_OC_CONFIG_PATH", cfg)
    return cfg


def _seed_h6_login(store: EngineStore) -> None:
    with store.write("login") as tx:
        tx.execute(
            "INSERT OR REPLACE INTO login_selection "
            "(engine, label, config_dir, identity, scope, version, selected_at) "
            "VALUES ('claude', ?, 'default', ?, ?, 1, '2026-12-16T00:00:00Z')",
            ("writer-acct", REAL_PREFLIGHT["login"], REAL_PREFLIGHT["login_scope"]),
        )


def _h6_auth_reader(_config_dir: str | None) -> dict[str, Any]:
    return {
        "loggedIn": True,
        "authMethod": "claude.ai",
        "apiProvider": "firstParty",
        "email": WRITER_EMAIL,
        "accountId": "acct-uuid-h6",
        "subscriptionType": "max",
        "loginExpiresAt": None,
    }


def _h6_bound_usage_reader(_config_dir: str | None, *, login_expires_at) -> dict[str, Any]:
    return {
        "ok": True,
        "auth_refused": False,
        "profile_ok": True,
        "usage_ok": True,
        "scope": REAL_PREFLIGHT["login_scope"],
        "profile_email": WRITER_EMAIL,
        "profile_identity": REAL_PREFLIGHT["login"],
        "usage": dict(REAL_PREFLIGHT["usage"]),
        "profile_error": None,
        "usage_error": None,
    }


def _open_full_engine(tmp_path: Path, name: str = "engine.sqlite3") -> EngineStore:
    store = EngineStore.open(tmp_path / name, create=True)
    state_schema.ensure(store)
    alloc_schema.ensure(store)
    supervision_schema.ensure(store)
    purge_schema.ensure(store)
    mark_schema.ensure(store)
    desk_schema.ensure(store)
    login_schema.ensure(store)
    app_schema.ensure(store)
    operations_ensure(store)
    _seed_h6_login(store)
    return store


def _stage_workflowy_config(root: Path, *, url: str = "http://127.0.0.1:8766/mcp", token: str = "h6-test-token") -> Path:
    tok_path = root / "wf-broker-token"
    tok_path.write_text(token + "\n", encoding="utf-8")
    cfg_path = root / "wf-opencode.json"
    cfg_path.write_text(
        json.dumps(
            {
                "mcp": {
                    "servers": {
                        "workflowy": {
                            "url": url,
                            "headers": {"Authorization": f"Bearer {{file:{tok_path}}}"},
                        }
                    }
                }
            }
        ),
        encoding="utf-8",
    )
    return cfg_path


def _pair(argv: list[str], flag: str) -> str:
    return argv[argv.index(flag) + 1]


def _write_fake_writer_cli(
    tmp_path: Path,
    *,
    filename: str = "fake_claude_writer.py",
    applied_model: str = "claude-opus-4-6",
    account_email: str = "writer@example.invalid",
    org_uuid: str = "org-uuid-h6",
    assistant_text: str = "Refined note text.",
    result_field: str | None = "Refined note text.",
    is_error: bool = False,
    subtype: str = "success",
    duration_ms: int = 412,
    crash_before_result: bool = False,
    stay_alive_after_result: bool = True,
    record_file: Path | None = None,
    gate_sock: Path | None = None,
    omit_get_settings_model: bool = False,
    assistant_model: str | None = None,
    result_model: str | None = None,
) -> Path:
    from test_claude_host_protected_write import real_get_settings_record

    settings_body = real_get_settings_record()["response"]["response"]
    settings_body["applied"]["model"] = applied_model
    if omit_get_settings_model:
        settings_body["applied"].pop("model")
    script = tmp_path / filename
    script.write_text(
        "import json, os, socket, sys\n"
        f"MODEL = {applied_model!r}\n"
        f"ASSISTANT_MODEL = {assistant_model if assistant_model is not None else applied_model!r}\n"
        f"RESULT_MODEL = {result_model if result_model is not None else applied_model!r}\n"
        f"EMAIL = {account_email!r}\n"
        f"ORG_UUID = {org_uuid!r}\n"
        f"ASSISTANT_TEXT = {assistant_text!r}\n"
        f"RESULT_FIELD = {result_field!r}\n"
        f"IS_ERROR = {is_error!r}\n"
        f"SUBTYPE = {subtype!r}\n"
        f"DURATION_MS = {duration_ms!r}\n"
        f"CRASH_BEFORE_RESULT = {crash_before_result!r}\n"
        f"STAY_ALIVE = {stay_alive_after_result!r}\n"
        f"RECORD_FILE = {str(record_file) if record_file else ''!r}\n"
        f"GATE_SOCK = {str(gate_sock) if gate_sock else ''!r}\n"
        f"OMIT_SETTINGS_MODEL = {omit_get_settings_model!r}\n"
        f"SETTINGS_BODY = {settings_body!r}\n"
        "received = []\n"
        "def _flush_record():\n"
        "    if RECORD_FILE:\n"
        "        with open(RECORD_FILE, 'w', encoding='utf-8') as fh:\n"
        "            json.dump({\n"
        "                'received': received,\n"
        "                'max_output_tokens_env': os.environ.get('CLAUDE_CODE_MAX_OUTPUT_TOKENS'),\n"
        "                'execution_id_env': os.environ.get('CC_CONTEXT_EXECUTION_ID'),\n"
        "            }, fh)\n"
        "print(json.dumps({'type': 'system', 'subtype': 'init', 'model': MODEL}), flush=True)\n"
        "for line in sys.stdin:\n"
        "    line = line.strip()\n"
        "    if not line:\n"
        "        continue\n"
        "    msg = json.loads(line)\n"
        "    received.append(msg)\n"
        "    _flush_record()\n"
        "    if msg.get('type') == 'control_request':\n"
        "        rid = msg['request_id']\n"
        "        sub = msg['request']['subtype']\n"
        "        if sub == 'initialize':\n"
        "            body = {'account': {'email': EMAIL}, 'stored_login_organization_uuid': ORG_UUID}\n"
        "            print(json.dumps({'type': 'control_response', 'response': {'subtype': 'success', 'request_id': rid, 'response': body}}), flush=True)\n"
        "        elif sub == 'get_settings':\n"
        "            body = SETTINGS_BODY\n"
        "            print(json.dumps({'type': 'control_response', 'response': {'subtype': 'success', 'request_id': rid, 'response': body}}), flush=True)\n"
        "    elif msg.get('type') == 'user':\n"
        "        if GATE_SOCK:\n"
        "            with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as gs:\n"
        "                gs.connect(GATE_SOCK)\n"
        "                gs.sendall(b'ready\\n')\n"
        "                gs.recv(16)\n"
        "        if CRASH_BEFORE_RESULT:\n"
        "            sys.exit(0)\n"
        "        if ASSISTANT_TEXT:\n"
        "            print(json.dumps({\n"
        "                'type': 'assistant',\n"
        "                'message': {\n"
        "                    'model': ASSISTANT_MODEL,\n"
        "                    'content': [{'type': 'text', 'text': ASSISTANT_TEXT}],\n"
        "                    'usage': {'input_tokens': 120, 'output_tokens': 45},\n"
        "                },\n"
        "            }), flush=True)\n"
        "        res_frame = {\n"
        "            'type': 'result',\n"
        "            'subtype': SUBTYPE,\n"
        "            'is_error': IS_ERROR,\n"
        "            'duration_ms': DURATION_MS,\n"
        "            'usage': {'input_tokens': 120, 'output_tokens': 45},\n"
        "            'modelUsage': {RESULT_MODEL: {'contextWindow': 1000000}},\n"
        "        }\n"
        "        if RESULT_FIELD is not None:\n"
        "            res_frame['result'] = RESULT_FIELD\n"
        "        print(json.dumps(res_frame), flush=True)\n"
        "        if not STAY_ALIVE:\n"
        "            break\n",
        encoding="utf-8",
    )
    return script


def _real_build_with_fake_cli(
    script: Path,
    *,
    account: dict[str, Any] | None = None,
    workflowy_url: str | None = None,
):
    def _builder(
        session_dir: Path,
        *,
        native_uuid: str,
        cwd: str,
        model: str,
        effort: str,
        system_prompt: str,
        resume: bool = False,
        generation: int = 1,
        sealed_writer: bool = False,
        output_tokens: int | None = None,
    ) -> dict[str, Any]:
        spec = launch_mod.build_launch(
            session_dir,
            native_uuid=native_uuid,
            cwd=cwd,
            model=model,
            effort=effort,
            system_prompt=system_prompt,
            resume=resume,
            role="worker",
            account=dict(account if account is not None else DEFAULT_ACCOUNT),
            generation=generation,
            sealed_writer=sealed_writer,
            output_tokens=output_tokens,
            environ={"PATH": os.environ.get("PATH", "/usr/bin")},
            workflowy_url=None if sealed_writer else (workflowy_url or "http://127.0.0.1:8766/mcp"),
        )
        launch_mod._write_private(
            session_dir / "launch.json",
            (json.dumps(spec["safe"], indent=2, sort_keys=True) + "\n").encode("utf-8"),
        )
        return {
            **spec,
            "argv": [sys.executable, "-u", str(script)],
        }

    return _builder


async def _rpc_over_socketpair(host: host_mod.Host, packet: dict[str, Any]) -> dict[str, Any]:
    """Call Host.connection over a real AF_UNIX socketpair."""
    cli_sock, srv_sock = socket.socketpair(socket.AF_UNIX, socket.SOCK_STREAM)
    srv_reader, srv_writer = await asyncio.open_connection(sock=srv_sock)
    cli_reader, cli_writer = await asyncio.open_connection(sock=cli_sock)
    conn_task = asyncio.create_task(host.connection(srv_reader, srv_writer))
    try:
        await wire.write_packet(cli_writer, packet)
        return await wire.read_packet(cli_reader)
    finally:
        cli_writer.close()
        try:
            await cli_writer.wait_closed()
        except ConnectionError:
            pass
        await conn_task


# ---------------------------------------------------------------------------
# C1 · launch.build_launch sealed_writer & output_tokens proofs
# ---------------------------------------------------------------------------


def test_build_launch_sealed_writer_and_output_tokens(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """sealed_writer=True seals tools/MCP/Workflowy and output_tokens overrides settings.json['env'] + child_env."""
    # Point DEFAULT_OPENCODE_CONFIG to a nonexistent path to prove zero Workflowy endpoint/bearer reads.
    monkeypatch.setattr(workflowy_endpoint, "DEFAULT_OPENCODE_CONFIG", tmp_path / "does-not-exist.json")
    monkeypatch.setenv("HOME", str(tmp_path / "home"))

    run_dir = tmp_path / "sealed-run"
    run_dir.mkdir()
    spec = launch_mod.build_launch(
        run_dir,
        native_uuid=str(uuid.uuid4()),
        cwd=str(tmp_path),
        model="claude-opus-4-6",
        effort="high",
        system_prompt="You are a sealed note writer.",
        account=dict(DEFAULT_ACCOUNT),
        environ={"PATH": "/usr/bin"},
        sealed_writer=True,
        output_tokens=4096,
    )

    argv = spec["argv"]
    assert _pair(argv, "--tools") == ""
    assert "--system-prompt-file" in argv
    assert "--append-system-prompt-file" not in argv
    assert "--disable-slash-commands" in argv

    mcp_doc = json.loads((run_dir / "mcp.json").read_text(encoding="utf-8"))
    assert mcp_doc == {"mcpServers": {}}
    assert launch_mod.BEARER_ENV not in spec["env"]

    settings_doc = json.loads((run_dir / "settings.json").read_text(encoding="utf-8"))
    # Maintained config/claude-headless-settings.json sets 128000; BOTH settings.json and env must read 4096.
    assert settings_doc["env"]["CLAUDE_CODE_MAX_OUTPUT_TOKENS"] == "4096"
    assert spec["profile"]["env"]["CLAUDE_CODE_MAX_OUTPUT_TOKENS"] == "4096"
    assert spec["env"]["CLAUDE_CODE_MAX_OUTPUT_TOKENS"] == "4096"

    safe = spec["safe"]
    assert safe["sealed_writer"] is True
    assert safe["output_tokens"] == 4096
    assert safe["workflowy_url"] is None
    assert safe["workflowy_url_source"] == "sealed_writer_none"
    assert safe["role_policy"] == {"system_prompt_mode": "replace", "tools": "", "disable_skills": True}
    envelope = safe["collector_envelope"]
    assert envelope["eligible"] is True
    assert envelope["reasons"] == []
    assert envelope["facts"]["monitor_not_offered"] is True
    assert envelope["facts"]["tools_policy"] == []


@pytest.mark.parametrize("bad_tokens", [0, -1, -100, True, False, 1.5, "5", 2**63, 2**64])
def test_build_launch_rejects_invalid_output_tokens(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, bad_tokens: Any
) -> None:
    monkeypatch.setattr(workflowy_endpoint, "DEFAULT_OPENCODE_CONFIG", tmp_path / "missing.json")
    run_dir = tmp_path / "bad-tokens"
    run_dir.mkdir()
    with pytest.raises(ValueError, match="output_tokens"):
        launch_mod.build_launch(
            run_dir,
            native_uuid=str(uuid.uuid4()),
            cwd=str(tmp_path),
            model="claude-opus-4-6",
            effort="high",
            system_prompt="sys",
            account=dict(DEFAULT_ACCOUNT),
            environ={"PATH": "/usr/bin"},
            sealed_writer=True,
            output_tokens=bad_tokens,
        )


def test_build_launch_rejects_sealed_writer_with_resume_fork_or_snapshot(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(workflowy_endpoint, "DEFAULT_OPENCODE_CONFIG", tmp_path / "missing.json")
    run_dir = tmp_path / "run"
    run_dir.mkdir()
    snap_dir = tmp_path / "snap"
    snap_dir.mkdir()
    base_kw = dict(
        native_uuid=str(uuid.uuid4()),
        cwd=str(tmp_path),
        model="claude-opus-4-6",
        effort="high",
        system_prompt="sys",
        account=dict(DEFAULT_ACCOUNT),
        environ={"PATH": "/usr/bin"},
    )
    with pytest.raises(ValueError, match="sealed_writer"):
        launch_mod.build_launch(run_dir, sealed_writer=1, **base_kw)  # type: ignore[arg-type]
    with pytest.raises(ValueError, match="sealed_writer"):
        launch_mod.build_launch(run_dir, sealed_writer=True, resume=True, **base_kw)
    with pytest.raises(ValueError, match="sealed_writer"):
        launch_mod.build_launch(run_dir, sealed_writer=True, fork_from=str(uuid.uuid4()), **base_kw)
    with pytest.raises(ValueError, match="sealed_writer"):
        launch_mod.build_launch(run_dir, sealed_writer=True, snapshot_source=str(snap_dir), **base_kw)


def test_build_launch_ordinary_worker_and_manager_unchanged(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cfg_path = _stage_workflowy_config(tmp_path)
    monkeypatch.setattr(workflowy_endpoint, "DEFAULT_OPENCODE_CONFIG", cfg_path)
    monkeypatch.setenv("HOME", str(tmp_path / "home"))

    for role in ("worker", "manager", "manager_sub"):
        rdir = tmp_path / f"ordinary-{role}"
        rdir.mkdir()
        spec = launch_mod.build_launch(
            rdir,
            native_uuid=str(uuid.uuid4()),
            cwd=str(tmp_path),
            model="claude-opus-4-6",
            effort="high",
            system_prompt="ordinary prompt",
            role=role,
            account=dict(DEFAULT_ACCOUNT),
            environ={"PATH": "/usr/bin"},
        )
        assert "sealed_writer" not in spec["safe"]
        assert "output_tokens" not in spec["safe"]
        settings_doc = json.loads((rdir / "settings.json").read_text(encoding="utf-8"))
        assert settings_doc["env"]["CLAUDE_CODE_MAX_OUTPUT_TOKENS"] == "128000"
        mcp_doc = json.loads((rdir / "mcp.json").read_text(encoding="utf-8"))
        assert set(mcp_doc["mcpServers"].keys()) == {"context", "workflowy"}
        assert spec["safe"]["collector_envelope"]["eligible"] is True


# ---------------------------------------------------------------------------
# C2a · Extended Host.launch rowed one-shot sealed Claude writer proofs
# ---------------------------------------------------------------------------


def test_host_launch_sealed_one_shot_writer_over_existing_launch_ipc(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Existing 'launch' IPC verb runs rowed one-shot sealed Claude writer, drains cleanly, never forges close."""
    cfg = _stage_oc_config(tmp_path, monkeypatch)
    monkeypatch.setattr(workflowy_endpoint, "DEFAULT_OPENCODE_CONFIG", tmp_path / "missing.json")
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    eng = _open_full_engine(tmp_path)
    record_file = tmp_path / "child_record.json"
    script = _write_fake_writer_cli(
        tmp_path,
        applied_model="claude-opus-4-6",
        account_email="writer@example.invalid",
        org_uuid="org-uuid-h6",
        assistant_text="Polished summary.",
        result_field="Polished summary.",
        duration_ms=321,
        record_file=record_file,
    )
    h = host_mod.Host(
        root=tmp_path / "host-root",
        socket_path=tmp_path / "host.sock",
        engine_store=eng,
        launch_builder=_real_build_with_fake_cli(script),
        auth_reader=_h6_auth_reader,
        bound_usage_reader=_h6_bound_usage_reader,
        f1_config_path=cfg,
    )

    async def scenario() -> None:
        tail_task = asyncio.create_task(channels.tail_tick(h))
        try:
            resp = await _rpc_over_socketpair(
                h,
                {
                    "method": "launch",
                    "params": {
                        "cwd": str(tmp_path),
                        "model": "anthropic/claude-opus-4-6",
                        "effort": "high",
                        "system_prompt": "EXACT_SYSTEM_PROMPT",
                        "role": "worker",
                        "close_on_done": 1,
                        "sealed_writer": True,
                        "output_tokens": 4096,
                        "one_shot_user": "EXACT_USER_BODY",
                        "start_key": "note-writer:op-001",
                    },
                },
            )
            assert resp["ok"] is True, resp
            res = resp["result"]
            exec_id = res["execution_id"]
            run_dir = Path(res["run_dir"])

            # Standard Host.launch keys + writer_result present.
            assert res["generation"] == 1
            assert res["model"] == "anthropic/claude-opus-4-6"
            assert res["route_supported"] is True
            assert res["pid"] is not None
            assert res["writer_result"] == {
                "text": "Polished summary.",
                "model": "anthropic/claude-opus-4-6",
                "account": REAL_PREFLIGHT["login"],
                "duration_ms": 321,
                "usage": {"input_tokens": 120, "output_tokens": 45},
                "is_error": False,
                "subtype": "success",
            }

            # Snapshot & child env proofs: prompt.md, settings.json['env'], empty mcp.json, user frame on stdin.
            assert (run_dir / "prompt.md").read_text(encoding="utf-8") == "EXACT_SYSTEM_PROMPT"
            settings_doc = json.loads((run_dir / "settings.json").read_text(encoding="utf-8"))
            assert settings_doc["env"]["CLAUDE_CODE_MAX_OUTPUT_TOKENS"] == "4096"
            assert json.loads((run_dir / "mcp.json").read_text(encoding="utf-8")) == {"mcpServers": {}}
            child_rec = json.loads(record_file.read_text(encoding="utf-8"))
            assert child_rec["max_output_tokens_env"] == "4096"
            assert child_rec["execution_id_env"] == exec_id
            user_frames = [m for m in child_rec["received"] if m.get("type") == "user"]
            assert user_frames == [{"type": "user", "message": {"role": "user", "content": "EXACT_USER_BODY"}}]

            # Store proofs: row written via session_writers.start, F5 deadline present, drained==1, NOT forged stopped.
            row = eng.read("SELECT * FROM sessions WHERE id = ?", (exec_id,))[0]
            assert row["engine"] == "claude"
            assert row["role"] == "worker"
            assert row["close_on_done"] == 1
            assert row["program"] is None
            assert row["program_kind"] == "freestanding"
            assert row["requested_model"] == "anthropic/claude-opus-4-6"
            assert row["model"] == "anthropic/claude-opus-4-6"
            assert row["effort"] == "high"
            assert row["run_dir"] == str(run_dir)
            assert row["drained_generation"] == 1
            # Lifecycle [ap:40QKKD] rev 5 §4.3: Start writes live_state='running' and no act stopped this row;
            # the retired birth-time close flag has no writer after step 14 (§2.1 14d).
            assert row["live_state"] == "running"
            assert row["stop_act_generation"] is None
            assert res["writer_result"]["account"] == row["login"]

            sup_rows = eng.read("SELECT * FROM session_supervision WHERE session = ?", (exec_id,))
            assert len(sup_rows) == 1
            assert sup_rows[0]["deadline_n"] >= 1
            assert sup_rows[0]["deadline_id"] is not None

            # Child process is gone and session removed from resident map.
            assert res["native_uuid"] not in h.sessions
        finally:
            tail_task.cancel()
            await asyncio.gather(tail_task, return_exceptions=True)

    try:
        asyncio.run(scenario())
    finally:
        h.close_stores()
        eng.close()


def test_host_launch_sealed_writer_unconfirmed_model_is_none_and_account_is_row_login(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """When get_settings omits applied.model, writer_result.model is None (never from modelUsage); account is sessions.login."""
    cfg = _stage_oc_config(tmp_path, monkeypatch)
    monkeypatch.setattr(workflowy_endpoint, "DEFAULT_OPENCODE_CONFIG", tmp_path / "missing.json")
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    eng = _open_full_engine(tmp_path)
    script = _write_fake_writer_cli(
        tmp_path,
        filename="fake_unconfirmed_model.py",
        assistant_text="From assistant block.",
        result_field=None,
        omit_get_settings_model=True,
    )
    h = host_mod.Host(
        root=tmp_path / "host-root",
        socket_path=tmp_path / "host.sock",
        engine_store=eng,
        launch_builder=_real_build_with_fake_cli(script),
        auth_reader=_h6_auth_reader,
        bound_usage_reader=_h6_bound_usage_reader,
        f1_config_path=cfg,
    )

    async def scenario() -> None:
        tail_task = asyncio.create_task(channels.tail_tick(h))
        try:
            resp = await _rpc_over_socketpair(
                h,
                {
                    "method": "launch",
                    "params": {
                        "cwd": str(tmp_path),
                        "model": "anthropic/claude-opus-4-6",
                        "effort": "high",
                        "system_prompt": "sys",
                        "role": "worker",
                        "close_on_done": 1,
                        "sealed_writer": True,
                        "one_shot_user": "hello",
                    },
                },
            )
            assert resp["ok"] is True, resp
            res = resp["result"]
            exec_id = res["execution_id"]
            row = eng.read("SELECT login, model FROM sessions WHERE id = ?", (exec_id,))[0]
            assert row["model"] is None
            assert res["model"] is None
            wr = res["writer_result"]
            assert wr["text"] == "From assistant block."
            # Fake CLI emitted modelUsage={claude-opus-4-6: ...}, yet model stays None because get_settings did not confirm it.
            assert wr["model"] is None
            # Account comes solely from the sessions row's login verified by X4, never account['label'] or raw email.
            assert wr["account"] == row["login"] == REAL_PREFLIGHT["login"]
        finally:
            tail_task.cancel()
            await asyncio.gather(tail_task, return_exceptions=True)

    try:
        asyncio.run(scenario())
    finally:
        h.close_stores()
        eng.close()


@pytest.mark.parametrize("mismatch_frame", ["assistant", "result"])
def test_one_shot_model_mismatch_clears_returned_confirmation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, mismatch_frame: str
) -> None:
    """A later executed-model mismatch clears both the store and the returned one-shot model."""
    cfg = _stage_oc_config(tmp_path, monkeypatch)
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    eng = _open_full_engine(tmp_path)
    script = _write_fake_writer_cli(
        tmp_path,
        **{f"{mismatch_frame}_model": "claude-sonnet-4-6"},
    )
    h = host_mod.Host(
        root=tmp_path / "host-root",
        socket_path=tmp_path / "host.sock",
        engine_store=eng,
        launch_builder=_real_build_with_fake_cli(script),
        auth_reader=_h6_auth_reader,
        bound_usage_reader=_h6_bound_usage_reader,
        f1_config_path=cfg,
    )

    async def scenario() -> None:
        tail_task = asyncio.create_task(channels.tail_tick(h))
        try:
            result = await h.launch(
                cwd=str(tmp_path),
                model="anthropic/claude-opus-4-6",
                effort="high",
                system_prompt="One-shot model mismatch proof.",
                role="worker",
                close_on_done=1,
                sealed_writer=True,
                one_shot_user="Return one short sentence.",
            )
            row = eng.read(
                "SELECT model, drained_generation FROM sessions WHERE id = ?",
                (result["execution_id"],),
            )[0]
            assert row["model"] is None
            assert row["drained_generation"] == 1
            assert result["model"] is None
            assert result["writer_result"]["model"] is None
        finally:
            tail_task.cancel()
            await asyncio.gather(tail_task, return_exceptions=True)

    try:
        asyncio.run(scenario())
    finally:
        h.close_stores()
        eng.close()


def test_host_launch_sealed_writer_releases_launch_lock_during_turn(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A second Host.launch is NOT blocked by self.launch_lock while a sealed one-shot writer awaits its result."""
    oc_cfg = _stage_oc_config(tmp_path, monkeypatch)
    cfg_path = _stage_workflowy_config(tmp_path)
    monkeypatch.setattr(workflowy_endpoint, "DEFAULT_OPENCODE_CONFIG", cfg_path)
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    eng = _open_full_engine(tmp_path)

    gate_sock = tmp_path / "writer_gate.sock"
    slow_script = _write_fake_writer_cli(
        tmp_path,
        filename="fake_slow_writer.py",
        assistant_text="Slow writer done.",
        result_field="Slow writer done.",
        gate_sock=gate_sock,
    )
    ordinary_script = _write_fake_writer_cli(
        tmp_path,
        filename="fake_ordinary.py",
    )

    def _dispatch_builder(
        session_dir: Path,
        *,
        native_uuid: str,
        cwd: str,
        model: str,
        effort: str,
        system_prompt: str,
        resume: bool = False,
        generation: int = 1,
        sealed_writer: bool = False,
        output_tokens: int | None = None,
    ) -> dict[str, Any]:
        target_script = slow_script if sealed_writer else ordinary_script
        return _real_build_with_fake_cli(target_script)(
            session_dir,
            native_uuid=native_uuid,
            cwd=cwd,
            model=model,
            effort=effort,
            system_prompt=system_prompt,
            resume=resume,
            generation=generation,
            sealed_writer=sealed_writer,
            output_tokens=output_tokens,
        )

    h = host_mod.Host(
        root=tmp_path / "host-root",
        socket_path=tmp_path / "host.sock",
        engine_store=eng,
        launch_builder=_dispatch_builder,
        auth_reader=_h6_auth_reader,
        bound_usage_reader=_h6_bound_usage_reader,
        f1_config_path=oc_cfg,
    )

    async def scenario() -> None:
        child_in_turn = asyncio.Event()
        release_child = asyncio.Event()

        async def _gate_client(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
            try:
                line = await reader.readline()
                if line.strip() == b"ready":
                    child_in_turn.set()
                await release_child.wait()
                writer.write(b"go\n")
                await writer.drain()
            finally:
                writer.close()

        gate_server = await asyncio.start_unix_server(_gate_client, path=str(gate_sock))
        tail_task = asyncio.create_task(channels.tail_tick(h))
        try:
            writer_task = asyncio.create_task(
                _rpc_over_socketpair(
                    h,
                    {
                        "method": "launch",
                        "params": {
                            "cwd": str(tmp_path),
                            "model": "anthropic/claude-opus-4-6",
                            "effort": "high",
                            "system_prompt": "sys1",
                            "role": "worker",
                            "close_on_done": 1,
                            "sealed_writer": True,
                            "one_shot_user": "hold on gate",
                        },
                    },
                )
            )
            # Event-driven synchronization: fail immediately if writer_task finishes early instead of hanging.
            ready_wait = asyncio.create_task(child_in_turn.wait())
            done, _ = await asyncio.wait([writer_task, ready_wait], return_when=asyncio.FIRST_COMPLETED)
            if writer_task in done:
                ready_wait.cancel()
                raise AssertionError(f"writer_task finished before entering turn gate: {writer_task.result()!r}")
            assert not writer_task.done()

            # Launch a second ordinary session while writer #1 is mid-turn: MUST NOT block on self.launch_lock!
            resp2 = await _rpc_over_socketpair(
                h,
                {
                    "method": "launch",
                    "params": {
                        "cwd": str(tmp_path),
                        "model": "anthropic/claude-opus-4-6",
                        "effort": "high",
                        "system_prompt": "sys2",
                        "role": "worker",
                        "close_on_done": 0,
                    },
                },
            )
            assert resp2["ok"] is True, resp2
            assert not writer_task.done()

            # Unblock writer #1 and verify completion.
            release_child.set()
            resp1 = await writer_task
            assert resp1["ok"] is True, resp1
            assert resp1["result"]["writer_result"]["text"] == "Slow writer done."

            # Cleanly stop ordinary session #2.
            sid2 = resp2["result"]["native_uuid"]
            exec2 = resp2["result"]["execution_id"]
            sess2 = h.sessions.get(sid2)
            await h.stop_session(exec2, 1, witness=resp2["result"]["process_witness"], reason="close")
            if sess2 is not None:
                await sess2.drained_event.wait()
        finally:
            release_child.set()
            gate_server.close()
            await gate_server.wait_closed()
            tail_task.cancel()
            await asyncio.gather(tail_task, return_exceptions=True)

    try:
        asyncio.run(scenario())
    finally:
        h.close_stores()
        eng.close()


def test_host_launch_sealed_writer_crash_and_error_and_empty_text(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Crash before result, is_error=True, and empty text all fail loudly with extra['execution_id'] and drain."""
    cfg = _stage_oc_config(tmp_path, monkeypatch)
    monkeypatch.setattr(workflowy_endpoint, "DEFAULT_OPENCODE_CONFIG", tmp_path / "missing.json")
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    eng = _open_full_engine(tmp_path)

    cases = [
        ("crash", {"crash_before_result": True}, "writer_exited_before_result"),
        ("err", {"is_error": True, "subtype": "error_during_execution", "result_field": "rate failed"}, "claude_writer_error"),
        ("empty", {"is_error": False, "subtype": "success", "assistant_text": "", "result_field": "   "}, "claude_empty_text"),
    ]

    for label, kwargs, expected_code in cases:
        script = _write_fake_writer_cli(tmp_path, filename=f"fake_{label}.py", **kwargs)
        h = host_mod.Host(
            root=tmp_path / f"host-{label}",
            socket_path=tmp_path / f"host-{label}.sock",
            engine_store=eng,
            launch_builder=_real_build_with_fake_cli(script),
            auth_reader=_h6_auth_reader,
            bound_usage_reader=_h6_bound_usage_reader,
            f1_config_path=cfg,
        )

        async def _run() -> None:
            tail_task = asyncio.create_task(channels.tail_tick(h))
            try:
                uid = str(uuid.uuid4())
                expected_eid = f"cc-{uid}"
                resp = await _rpc_over_socketpair(
                    h,
                    {
                        "method": "launch",
                        "params": {
                            "native_uuid": uid,
                            "cwd": str(tmp_path),
                            "model": "anthropic/claude-opus-4-6",
                            "effort": "high",
                            "system_prompt": "sys",
                            "role": "worker",
                            "close_on_done": 1,
                            "sealed_writer": True,
                            "one_shot_user": "write",
                        },
                    },
                )
                assert resp["ok"] is False, (label, resp)
                assert resp["code"] == expected_code, (label, resp)
                extra = resp.get("error_object", {}).get("extra") or resp.get("extra") or {}
                assert extra.get("execution_id") == expected_eid, (label, resp)
                assert extra.get("generation") == 1

                # Lifecycle [ap:40QKKD] rev 5 §4.1/§4.2: a writer that failed after it ran is the host's engine
                # stop, not a Core stop act; no stop act is recorded for it (§3.2 reconciliation catches up).
                row = eng.read("SELECT drained_generation, stop_act_generation FROM sessions WHERE id = ?", (expected_eid,))[0]
                assert row["drained_generation"] == 1
                assert row["stop_act_generation"] is None
                assert uid not in h.sessions
            finally:
                tail_task.cancel()
                await asyncio.gather(tail_task, return_exceptions=True)

        try:
            asyncio.run(_run())
        finally:
            h.close_stores()

    eng.close()


def test_host_launch_sealed_writer_invalid_args_refused_before_store_or_spawn(tmp_path: Path) -> None:
    """Every invalid sealed_writer/IPC parameter combination refuses invalid_argument with 0 sessions written."""
    eng = _open_full_engine(tmp_path)
    spawned: list[bool] = []
    h = host_mod.Host(
        root=tmp_path / "host-root",
        socket_path=tmp_path / "host.sock",
        engine_store=eng,
        launch_builder=lambda *a, **kw: (spawned.append(True), {})[1],
        auth_reader=_h6_auth_reader,
        bound_usage_reader=_h6_bound_usage_reader,
    )

    base = {
        "cwd": str(tmp_path),
        "model": "anthropic/claude-opus-4-6",
        "effort": "high",
        "system_prompt": "sys",
        "role": "worker",
        "close_on_done": 1,
        "sealed_writer": True,
        "one_shot_user": "hello",
    }
    bad_param_sets: list[dict[str, Any]] = [
        {**base, "one_shot_user": None},
        {**base, "one_shot_user": "   "},
        {**base, "role": "manager"},
        {**base, "close_on_done": 0},
        {**base, "close_on_done": True},
        {**base, "program": "[ap:T9Z3NQ]"},
        {**base, "seat": "role:desk"},
        {**base, "parent": "cc-11111111-1111-1111-1111-111111111111"},
        {**base, "sealed_writer": False, "one_shot_user": "forbidden"},
        {**base, "output_tokens": 0},
        {**base, "output_tokens": True},
        {**base, "start_key": "   "},
        {**base, "attested_peer": "job:oc-optimizer"},
        {**base, "auto_initialize": False},
        {**base, "preflight": dict(REAL_PREFLIGHT)},
        {**base, "account": dict(DEFAULT_ACCOUNT)},
    ]

    async def scenario() -> None:
        for params in bad_param_sets:
            resp = await _rpc_over_socketpair(h, {"method": "launch", "params": params})
            assert resp["ok"] is False, params
            assert resp["code"] == "invalid_argument", (params, resp)

    try:
        asyncio.run(scenario())
        assert eng.read("SELECT COUNT(*) AS n FROM sessions")[0]["n"] == 0
        assert spawned == []
    finally:
        h.close_stores()
        eng.close()


# ---------------------------------------------------------------------------
# C2b · Claude native delete-guard call_id + I-3 denial notice proofs
# ---------------------------------------------------------------------------


def _make_session_for_delete_guard(
    tmp_path: Path,
    *,
    eng: EngineStore,
    binding: str | None = "secret-binding-h6",
) -> tuple[host_mod.Host, host_mod.NativeSession, list[dict[str, Any]]]:
    sid = str(uuid.uuid4())
    exec_id = f"cc-{sid}"
    binding_hash = hashlib.sha256(binding.encode("utf-8")).hexdigest() if binding is not None else None
    with eng.write("state") as tx:
        if tx.execute("SELECT 1 FROM sessions WHERE id = 'mgr-h6'").fetchone() is None:
            tx.execute(
                "INSERT INTO sessions (id, engine, role, seat, seat_number, holds_seat, covered_seq, close_on_done) "
                "VALUES ('mgr-h6', 'opencode', 'manager', 'role:primary', 1, 1, 0, 0)"
            )
        if tx.execute("SELECT 1 FROM sessions WHERE id = 'desk-h6'").fetchone() is None:
            tx.execute(
                "INSERT INTO sessions (id, engine, role, seat, seat_number, holds_seat, covered_seq, close_on_done) "
                "VALUES ('desk-h6', 'opencode', 'standing', 'role:desk', 1, 1, 0, 0)"
            )
        tx.execute(
            "INSERT INTO sessions ("
            "  id, engine, role, generation, binding_sha256, holds_seat, covered_seq, close_on_done"
            ") VALUES (?, 'claude', 'worker', 1, ?, 0, 0, 0)",
            (exec_id, binding_hash),
        )
    set_delete_guard_mode(eng, mode="enforce", expected_version=0, caller="mgr-h6", env={}, now=100.0)

    h = host_mod.Host(
        root=tmp_path / "host-dg",
        socket_path=tmp_path / "host-dg.sock",
        engine_store=eng,
    )
    sess = host_mod.NativeSession(
        h,
        sid=sid,
        execution_id=exec_id,
        generation=1,
        process=None,  # type: ignore[arg-type]
        spool_path=str(tmp_path / "stdout.bin"),
        run_dir=str(tmp_path),
        binding=binding,
        input_stream_known=True,
    )
    enqueued: list[dict[str, Any]] = []

    def _capture_raw(data: bytes, kind: str, detail: dict[str, Any] | None = None) -> None:
        enqueued.append({"kind": kind, "detail": detail or {}, "frame": json.loads(data.decode("utf-8"))})

    sess._enqueue_raw = _capture_raw  # type: ignore[method-assign]
    return h, sess, enqueued


def test_claude_delete_guard_pretooluse_and_can_use_tool_denial_notices(tmp_path: Path) -> None:
    """PreToolUse and can_use_tool Bash denials commit call_id-keyed I-3 notices to role:desk."""
    eng = _open_full_engine(tmp_path)
    h, sess, enqueued = _make_session_for_delete_guard(tmp_path, eng=eng)
    try:
        exec_id = sess.execution_id

        def _pretool_event(rid: str, tool_use_id: str | None, cmd: str = 'rm -rf "$HOME"') -> dict[str, Any]:
            req: dict[str, Any] = {
                "subtype": "hook_callback",
                "callback_id": host_mod.ROOT_SEARCH_HOOK,
                "input": {
                    "hook_event_name": "PreToolUse",
                    "session_id": sess.sid,
                    "tool_name": "Bash",
                    "tool_input": {"command": cmd},
                    "cwd": str(tmp_path),
                },
            }
            if tool_use_id is not None:
                req["tool_use_id"] = tool_use_id
            return {"type": "control_request", "request_id": rid, "request": req}

        # (a) PreToolUse with tool_use_id="toolu_123" denies AND commits ONE notice keyed delete-guard:<eid>:toolu_123.
        asyncio.run(sess._handle_hook_callback(_pretool_event("req-1", "toolu_123")))
        assert len(enqueued) == 1
        hook_out = enqueued[-1]["frame"]["response"]["response"]["hookSpecificOutput"]
        assert hook_out["permissionDecision"] == "deny"

        key1 = f"delete-guard:{exec_id}:toolu_123"
        row1 = Room.over(eng).message_by_key(key1)
        assert row1["ok"] is True
        assert row1["data"]["kind"] == "notice"
        assert row1["data"]["to"] == "role:desk"
        assert row1["data"]["sender"] == exec_id

        # (b) Retrying identical tool_use_id is idempotent (still 1 row); new tool_use_id creates a 2nd notice.
        asyncio.run(sess._handle_hook_callback(_pretool_event("req-1b", "toolu_123")))
        rows_after_dup = eng.read(
            "SELECT id, key, sender FROM messages WHERE key LIKE ? ORDER BY id ASC",
            (f"delete-guard:{exec_id}:%",),
        )
        assert len(rows_after_dup) == 1

        asyncio.run(sess._handle_hook_callback(_pretool_event("req-2", "toolu_456")))
        rows_after_new = eng.read(
            "SELECT id, key, sender FROM messages WHERE key LIKE ? ORDER BY id ASC",
            (f"delete-guard:{exec_id}:%",),
        )
        assert len(rows_after_new) == 2
        assert {r["key"] for r in rows_after_new} == {
            f"delete-guard:{exec_id}:toolu_123",
            f"delete-guard:{exec_id}:toolu_456",
        }

        # (c) can_use_tool for unhooked tool_use_id="toolu_789" denies AND commits notice.
        can_req = {
            "type": "control_request",
            "request_id": "req-3",
            "request": {
                "subtype": "can_use_tool",
                "tool_name": "Bash",
                "tool_use_id": "toolu_789",
                "input": {"command": 'rm -rf "$HOME"'},
            },
        }
        asyncio.run(sess._handle_control_request(can_req, json.dumps(can_req)))
        assert enqueued[-1]["frame"]["response"]["response"]["behavior"] == "deny"
        row3 = Room.over(eng).message_by_key(f"delete-guard:{exec_id}:toolu_789")
        assert row3["ok"] is True
        assert row3["data"]["sender"] == exec_id

        # (d) Missing tool_use_id still denies on both hooks without hashing command text or writing any notice.
        before_count = eng.read("SELECT COUNT(*) AS n FROM messages")[0]["n"]
        asyncio.run(sess._handle_hook_callback(_pretool_event("req-4", None)))
        assert enqueued[-1]["frame"]["response"]["response"]["hookSpecificOutput"]["permissionDecision"] == "deny"

        can_missing = {
            "type": "control_request",
            "request_id": "req-5",
            "request": {
                "subtype": "can_use_tool",
                "tool_name": "Bash",
                "input": {"command": 'rm -rf "$HOME"'},
            },
        }
        asyncio.run(sess._handle_control_request(can_missing, json.dumps(can_missing)))
        assert enqueued[-1]["frame"]["response"]["response"]["behavior"] == "deny"
        assert eng.read("SELECT COUNT(*) AS n FROM messages")[0]["n"] == before_count
    finally:
        h.close_stores()
        eng.close()


def test_claude_delete_guard_managed_store_denies_without_desk_notice_on_both_hooks(tmp_path: Path) -> None:
    """Claude PreToolUse and can_use_tool deny managed_home_rel with purge hint and 0 Desk notices while rm -rf $HOME still notifies."""
    eng = _open_full_engine(tmp_path)
    h, sess, enqueued = _make_session_for_delete_guard(tmp_path, eng=eng)
    try:
        exec_id = sess.execution_id
        managed_cmd = f'rm -rf "{Path.home()}/.local/state/opencode-companion/claude-headless/run-1"'

        # (a) PreToolUse on managed claude-headless path: denies with purge hint and zero Desk notices.
        pre_ev = {
            "type": "control_request",
            "request_id": "req-mgd-pre",
            "request": {
                "subtype": "hook_callback",
                "callback_id": host_mod.ROOT_SEARCH_HOOK,
                "tool_use_id": "toolu_claude_mgd_pre",
                "input": {
                    "hook_event_name": "PreToolUse",
                    "session_id": sess.sid,
                    "tool_name": "Bash",
                    "tool_input": {"command": managed_cmd},
                    "cwd": str(tmp_path),
                },
            },
        }
        asyncio.run(sess._handle_hook_callback(pre_ev))
        hook_out = enqueued[-1]["frame"]["response"]["response"]["hookSpecificOutput"]
        assert hook_out["permissionDecision"] == "deny"
        assert "oc.sh history purge --key K [--apply]" in hook_out["permissionDecisionReason"]
        assert "oc.sh backup decide" not in hook_out["permissionDecisionReason"]
        assert 'oc.sh ask "role:desk"' not in hook_out["permissionDecisionReason"]
        assert eng.read("SELECT COUNT(*) AS n FROM messages WHERE key LIKE 'delete-guard:%'")[0]["n"] == 0

        # (b) can_use_tool on managed claude-headless path: denies with purge hint and zero Desk notices.
        can_ev = {
            "type": "control_request",
            "request_id": "req-mgd-can",
            "request": {
                "subtype": "can_use_tool",
                "tool_name": "Bash",
                "tool_use_id": "toolu_claude_mgd_can",
                "input": {"command": managed_cmd},
            },
        }
        asyncio.run(sess._handle_control_request(can_ev, json.dumps(can_ev)))
        can_resp = enqueued[-1]["frame"]["response"]["response"]
        assert can_resp["behavior"] == "deny"
        assert "oc.sh history purge --key K [--apply]" in can_resp["message"]
        assert "oc.sh backup decide" not in can_resp["message"]
        assert 'oc.sh ask "role:desk"' not in can_resp["message"]
        assert eng.read("SELECT COUNT(*) AS n FROM messages WHERE key LIKE 'delete-guard:%'")[0]["n"] == 0

        # (c) Control: rm -rf "$HOME" still denies AND commits its Desk notice.
        home_ev = {
            "type": "control_request",
            "request_id": "req-home-ctrl",
            "request": {
                "subtype": "hook_callback",
                "callback_id": host_mod.ROOT_SEARCH_HOOK,
                "tool_use_id": "toolu_claude_home_ctrl",
                "input": {
                    "hook_event_name": "PreToolUse",
                    "session_id": sess.sid,
                    "tool_name": "Bash",
                    "tool_input": {"command": 'rm -rf "$HOME"'},
                    "cwd": str(tmp_path),
                },
            },
        }
        asyncio.run(sess._handle_hook_callback(home_ev))
        assert enqueued[-1]["frame"]["response"]["response"]["hookSpecificOutput"]["permissionDecision"] == "deny"
        rows = eng.read("SELECT key, sender, \"to\" FROM messages WHERE key LIKE 'delete-guard:%' ORDER BY id ASC")
        assert len(rows) == 1
        assert rows[0]["key"] == f"delete-guard:{exec_id}:toolu_claude_home_ctrl"
        assert rows[0]["sender"] == exec_id
        assert rows[0]["to"] == "role:desk"
    finally:
        h.close_stores()
        eng.close()


def test_claude_delete_guard_notice_failure_never_overturns_denial(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Neither I-3 refusal (missing binding on adopted session) nor SQLite error overturns a delete denial."""
    eng = _open_full_engine(tmp_path)
    # 1. Adopted generation without binding token: check_caller refuses binding_mismatch, denial still stands.
    h, sess, enqueued = _make_session_for_delete_guard(tmp_path, eng=eng, binding=None)
    try:
        ev = {
            "type": "control_request",
            "request_id": "req-adopted",
            "request": {
                "subtype": "hook_callback",
                "callback_id": host_mod.ROOT_SEARCH_HOOK,
                "tool_use_id": "toolu_adopted",
                "input": {
                    "hook_event_name": "PreToolUse",
                    "session_id": sess.sid,
                    "tool_name": "Bash",
                    "tool_input": {"command": 'rm -rf "$HOME"'},
                    "cwd": str(tmp_path),
                },
            },
        }
        asyncio.run(sess._handle_hook_callback(ev))
        assert enqueued[-1]["frame"]["response"]["response"]["hookSpecificOutput"]["permissionDecision"] == "deny"
        assert eng.read("SELECT COUNT(*) AS n FROM messages")[0]["n"] == 0

        # 2. Hard SQLite failure inside send_denial_notice still preserves can_use_tool denial.
        def _boom(*args: Any, **kwargs: Any) -> dict[str, Any]:
            raise sqlite3.OperationalError("database is locked")

        monkeypatch.setattr(oc_delete_guard, "send_denial_notice", _boom)
        can_ev = {
            "type": "control_request",
            "request_id": "req-sql-err",
            "request": {
                "subtype": "can_use_tool",
                "tool_name": "Bash",
                "tool_use_id": "toolu_sql_err",
                "input": {"command": 'rm -rf "$HOME"'},
            },
        }
        asyncio.run(sess._handle_control_request(can_ev, json.dumps(can_ev)))
        assert enqueued[-1]["frame"]["response"]["response"]["behavior"] == "deny"
    finally:
        h.close_stores()
        eng.close()


# ---------------------------------------------------------------------------
# H6 Leg 2a · F1 X4 one-shape call & reply proofs (no inspect probe, no cascade)
# ---------------------------------------------------------------------------

_X4_TEST_OVERRIDE: Any = None


def _make_f1_with_x4_override(ctx: Any) -> dict[str, Any]:
    """Real importable factory (zero fake sys.modules) preserving F1 X1/X3/X13/X15 while swapping X4."""
    hooks = login_fillers.build_fillers(ctx)
    assert _X4_TEST_OVERRIDE is not None
    hooks["X4"] = _X4_TEST_OVERRIDE
    return hooks


def _stage_f1_x4_override_toml(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, x4_fn: Any) -> Path:
    from engine import identity as engine_identity

    monkeypatch.setattr(sys.modules[__name__], "_X4_TEST_OVERRIDE", x4_fn)
    cfg = tmp_path / "field_ownership_x4_test.toml"
    cfg.write_text(
        '[[extension_fillers]]\n'
        'piece = "F1"\n'
        f'factory = "{__name__}:_make_f1_with_x4_override"\n'
        'interfaces = ["X1", "X3", "X4", "X13", "X15"]\n'
        'store_modules = []\n\n'
        '[[message_key_families]]\n'
        'piece = "F1"\n'
        'prefixes = ["claude-refusal:"]\n',
        encoding="utf-8",
    )
    monkeypatch.setattr(engine_identity, "DEFAULT_OWNERSHIP_CONFIG", cfg)
    return cfg


def _write_wrong_reply_shape_cli(
    tmp_path: Path,
    *,
    filename: str = "fake_wrong_reply_shape.py",
    applied_model: str = "claude-opus-4-6",
    account_email: str = WRITER_EMAIL,
    org_uuid: str = "org-uuid-h6",
) -> Path:
    """Emit a single-wrapped initialize control_response (missing nested 'response' body)."""
    script = tmp_path / filename
    script.write_text(
        "import json, sys\n"
        f"MODEL = {applied_model!r}\n"
        f"EMAIL = {account_email!r}\n"
        f"ORG_UUID = {org_uuid!r}\n"
        "print(json.dumps({'type': 'system', 'subtype': 'init', 'model': MODEL}), flush=True)\n"
        "for line in sys.stdin:\n"
        "    line = line.strip()\n"
        "    if not line:\n"
        "        continue\n"
        "    msg = json.loads(line)\n"
        "    if msg.get('type') == 'control_request':\n"
        "        rid = msg['request_id']\n"
        "        sub = msg['request']['subtype']\n"
        "        if sub == 'initialize':\n"
        "            # Wrong shape: account/org placed directly on control_response.response (no inner response).\n"
        "            print(json.dumps({'type': 'control_response', 'response': {\n"
        "                'subtype': 'success',\n"
        "                'request_id': rid,\n"
        "                'account': {'email': EMAIL},\n"
        "                'stored_login_organization_uuid': ORG_UUID,\n"
        "            }}), flush=True)\n"
        "        elif sub == 'get_settings':\n"
        "            body = {'applied': {'model': MODEL, 'effort': 'high'}, 'errors': [], 'withheld': False, 'apiProvider': 'firstParty'}\n"
        "            print(json.dumps({'type': 'control_response', 'response': {'subtype': 'success', 'request_id': rid, 'response': body}}), flush=True)\n",
        encoding="utf-8",
    )
    return script


def test_host_initialize_calls_real_f1_x4_with_expected_identity_scope_and_body(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Real-config sealed-writer launch calls F1 X4 with expected_identity, expected_scope, and unwrapped body."""
    cfg = _stage_oc_config(tmp_path, monkeypatch)
    monkeypatch.setattr(workflowy_endpoint, "DEFAULT_OPENCODE_CONFIG", tmp_path / "missing.json")
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    eng = _open_full_engine(tmp_path)

    real_build_fillers = login_fillers.build_fillers
    x4_calls: list[dict[str, Any]] = []

    def _spying_build_fillers(ctx: Any) -> dict[str, Any]:
        hooks = real_build_fillers(ctx)
        real_x4 = hooks["X4"]

        def _spy_x4(
            tx: Any = None,
            *,
            phase: str = "initialize",
            session: str | None = None,
            generation: int | None = None,
            expected_identity: str | None = None,
            expected_scope: str | None = None,
            reply: Any = None,
            exclude_message_id: int | None = None,
        ) -> dict[str, Any]:
            x4_calls.append(
                {
                    "phase": phase,
                    "session": session,
                    "generation": generation,
                    "expected_identity": expected_identity,
                    "expected_scope": expected_scope,
                    "reply": reply,
                    "exclude_message_id": exclude_message_id,
                }
            )
            return real_x4(
                tx,
                phase=phase,
                session=session,
                generation=generation,
                expected_identity=expected_identity,
                expected_scope=expected_scope,
                reply=reply,
                exclude_message_id=exclude_message_id,
            )

        hooks["X4"] = _spy_x4
        return hooks

    monkeypatch.setattr(login_fillers, "build_fillers", _spying_build_fillers)

    ok_script = _write_fake_writer_cli(
        tmp_path,
        filename="fake_x4_ok.py",
        account_email=WRITER_EMAIL,
        org_uuid="org-uuid-h6",
        assistant_text="Verified X4.",
        result_field="Verified X4.",
    )
    bad_org_script = _write_fake_writer_cli(
        tmp_path,
        filename="fake_x4_bad_org.py",
        account_email=WRITER_EMAIL,
        org_uuid="org-WRONG",
        assistant_text="Should never run.",
        result_field="Should never run.",
    )

    h_ok = host_mod.Host(
        root=tmp_path / "host-x4-ok",
        socket_path=tmp_path / "host-x4-ok.sock",
        engine_store=eng,
        launch_builder=_real_build_with_fake_cli(ok_script),
        auth_reader=_h6_auth_reader,
        bound_usage_reader=_h6_bound_usage_reader,
        f1_config_path=cfg,
    )
    h_bad = host_mod.Host(
        root=tmp_path / "host-x4-bad",
        socket_path=tmp_path / "host-x4-bad.sock",
        engine_store=eng,
        launch_builder=_real_build_with_fake_cli(bad_org_script),
        auth_reader=_h6_auth_reader,
        bound_usage_reader=_h6_bound_usage_reader,
        f1_config_path=cfg,
    )

    async def scenario() -> None:
        t1 = asyncio.create_task(channels.tail_tick(h_ok))
        t2 = asyncio.create_task(channels.tail_tick(h_bad))
        try:
            # 1. Matching real-config sealed-writer launch passes both expectations and exact unwrapped body.
            resp_ok = await _rpc_over_socketpair(
                h_ok,
                {
                    "method": "launch",
                    "params": {
                        "cwd": str(tmp_path),
                        "model": "anthropic/claude-opus-4-6",
                        "effort": "high",
                        "system_prompt": "sys",
                        "role": "worker",
                        "close_on_done": 1,
                        "sealed_writer": True,
                        "output_tokens": 2048,
                        "one_shot_user": "verify x4",
                    },
                },
            )
            assert resp_ok["ok"] is True, resp_ok
            exec_ok = resp_ok["result"]["execution_id"]
            assert len(x4_calls) == 1
            assert x4_calls[0] == {
                "phase": "initialize",
                "session": exec_ok,
                "generation": 1,
                "expected_identity": REAL_PREFLIGHT["login"],
                "expected_scope": REAL_PREFLIGHT["login_scope"],
                "reply": {
                    "account": {"email": WRITER_EMAIL},
                    "stored_login_organization_uuid": "org-uuid-h6",
                },
                "exclude_message_id": None,
            }

            # 2. Mismatched org_uuid is refused by real F1 X4 with initialize_org_mismatch and failed-start close.
            uid_bad = str(uuid.uuid4())
            exec_bad = f"cc-{uid_bad}"
            resp_bad = await _rpc_over_socketpair(
                h_bad,
                {
                    "method": "launch",
                    "params": {
                        "native_uuid": uid_bad,
                        "cwd": str(tmp_path),
                        "model": "anthropic/claude-opus-4-6",
                        "effort": "high",
                        "system_prompt": "sys",
                        "role": "worker",
                        "close_on_done": 1,
                        "sealed_writer": True,
                        "one_shot_user": "should fail x4",
                    },
                },
            )
            assert resp_bad["ok"] is False, resp_bad
            assert resp_bad["code"] == "initialize_org_mismatch", resp_bad
            # Lifecycle [ap:40QKKD] rev 5 §4.1/§5.3: the host's failed-start stop is Core mark_stopped(cause='act')
            # by 'claude-host' (session_writers.close_failed_start), replacing the retired close flag.
            row_bad = eng.read(
                "SELECT live_state, stop_act_generation, drained_generation FROM sessions WHERE id = ?",
                (exec_bad,),
            )[0]
            assert (row_bad["live_state"], row_bad["stop_act_generation"]) == ("stopped", 1)
            assert row_bad["drained_generation"] == 1
        finally:
            t1.cancel()
            t2.cancel()
            await asyncio.gather(t1, t2, return_exceptions=True)

    try:
        asyncio.run(scenario())
    finally:
        h_ok.close_stores()
        h_bad.close_stores()
        eng.close()


def test_host_initialize_x4_wrong_signature_double_fails_loudly(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An X4 double omitting expected_identity/expected_scope raises TypeError instead of being probed/tolerated."""
    oc_cfg = _stage_oc_config(tmp_path, monkeypatch)
    cfg_path = _stage_workflowy_config(tmp_path)
    monkeypatch.setattr(workflowy_endpoint, "DEFAULT_OPENCODE_CONFIG", cfg_path)
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    entered: list[dict[str, Any]] = []

    def _wrong_sig_x4(tx: Any, *, phase: str, session: str, generation: int, reply: Any = None) -> None:
        entered.append({"phase": phase, "session": session, "generation": generation, "reply": reply})

    _stage_f1_x4_override_toml(tmp_path, monkeypatch, _wrong_sig_x4)
    eng = _open_full_engine(tmp_path)
    script = _write_fake_writer_cli(tmp_path, filename="fake_x4_sig.py")
    h = host_mod.Host(
        root=tmp_path / "host-x4-sig",
        socket_path=tmp_path / "host-x4-sig.sock",
        engine_store=eng,
        launch_builder=_real_build_with_fake_cli(script),
        auth_reader=_h6_auth_reader,
        bound_usage_reader=_h6_bound_usage_reader,
        f1_config_path=oc_cfg,
    )

    async def scenario() -> None:
        tail_task = asyncio.create_task(channels.tail_tick(h))
        try:
            # 1. Direct Host.launch(..., await_confirmation=True) raises TypeError loudly.
            uid1 = str(uuid.uuid4())
            exec1 = f"cc-{uid1}"
            with pytest.raises(TypeError, match="expected_identity"):
                await h.launch(
                    native_uuid=uid1,
                    cwd=str(tmp_path),
                    model="anthropic/claude-opus-4-6",
                    effort="high",
                    system_prompt="sys",
                    role="worker",
                    await_confirmation=True,
                )
            sess1 = h.sessions.get(uid1)
            if sess1 is not None:
                await sess1.drained_event.wait()
            assert entered == []
            row1 = eng.read("SELECT live_state, stop_act_generation, drained_generation FROM sessions WHERE id = ?", (exec1,))[0]
            assert (row1["live_state"], row1["stop_act_generation"]) == ("stopped", 1)  # Lifecycle [ap:40QKKD] rev 5 §4.1: failed start is Core mark_stopped(cause='act').
            assert row1["drained_generation"] == 1

            # 2. Sealed-writer IPC launch also fails loudly with initialize_failed naming TypeError.
            uid2 = str(uuid.uuid4())
            exec2 = f"cc-{uid2}"
            resp = await _rpc_over_socketpair(
                h,
                {
                    "method": "launch",
                    "params": {
                        "native_uuid": uid2,
                        "cwd": str(tmp_path),
                        "model": "anthropic/claude-opus-4-6",
                        "effort": "high",
                        "system_prompt": "sys",
                        "role": "worker",
                        "close_on_done": 1,
                        "sealed_writer": True,
                        "one_shot_user": "hello",
                    },
                },
            )
            assert resp["ok"] is False, resp
            assert resp["code"] == "initialize_failed", resp
            assert "TypeError" in resp["message"], resp
            assert "expected_identity" in resp["message"], resp
            assert entered == []
            row2 = eng.read("SELECT live_state, stop_act_generation, drained_generation FROM sessions WHERE id = ?", (exec2,))[0]
            assert (row2["live_state"], row2["stop_act_generation"]) == ("stopped", 1)  # Lifecycle [ap:40QKKD] rev 5 §4.1: failed start is Core mark_stopped(cause='act').
            assert row2["drained_generation"] == 1
        finally:
            tail_task.cancel()
            await asyncio.gather(tail_task, return_exceptions=True)

    try:
        asyncio.run(scenario())
    finally:
        h.close_stores()
        eng.close()


def test_host_initialize_x4_wrong_reply_shape_fails_loudly(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A single-wrapped or flat initialize reply fails loudly with KeyError instead of cascading."""
    oc_cfg = _stage_oc_config(tmp_path, monkeypatch)
    cfg_path = _stage_workflowy_config(tmp_path)
    monkeypatch.setattr(workflowy_endpoint, "DEFAULT_OPENCODE_CONFIG", cfg_path)
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    eng = _open_full_engine(tmp_path)
    bad_reply_script = _write_wrong_reply_shape_cli(tmp_path)

    # 1. With REAL config/field_ownership.toml F1 X4: single-wrapped reply raises KeyError('response').
    h_real = host_mod.Host(
        root=tmp_path / "host-bad-reply-real",
        socket_path=tmp_path / "host-bad-reply-real.sock",
        engine_store=eng,
        launch_builder=_real_build_with_fake_cli(bad_reply_script),
        auth_reader=_h6_auth_reader,
        bound_usage_reader=_h6_bound_usage_reader,
        f1_config_path=oc_cfg,
    )

    async def scenario_real() -> None:
        tail_task = asyncio.create_task(channels.tail_tick(h_real))
        try:
            uid1 = str(uuid.uuid4())
            exec1 = f"cc-{uid1}"
            with pytest.raises(KeyError, match="response"):
                await h_real.launch(
                    native_uuid=uid1,
                    cwd=str(tmp_path),
                    model="anthropic/claude-opus-4-6",
                    effort="high",
                    system_prompt="sys",
                    role="worker",
                    await_confirmation=True,
                )
            sess1 = h_real.sessions.get(uid1)
            if sess1 is not None:
                await sess1.drained_event.wait()
            row1 = eng.read("SELECT live_state, stop_act_generation, drained_generation FROM sessions WHERE id = ?", (exec1,))[0]
            assert (row1["live_state"], row1["stop_act_generation"]) == ("stopped", 1)  # Lifecycle [ap:40QKKD] rev 5 §4.1: failed start is Core mark_stopped(cause='act').
            assert row1["drained_generation"] == 1

            uid2 = str(uuid.uuid4())
            exec2 = f"cc-{uid2}"
            resp = await _rpc_over_socketpair(
                h_real,
                {
                    "method": "launch",
                    "params": {
                        "native_uuid": uid2,
                        "cwd": str(tmp_path),
                        "model": "anthropic/claude-opus-4-6",
                        "effort": "high",
                        "system_prompt": "sys",
                        "role": "worker",
                        "close_on_done": 1,
                        "sealed_writer": True,
                        "one_shot_user": "hello",
                    },
                },
            )
            assert resp["ok"] is False, resp
            assert resp["code"] == "initialize_failed", resp
            assert "KeyError" in resp["message"], resp
            assert "response" in resp["message"], resp
            row2 = eng.read("SELECT live_state, stop_act_generation, drained_generation FROM sessions WHERE id = ?", (exec2,))[0]
            assert (row2["live_state"], row2["stop_act_generation"]) == ("stopped", 1)  # Lifecycle [ap:40QKKD] rev 5 §4.1: failed start is Core mark_stopped(cause='act').
            assert row2["drained_generation"] == 1
        finally:
            tail_task.cancel()
            await asyncio.gather(tail_task, return_exceptions=True)

    try:
        asyncio.run(scenario_real())
    finally:
        h_real.close_stores()

    # 2. Even with a permissive real-signature X4 double, wrong reply shape raises KeyError before X4 runs.
    seen_calls: list[dict[str, Any]] = []

    def _permissive_real_sig_x4(
        tx: Any = None,
        *,
        phase: str = "initialize",
        session: str | None = None,
        generation: int | None = None,
        expected_identity: str | None = None,
        expected_scope: str | None = None,
        reply: Any = None,
        exclude_message_id: int | None = None,
    ) -> dict[str, Any]:
        seen_calls.append(
            {
                "phase": phase,
                "session": session,
                "generation": generation,
                "expected_identity": expected_identity,
                "expected_scope": expected_scope,
                "reply": reply,
                "exclude_message_id": exclude_message_id,
            }
        )
        return {"ok": True}

    _stage_f1_x4_override_toml(tmp_path, monkeypatch, _permissive_real_sig_x4)
    h_double = host_mod.Host(
        root=tmp_path / "host-bad-reply-double",
        socket_path=tmp_path / "host-bad-reply-double.sock",
        engine_store=eng,
        launch_builder=_real_build_with_fake_cli(bad_reply_script),
        auth_reader=_h6_auth_reader,
        bound_usage_reader=_h6_bound_usage_reader,
        f1_config_path=oc_cfg,
    )

    async def scenario_double() -> None:
        tail_task = asyncio.create_task(channels.tail_tick(h_double))
        try:
            uid3 = str(uuid.uuid4())
            with pytest.raises(KeyError, match="response"):
                await h_double.launch(
                    native_uuid=uid3,
                    cwd=str(tmp_path),
                    model="anthropic/claude-opus-4-6",
                    effort="high",
                    system_prompt="sys",
                    role="worker",
                    await_confirmation=True,
                )
            sess3 = h_double.sessions.get(uid3)
            if sess3 is not None:
                await sess3.drained_event.wait()
            assert seen_calls == []
        finally:
            tail_task.cancel()
            await asyncio.gather(tail_task, return_exceptions=True)

    try:
        asyncio.run(scenario_double())
    finally:
        h_double.close_stores()
        eng.close()


# ---------------------------------------------------------------------------
# H6 Leg 2b · Launch builder one-signature call & strict failure proof
# ---------------------------------------------------------------------------


def test_host_launch_builder_always_receives_sealed_writer_and_output_tokens(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Host.launch always passes sealed_writer & output_tokens to launch_builder; wrong-signature double raises TypeError."""
    oc_cfg = _stage_oc_config(tmp_path, monkeypatch)
    cfg_path = _stage_workflowy_config(tmp_path)
    monkeypatch.setattr(workflowy_endpoint, "DEFAULT_OPENCODE_CONFIG", cfg_path)
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    eng = _open_full_engine(tmp_path)
    script = _write_fake_writer_cli(tmp_path, filename="fake_builder_sig.py")
    builder_calls: list[dict[str, Any]] = []

    def _strict_real_sig_builder(
        session_dir: Path,
        *,
        native_uuid: str,
        cwd: str,
        model: str,
        effort: str,
        system_prompt: str,
        resume: bool,
        generation: int,
        sealed_writer: bool,
        output_tokens: int | None,
    ) -> dict[str, Any]:
        builder_calls.append(
            {
                "sealed_writer": sealed_writer,
                "output_tokens": output_tokens,
                "resume": resume,
                "generation": generation,
            }
        )
        return _real_build_with_fake_cli(script)(
            session_dir,
            native_uuid=native_uuid,
            cwd=cwd,
            model=model,
            effort=effort,
            system_prompt=system_prompt,
            resume=resume,
            generation=generation,
            sealed_writer=sealed_writer,
            output_tokens=output_tokens,
        )

    def _old_sig_builder(
        session_dir: Path,
        *,
        native_uuid: str,
        cwd: str,
        model: str,
        effort: str,
        system_prompt: str,
        resume: bool = False,
        generation: int = 1,
    ) -> dict[str, Any]:
        return {"argv": [sys.executable, "-u", str(script)], "env": dict(os.environ)}

    h_strict = host_mod.Host(
        root=tmp_path / "host-builder-strict",
        socket_path=tmp_path / "host-builder-strict.sock",
        engine_store=eng,
        launch_builder=_strict_real_sig_builder,
        auth_reader=_h6_auth_reader,
        bound_usage_reader=_h6_bound_usage_reader,
        f1_config_path=oc_cfg,
    )
    h_old = host_mod.Host(
        root=tmp_path / "host-builder-old",
        socket_path=tmp_path / "host-builder-old.sock",
        engine_store=eng,
        launch_builder=_old_sig_builder,
        auth_reader=_h6_auth_reader,
        bound_usage_reader=_h6_bound_usage_reader,
        f1_config_path=oc_cfg,
    )

    async def scenario() -> None:
        tail_task = asyncio.create_task(channels.tail_tick(h_strict))
        try:
            # 1. Ordinary launch passes sealed_writer=False, output_tokens=None unconditionally.
            ord_res = await h_strict.launch(
                cwd=str(tmp_path),
                model="anthropic/claude-opus-4-6",
                effort="high",
                system_prompt="ord",
                role="worker",
                await_confirmation=True,
            )
            ord_sess = h_strict.sessions[ord_res["native_uuid"]]
            await h_strict.stop_session(
                ord_res["execution_id"], 1, witness=ord_res["process_witness"], reason="close"
            )
            await ord_sess.drained_event.wait()

            # 2. Sealed-writer launch passes sealed_writer=True, output_tokens=2048 unconditionally.
            sealed_res = await h_strict.launch(
                cwd=str(tmp_path),
                model="anthropic/claude-opus-4-6",
                effort="high",
                system_prompt="sealed",
                role="worker",
                close_on_done=1,
                sealed_writer=True,
                output_tokens=2048,
                one_shot_user="hi",
            )
            assert sealed_res["writer_result"]["account"] == REAL_PREFLIGHT["login"]
            assert sealed_res["writer_result"]["model"] == "anthropic/claude-opus-4-6"

            assert builder_calls == [
                {"sealed_writer": False, "output_tokens": None, "resume": False, "generation": 1},
                {"sealed_writer": True, "output_tokens": 2048, "resume": False, "generation": 1},
            ]

            # 3. Wrong-signature launch_builder omitting sealed_writer/output_tokens fails loudly with TypeError.
            bad_uid = str(uuid.uuid4())
            bad_eid = f"cc-{bad_uid}"
            with pytest.raises(TypeError, match="sealed_writer"):
                await h_old.launch(
                    native_uuid=bad_uid,
                    cwd=str(tmp_path),
                    model="anthropic/claude-opus-4-6",
                    effort="high",
                    system_prompt="old",
                    role="worker",
                )
            bad_row = eng.read("SELECT live_state, stop_act_generation FROM sessions WHERE id = ?", (bad_eid,))[0]
            # Lifecycle [ap:40QKKD] rev 5 §4.1: the host's failed-start stop is Core mark_stopped(cause='act').
            assert (bad_row["live_state"], bad_row["stop_act_generation"]) == ("stopped", 1)
        finally:
            tail_task.cancel()
            await asyncio.gather(tail_task, return_exceptions=True)

    try:
        asyncio.run(scenario())
    finally:
        h_strict.close_stores()
        h_old.close_stores()
        eng.close()


# ---------------------------------------------------------------------------
# Item 1B · Claude UserPromptSubmit hook response, callback matrix, and tool-less recording
# ---------------------------------------------------------------------------


class _RecordingProcess:
    """Minimal process stub tracking terminate() calls for callback conflict tests."""

    def __init__(self) -> None:
        self.terminated: list[bool] = []

    def terminate(self) -> None:
        self.terminated.append(True)


@pytest.mark.parametrize("same_file", [True, False])
def test_rev4_c49_generation_two_hook_compares_transcript_files(tmp_path, same_file):
    eng = _open_full_engine(tmp_path, name="engine-file-identity.sqlite3")
    h, sess, enqueued = _make_session_for_delete_guard(tmp_path, eng=eng)
    proc = _RecordingProcess()
    sess.process = proc
    shared = tmp_path / "C/projects/slug"
    shared.mkdir(parents=True)
    (shared / f"{sess.sid}.jsonl").touch()
    for label in ("A", "B"):
        folder = tmp_path / label
        folder.mkdir()
        if label == "B" and not same_file:
            (folder / "projects/slug").mkdir(parents=True)
            (folder / f"projects/slug/{sess.sid}.jsonl").touch()
        else:
            (folder / "projects").symlink_to(shared.parent, target_is_directory=True)
    first = str(tmp_path / f"A/projects/slug/{sess.sid}.jsonl")
    second = str(tmp_path / f"B/projects/slug/{sess.sid}.jsonl")
    def event(path, request_id):
        return {"type": "control_request", "request_id": request_id, "request": {
            "subtype": "hook_callback", "callback_id": "transcript-path-guard",
            "input": {"hook_event_name": "UserPromptSubmit", "session_id": sess.sid,
                      "transcript_path": path, "cwd": str(tmp_path)},
        }}
    try:
        asyncio.run(sess._handle_hook_callback(event(first, "first")))
        with eng.write("state") as tx:
            tx.execute("UPDATE sessions SET generation = 2 WHERE id = ?", (sess.execution_id,))
        sess.generation = 2
        asyncio.run(sess._handle_hook_callback(event(second, "second")))
        result = enqueued[-1]["frame"]["response"]["response"]
        assert Room.over(eng).session(sess.execution_id)["data"]["transcript_path"] == first
        if same_file:
            assert result == {} and proc.terminated == []
        else:
            assert result["decision"] == "block" and "conflicting transcript_path" in result["reason"]
            assert proc.terminated == [True]
    finally:
        h.close_stores()
        eng.close()


def test_rev4_c50_neon_hook_keeps_same_string_and_conflict_contract(tmp_path, monkeypatch, caplog):
    from test_u3_neon_delete_guard_hook import (
        test_neon_hook_transcript_path_validation_child_subagent_stale_adopted_and_conflict,
    )
    test_neon_hook_transcript_path_validation_child_subagent_stale_adopted_and_conflict(
        tmp_path, monkeypatch, caplog,
    )


def test_claude_hook_response_and_callback_user_prompt_submit_matrix(tmp_path: Path) -> None:
    """Event-aware hook_response and _handle_hook_callback handle UserPromptSubmit recording, conflicts, and PreToolUse."""
    # (a) Direct hook_response wire contract across UserPromptSubmit and PreToolUse.
    ups_deny = json.loads(host_mod.hook_response("req-ups-deny", "bad transcript", hook_event="UserPromptSubmit"))
    assert ups_deny == {
        "type": "control_response",
        "response": {
            "subtype": "success",
            "request_id": "req-ups-deny",
            "response": {"decision": "block", "reason": "bad transcript"},
        },
    }
    ups_ok = json.loads(host_mod.hook_response("req-ups-ok", None, hook_event="UserPromptSubmit"))
    assert ups_ok == {
        "type": "control_response",
        "response": {
            "subtype": "success",
            "request_id": "req-ups-ok",
            "response": {},
        },
    }
    ptu_deny = json.loads(host_mod.hook_response("req-ptu-deny", "blocked tool", hook_event="PreToolUse"))
    assert ptu_deny == {
        "type": "control_response",
        "response": {
            "subtype": "success",
            "request_id": "req-ptu-deny",
            "response": {
                "hookSpecificOutput": {
                    "hookEventName": "PreToolUse",
                    "permissionDecision": "deny",
                    "permissionDecisionReason": "blocked tool",
                }
            },
        },
    }
    ptu_default_deny = json.loads(host_mod.hook_response("req-ptu-def", "blocked default"))
    assert ptu_default_deny["response"]["response"] == {
        "hookSpecificOutput": {
            "hookEventName": "PreToolUse",
            "permissionDecision": "deny",
            "permissionDecisionReason": "blocked default",
        }
    }
    ptu_ok = json.loads(host_mod.hook_response("req-ptu-ok", None, hook_event="PreToolUse"))
    assert ptu_ok == {
        "type": "control_response",
        "response": {
            "subtype": "success",
            "request_id": "req-ptu-ok",
            "response": {},
        },
    }

    # (b) Zero-PreToolUse UserPromptSubmit records transcript_path, answers {}, and handles conflicts with block shape.
    eng = _open_full_engine(tmp_path, name="engine-ups.sqlite3")
    h, sess, enqueued = _make_session_for_delete_guard(tmp_path, eng=eng)
    proc = _RecordingProcess()
    sess.process = proc  # type: ignore[assignment]
    try:
        exec_id = sess.execution_id
        tpath_1 = str(tmp_path / "projects" / "slug" / f"{sess.sid}.jsonl")
        tpath_2 = str(tmp_path / "projects" / "slug" / "other.jsonl")
        ups_cb_id = getattr(host_mod, "USER_PROMPT_SUBMIT_HOOK", "transcript-path-guard")

        def _ups_event(rid: str, *, session_id: str, transcript_path: str) -> dict[str, Any]:
            return {
                "type": "control_request",
                "request_id": rid,
                "request": {
                    "subtype": "hook_callback",
                    "callback_id": ups_cb_id,
                    "input": {
                        "hook_event_name": "UserPromptSubmit",
                        "session_id": session_id,
                        "transcript_path": transcript_path,
                        "cwd": str(tmp_path),
                    },
                },
            }

        # First UserPromptSubmit records path with zero PreToolUse and returns clean {}.
        asyncio.run(sess._handle_hook_callback(_ups_event("req-u1", session_id=sess.sid, transcript_path=tpath_1)))
        assert Room.over(eng).session(exec_id)["data"]["transcript_path"] == tpath_1
        assert enqueued[-1]["frame"] == {
            "type": "control_response",
            "response": {"subtype": "success", "request_id": "req-u1", "response": {}},
        }
        assert proc.terminated == []

        # Repeat UserPromptSubmit with identical path stays clean and idempotent.
        asyncio.run(sess._handle_hook_callback(_ups_event("req-u1b", session_id=sess.sid, transcript_path=tpath_1)))
        assert Room.over(eng).session(exec_id)["data"]["transcript_path"] == tpath_1
        assert enqueued[-1]["frame"]["response"] == {
            "subtype": "success",
            "request_id": "req-u1b",
            "response": {},
        }
        assert proc.terminated == []

        # Conflicting transcript_path on UserPromptSubmit returns {"decision": "block", "reason": ...} and terminates.
        asyncio.run(sess._handle_hook_callback(_ups_event("req-u-conflict", session_id=sess.sid, transcript_path=tpath_2)))
        assert Room.over(eng).session(exec_id)["data"]["transcript_path"] == tpath_1
        conflict_frame = enqueued[-1]["frame"]
        assert conflict_frame["type"] == "control_response"
        assert conflict_frame["response"]["subtype"] == "success"
        assert conflict_frame["response"]["request_id"] == "req-u-conflict"
        conflict_inner = conflict_frame["response"]["response"]
        assert conflict_inner["decision"] == "block"
        assert "conflicting transcript_path" in conflict_inner["reason"]
        assert "hookSpecificOutput" not in conflict_inner
        assert proc.terminated == [True]

        # Session ID mismatch on UserPromptSubmit returns {"decision": "block", "reason": ...} and terminates.
        proc.terminated.clear()
        asyncio.run(sess._handle_hook_callback(_ups_event("req-u-sid", session_id="wrong-sid", transcript_path=tpath_1)))
        sid_frame = enqueued[-1]["frame"]
        assert sid_frame["response"]["subtype"] == "success"
        assert sid_frame["response"]["request_id"] == "req-u-sid"
        sid_inner = sid_frame["response"]["response"]
        assert sid_inner["decision"] == "block"
        assert "hook session_id" in sid_inner["reason"]
        assert "hookSpecificOutput" not in sid_inner
        assert proc.terminated == [True]

        # Unchanged PreToolUse conflict and mismatch retain hookSpecificOutput PreToolUse deny.
        proc.terminated.clear()
        ptu_conflict = {
            "type": "control_request",
            "request_id": "req-p-conflict",
            "request": {
                "subtype": "hook_callback",
                "callback_id": host_mod.ROOT_SEARCH_HOOK,
                "tool_use_id": "toolu_conflict",
                "input": {
                    "hook_event_name": "PreToolUse",
                    "session_id": sess.sid,
                    "transcript_path": tpath_2,
                    "tool_name": "Bash",
                    "tool_input": {"command": "echo hi"},
                    "cwd": str(tmp_path),
                },
            },
        }
        asyncio.run(sess._handle_hook_callback(ptu_conflict))
        ptu_conflict_inner = enqueued[-1]["frame"]["response"]["response"]
        assert ptu_conflict_inner["hookSpecificOutput"]["hookEventName"] == "PreToolUse"
        assert ptu_conflict_inner["hookSpecificOutput"]["permissionDecision"] == "deny"
        assert "conflicting transcript_path" in ptu_conflict_inner["hookSpecificOutput"]["permissionDecisionReason"]
        assert "decision" not in ptu_conflict_inner
        assert proc.terminated == [True]

        proc.terminated.clear()
        ptu_sid = {
            "type": "control_request",
            "request_id": "req-p-sid",
            "request": {
                "subtype": "hook_callback",
                "callback_id": host_mod.ROOT_SEARCH_HOOK,
                "tool_use_id": "toolu_sid",
                "input": {
                    "hook_event_name": "PreToolUse",
                    "session_id": "wrong-sid",
                    "transcript_path": tpath_1,
                    "tool_name": "Bash",
                    "tool_input": {"command": "echo hi"},
                    "cwd": str(tmp_path),
                },
            },
        }
        asyncio.run(sess._handle_hook_callback(ptu_sid))
        ptu_sid_inner = enqueued[-1]["frame"]["response"]["response"]
        assert ptu_sid_inner["hookSpecificOutput"]["hookEventName"] == "PreToolUse"
        assert ptu_sid_inner["hookSpecificOutput"]["permissionDecision"] == "deny"
        assert "hook session_id" in ptu_sid_inner["hookSpecificOutput"]["permissionDecisionReason"]
        assert proc.terminated == [True]

        # Clean PreToolUse (safe Bash command, matching path) returns empty {} and does not terminate.
        proc.terminated.clear()
        ptu_clean = {
            "type": "control_request",
            "request_id": "req-p-clean",
            "request": {
                "subtype": "hook_callback",
                "callback_id": host_mod.ROOT_SEARCH_HOOK,
                "tool_use_id": "toolu_clean",
                "input": {
                    "hook_event_name": "PreToolUse",
                    "session_id": sess.sid,
                    "transcript_path": tpath_1,
                    "tool_name": "Bash",
                    "tool_input": {"command": "echo safe"},
                    "cwd": str(tmp_path),
                },
            },
        }
        asyncio.run(sess._handle_hook_callback(ptu_clean))
        assert enqueued[-1]["frame"] == {
            "type": "control_response",
            "response": {"subtype": "success", "request_id": "req-p-clean", "response": {}},
        }
        assert proc.terminated == []
    finally:
        h.close_stores()
        eng.close()


def test_host_launch_toolless_claude_records_transcript_path_via_user_prompt_submit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Representative production-path FIFO launch sends UserPromptSubmit in initialize and records transcript_path with zero PreToolUse."""
    from test_claude_host_protected_write import real_get_settings_record

    cfg = _stage_oc_config(tmp_path, monkeypatch)
    monkeypatch.setattr(workflowy_endpoint, "DEFAULT_OPENCODE_CONFIG", tmp_path / "missing.json")
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    eng = _open_full_engine(tmp_path, name="engine-ups-live.sqlite3")

    record_file = tmp_path / "ups-wire-record.json"
    expected_tpath = tmp_path / "projects" / "toolless-slug" / "live-ups.jsonl"
    settings_body = real_get_settings_record()["response"]["response"]
    settings_body["applied"]["model"] = "claude-opus-4-6"

    fake_cli = tmp_path / "fake_toolless_ups_cli.py"
    fake_cli.write_text(
        "import json, os, sys\n"
        f"RECORD_FILE = {str(record_file)!r}\n"
        f"TRANSCRIPT_PATH = {str(expected_tpath)!r}\n"
        f"EMAIL = {WRITER_EMAIL!r}\n"
        "ORG_UUID = 'org-uuid-h6'\n"
        "MODEL = 'claude-opus-4-6'\n"
        f"SETTINGS_BODY = {settings_body!r}\n"
        "init_hooks = {}\n"
        "hook_reply = None\n"
        "def _flush():\n"
        "    with open(RECORD_FILE, 'w', encoding='utf-8') as fh:\n"
        "        json.dump({'init_hooks': init_hooks, 'hook_reply': hook_reply}, fh)\n"
        "print(json.dumps({'type': 'system', 'subtype': 'init', 'model': MODEL}), flush=True)\n"
        "for line in sys.stdin:\n"
        "    line = line.strip()\n"
        "    if not line:\n"
        "        continue\n"
        "    msg = json.loads(line)\n"
        "    if msg.get('type') == 'control_request':\n"
        "        rid = msg['request_id']\n"
        "        sub = msg['request']['subtype']\n"
        "        if sub == 'initialize':\n"
        "            init_hooks = msg['request'].get('hooks') or {}\n"
        "            _flush()\n"
        "            body = {'account': {'email': EMAIL}, 'stored_login_organization_uuid': ORG_UUID}\n"
        "            print(json.dumps({'type': 'control_response', 'response': {'subtype': 'success', 'request_id': rid, 'response': body}}), flush=True)\n"
        "        elif sub == 'get_settings':\n"
        "            print(json.dumps({'type': 'control_response', 'response': {'subtype': 'success', 'request_id': rid, 'response': SETTINGS_BODY}}), flush=True)\n"
        "    elif msg.get('type') == 'user':\n"
        "        ups_entries = init_hooks.get('UserPromptSubmit') or []\n"
        "        if ups_entries:\n"
        "            cb_id = ups_entries[0]['hookCallbackIds'][0]\n"
        "            sid = os.environ['CC_CONTEXT_EXECUTION_ID'].removeprefix('cc-')\n"
        "            print(json.dumps({\n"
        "                'type': 'control_request',\n"
        "                'request_id': 'req-ups-prod-1',\n"
        "                'request': {\n"
        "                    'subtype': 'hook_callback',\n"
        "                    'callback_id': cb_id,\n"
        "                    'input': {\n"
        "                        'hook_event_name': 'UserPromptSubmit',\n"
        "                        'session_id': sid,\n"
        "                        'transcript_path': TRANSCRIPT_PATH,\n"
        "                        'cwd': os.getcwd(),\n"
        "                    },\n"
        "                },\n"
        "            }), flush=True)\n"
        "            for reply_line in sys.stdin:\n"
        "                reply_line = reply_line.strip()\n"
        "                if not reply_line:\n"
        "                    continue\n"
        "                reply_msg = json.loads(reply_line)\n"
        "                if reply_msg.get('type') == 'control_response' and reply_msg.get('response', {}).get('request_id') == 'req-ups-prod-1':\n"
        "                    hook_reply = reply_msg\n"
        "                    _flush()\n"
        "                    break\n"
        "        print(json.dumps({'type': 'assistant', 'message': {'model': MODEL, 'content': [{'type': 'text', 'text': 'Tool-less reply.'}], 'usage': {'input_tokens': 10, 'output_tokens': 5}}}), flush=True)\n"
        "        print(json.dumps({'type': 'result', 'subtype': 'success', 'is_error': False, 'duration_ms': 40, 'usage': {'input_tokens': 10, 'output_tokens': 5}, 'modelUsage': {MODEL: {'contextWindow': 1000000}}, 'result': 'Tool-less reply.'}), flush=True)\n",
        encoding="utf-8",
    )

    h = host_mod.Host(
        root=tmp_path / "host-ups-live",
        socket_path=tmp_path / "host-ups-live.sock",
        engine_store=eng,
        launch_builder=_real_build_with_fake_cli(fake_cli),
        auth_reader=_h6_auth_reader,
        bound_usage_reader=_h6_bound_usage_reader,
        f1_config_path=cfg,
    )

    async def scenario() -> None:
        tail_task = asyncio.create_task(channels.tail_tick(h))
        try:
            resp = await _rpc_over_socketpair(
                h,
                {
                    "method": "launch",
                    "params": {
                        "cwd": str(tmp_path),
                        "model": "anthropic/claude-opus-4-6",
                        "effort": "high",
                        "system_prompt": "sys",
                        "role": "worker",
                        "close_on_done": 1,
                        "sealed_writer": True,
                        "output_tokens": 512,
                        "one_shot_user": "reply without tools",
                    },
                },
            )
            assert resp["ok"] is True
            eid = resp["result"]["execution_id"]
            rec = json.loads(record_file.read_text(encoding="utf-8"))
            assert rec["init_hooks"]["PreToolUse"] == [
                {
                    "matcher": "Bash|Grep|Glob",
                    "hookCallbackIds": [host_mod.ROOT_SEARCH_HOOK],
                    "timeout": 3600,
                }
            ]
            assert rec["init_hooks"]["UserPromptSubmit"] == [
                {
                    "hookCallbackIds": ["transcript-path-guard"],
                    "timeout": 3600,
                }
            ]
            assert "matcher" not in rec["init_hooks"]["UserPromptSubmit"][0]
            assert rec["hook_reply"] == {
                "type": "control_response",
                "response": {
                    "subtype": "success",
                    "request_id": "req-ups-prod-1",
                    "response": {},
                },
            }
            row = Room.over(eng).session(eid)["data"]
            assert row["transcript_path"] == str(expected_tpath)
        finally:
            tail_task.cancel()
            await asyncio.gather(tail_task, return_exceptions=True)

    try:
        asyncio.run(scenario())
    finally:
        h.close_stores()
        eng.close()
