"""Unit 3 3c (U3-P3, Design §5.2 & §11.3 leg 2) tests: protected Claude write readback + synchronous writer guard."""
from __future__ import annotations

import asyncio
import copy
import json
import os
from pathlib import Path
import sys
import time
import uuid

import pytest

_SCRIPTS = str(Path(__file__).resolve().parent)
if _SCRIPTS not in sys.path:
    sys.path.insert(0, _SCRIPTS)

import _test_u3_host_fixture
from claude_headless import host as host_mod
from engine.state import messages, programs, sessions as session_writers
from engine.state import start_write_modules
from engine.store import Store as EngineStore

# Copied from the Conductor's isolated real-get-settings-reply.json, SHA-256
# be8bb8e9a1fa03125a423eb9981042274046b4f7dd41fddcf7b141d5611c33ed.
# Origin: Claude Code 2.1.346, cc-a81d7bdf-ade3-48dd-87a9-47c404cf5302,
# stdout.bin line 2, 2026-12-16. The environment values below are verbatim reply
# data, not test timers or newly configured operational timeouts.
REAL_GET_SETTINGS_REPLY = json.loads(r'''{
 "type": "control_response",
 "response": {
  "subtype": "success",
  "request_id": "fcaff695-53c8-49cc-949b-d74c49587bed",
  "response": {
   "effective": {
    "cleanupPeriodDays": 3650,
    "env": {
     "API_FORCE_IDLE_TIMEOUT": "0",
     "API_TIMEOUT_MS": "3600000",
     "BASH_DEFAULT_TIMEOUT_MS": "3600000",
     "BASH_MAX_TIMEOUT_MS": "3600000",
     "CLAUDE_ASYNC_AGENT_STALL_TIMEOUT_MS": "3600000",
     "CLAUDE_CODE_EMIT_SESSION_STATE_EVENTS": "1",
     "CLAUDE_CODE_FILE_READ_MAX_OUTPUT_TOKENS": "200000",
     "CLAUDE_CODE_GLOB_NO_IGNORE": "false",
     "CLAUDE_CODE_GLOB_TIMEOUT_SECONDS": "60",
     "CLAUDE_CODE_MAX_CONTEXT_TOKENS": "1000000",
     "CLAUDE_CODE_MAX_MCP_DESCRIPTION_LENGTH": "16384",
     "CLAUDE_CODE_MAX_OUTPUT_TOKENS": "128000",
     "CLAUDE_CODE_MAX_RETRIES": "15",
     "CLAUDE_CODE_MCP_AUTO_BACKGROUND_MS": "0",
     "CLAUDE_CODE_MCP_STARTUP_WAIT_MS": "3600000",
     "CLAUDE_CODE_MCP_TOOL_IDLE_TIMEOUT": "3600000",
     "CLAUDE_CODE_PRINT_BG_WAIT_CEILING_MS": "3600000",
     "CLAUDE_CODE_RETRY_WATCHDOG": "1",
     "CLAUDE_CODE_SESSIONEND_HOOKS_TIMEOUT_MS": "3600000",
     "CLAUDE_CODE_USER_DIALOG_TIMEOUT_MS": "3600000",
     "CLAUDE_CODE_WEBFETCH_DEADLINE_MS": "3600000",
     "CLAUDE_ENABLE_BYTE_WATCHDOG": "0",
     "CLAUDE_ENABLE_STREAM_WATCHDOG": "1",
     "CLAUDE_STREAM_IDLE_TIMEOUT_MS": "3600000",
     "DISABLE_AUTO_COMPACT": "1",
     "DISABLE_COMPACT": "1",
     "DISABLE_CRON": "1",
     "ENABLE_TOOL_SEARCH": "false",
     "MAX_MCP_OUTPUT_TOKENS": "200000",
     "MCP_CONNECT_TIMEOUT_MS": "3600000",
     "MCP_TIMEOUT": "3600000",
     "MCP_TOOL_TIMEOUT": "3600000"
    },
    "attribution": {"commit": "", "pr": ""},
    "includeGitInstructions": false,
    "bashOutputMaxChars": 128000,
    "fastMode": false,
    "autoMemoryEnabled": false,
    "autoCompactEnabled": false,
    "idleCompaction": false
   },
   "sources": [
    {
     "source": "flagSettings",
     "settings": {
      "cleanupPeriodDays": 3650,
      "env": {
       "API_FORCE_IDLE_TIMEOUT": "0",
       "API_TIMEOUT_MS": "3600000",
       "BASH_DEFAULT_TIMEOUT_MS": "3600000",
       "BASH_MAX_TIMEOUT_MS": "3600000",
       "CLAUDE_ASYNC_AGENT_STALL_TIMEOUT_MS": "3600000",
       "CLAUDE_CODE_EMIT_SESSION_STATE_EVENTS": "1",
       "CLAUDE_CODE_FILE_READ_MAX_OUTPUT_TOKENS": "200000",
       "CLAUDE_CODE_GLOB_NO_IGNORE": "false",
       "CLAUDE_CODE_GLOB_TIMEOUT_SECONDS": "60",
       "CLAUDE_CODE_MAX_CONTEXT_TOKENS": "1000000",
       "CLAUDE_CODE_MAX_MCP_DESCRIPTION_LENGTH": "16384",
       "CLAUDE_CODE_MAX_OUTPUT_TOKENS": "128000",
       "CLAUDE_CODE_MAX_RETRIES": "15",
       "CLAUDE_CODE_MCP_AUTO_BACKGROUND_MS": "0",
       "CLAUDE_CODE_MCP_STARTUP_WAIT_MS": "3600000",
       "CLAUDE_CODE_MCP_TOOL_IDLE_TIMEOUT": "3600000",
       "CLAUDE_CODE_PRINT_BG_WAIT_CEILING_MS": "3600000",
       "CLAUDE_CODE_RETRY_WATCHDOG": "1",
       "CLAUDE_CODE_SESSIONEND_HOOKS_TIMEOUT_MS": "3600000",
       "CLAUDE_CODE_USER_DIALOG_TIMEOUT_MS": "3600000",
       "CLAUDE_CODE_WEBFETCH_DEADLINE_MS": "3600000",
       "CLAUDE_ENABLE_BYTE_WATCHDOG": "0",
       "CLAUDE_ENABLE_STREAM_WATCHDOG": "1",
       "CLAUDE_STREAM_IDLE_TIMEOUT_MS": "3600000",
       "DISABLE_AUTO_COMPACT": "1",
       "DISABLE_COMPACT": "1",
       "DISABLE_CRON": "1",
       "ENABLE_TOOL_SEARCH": "false",
       "MAX_MCP_OUTPUT_TOKENS": "200000",
       "MCP_CONNECT_TIMEOUT_MS": "3600000",
       "MCP_TIMEOUT": "3600000",
       "MCP_TOOL_TIMEOUT": "3600000"
      },
      "attribution": {"commit": "", "pr": ""},
      "includeGitInstructions": false,
      "bashOutputMaxChars": 128000,
      "fastMode": false,
      "autoMemoryEnabled": false,
      "autoCompactEnabled": false,
      "idleCompaction": false
     }
    }
   ],
   "served_settings_state": "ok",
   "applied": {
    "model": "claude-opus-5-5",
    "effort": "xhigh",
    "advisor": null,
    "ultracode": false,
    "ultracodeRequested": false,
    "ultracodeAvailable": true,
    "ultrathinkAvailable": false,
    "outsideFileToolReadsBlocked": false,
    "outsideFileToolWritesBlocked": false,
    "outsideBlocksCountLaunchFoldersOnly": false,
    "launchEnvLeftOwnFilesInPlace": false,
    "apiProvider": "firstParty"
   }
  }
 }
}''')


def real_get_settings_record():
    """Apply exactly the host's control-response wrapper to a copy of the captured native frame."""
    response = copy.deepcopy(REAL_GET_SETTINGS_REPLY["response"])
    return {"status": response["subtype"], "response": response}


TEST_CATALOG = {
    "models": {
        "anthropic/claude-opus-4-6": {"family": "claude"},
        "anthropic/claude-opus-5-5": {"family": "claude"},
        "deepseek/deepseek-v4": {"family": "deepseek"},
    },
    "rules": {
        "no_chinese": ["deepseek", "glm"],
    },
}


def _open_engine(tmp_path: Path) -> EngineStore:
    return _test_u3_host_fixture.open_union_engine_store(tmp_path / "engine.sqlite3")


def _seed_protected_world(eng: EngineStore, *, prog_id: str = "[ap:P90001]") -> None:
    with eng.write(start_write_modules()) as tx:
        if tx.execute("SELECT 1 FROM sessions WHERE id = 'ses_mgr'").fetchone() is None:
            session_writers.start(
                tx,
                core_row={
                    "id": "ses_mgr",
                    "engine": "opencode",
                    "program": None,
                    "socket": None,
                    "parent": None,
                    "role": "manager",
                    "model": None,
                    "requested_model": "gpt-6",
                    "generation": None,
                    "pid": None,
                    "pid_start": None,
                    "boot_id": None,
                    "binding_sha256": None,
                    "spool": None,
                    "read_offset": None,
                    "seat": "role:primary",
                    "holds_seat": 0,
                    "covered_seq": 0,
                    "program_kind": "freestanding",
                    "run_dir": None,
                    "close_on_done": 0,
                },
            )
        if tx.execute("SELECT 1 FROM programs WHERE id = ?", (prog_id,)).fetchone() is None:
            programs.birth(
                tx,
                id=prog_id,
                kind="full",
                started_by="ses_mgr",
                excluded_families=["rule:no_chinese"],
                env={},
                now=100.0,
            )


def _seed_passing(eng: EngineStore, *, session_id: str, generation: int, native_id: str, witness: dict, key: str) -> int:
    with eng.write("state") as tx:
        msg, _ = messages.insert_message(
            tx, key=key, kind="steer", sender="ses_mgr", to=session_id, body="protected", delivery="steer"
        )
        tx.execute(
            """UPDATE messages
               SET state = 'passing', passed_to = ?, native_id = ?, generation = ?,
                   marked_at = ?, claim_pid = ?, claim_start = ?, claim_boot = ?, claims = 1
               WHERE id = ?""",
            (
                session_id,
                native_id,
                generation,
                time.time(),
                witness["pid"],
                witness["pid_start"],
                witness["boot_id"],
                msg["id"],
            ),
        )
        return int(msg["id"])


@pytest.mark.parametrize(
    "label,expected_code",
    [
        ("ineligible_true", "readback_ineligible"),
        ("missing_applied", "readback_missing_field"),
        ("missing_model", "readback_missing_field"),
        ("errors_null", "readback_errors"),
        ("errors_nonlist", "readback_errors"),
        ("errors_nonempty", "readback_errors"),
        ("withheld_true", "readback_withheld"),
        ("withheld_null", "readback_withheld"),
        ("api_provider_other", "readback_ineligible"),
        ("missing_api_provider", "readback_missing_field"),
        ("api_key_set", "readback_ineligible"),
        ("missing_served_settings_state", "readback_missing_field"),
        ("served_settings_state_not_ok", "readback_ineligible"),
        ("missing_sources", "readback_missing_field"),
        ("sources_other", "readback_ineligible"),
        ("flat_envelope", "readback_missing_field"),
        ("excluded_family", "not_proved"),
    ],
)
def test_protected_write_readback_failures_clear_model_and_refuse(tmp_path, monkeypatch, label, expected_code):
    from test_u23_c1a_host_and_mcp import _offline_world

    readback = real_get_settings_record()
    body = readback["response"]["response"]
    changes = {
        "ineligible_true": ("ineligible", True),
        "errors_null": ("errors", None),
        "errors_nonlist": ("errors", "bad"),
        "errors_nonempty": ("errors", ["err1"]),
        "withheld_true": ("withheld", True),
        "withheld_null": ("withheld", None),
        "api_key_set": ("apiKeySource", "env"),
        "served_settings_state_not_ok": ("served_settings_state", "pending"),
        "sources_other": ("sources", [{"source": "policySettings", "settings": {}}]),
    }
    if label in changes:
        key, value = changes[label]
        body[key] = value
    elif label == "missing_applied":
        body.pop("applied")
    elif label == "missing_model":
        body["applied"].pop("model")
    elif label == "api_provider_other":
        body["applied"]["apiProvider"] = "bedrock"
    elif label == "missing_api_provider":
        body["applied"].pop("apiProvider")
    elif label == "missing_served_settings_state":
        body.pop("served_settings_state")
    elif label == "missing_sources":
        body.pop("sources")
    elif label == "flat_envelope":
        readback["response"] = body
    elif label == "excluded_family":
        body["applied"]["model"] = "deepseek-v4"
    eng, h = _offline_world(tmp_path, monkeypatch)
    _seed_protected_world(eng)
    h.model_catalog = TEST_CATALOG
    h.launch_builder = lambda gen_dir, **kw: {
        "argv": [sys.executable, "-c", "import sys; sys.stdin.read()"], "env": dict(os.environ),
    }

    async def scenario():
        uid = str(uuid.uuid4())
        res = await h.launch(
            native_uuid=uid,
            cwd=str(tmp_path),
            model="anthropic/claude-opus-4-6",
            effort="high",
            system_prompt="",
            program="[ap:P90001]",
            auto_initialize=False,
        )
        exec_id = res["execution_id"]
        sess = h.sessions[uid]
        sess.ready = True
        with eng.write("state") as tx:
            session_writers.confirm_model(tx, session=exec_id, generation=1, model="anthropic/claude-opus-4-6")

        sess._readback_override = lambda: readback
        w = {"pid": os.getpid(), "pid_start": 1, "boot_id": "boot-pr"}
        mid = _seed_passing(eng, session_id=exec_id, generation=1, native_id=f"nid-{label}", witness=w, key=f"k-{label}")
        ans = await sess.send(generation=1, message_id=mid, native_id=f"nid-{label}", witness=w, text="secret", delivery="steer")
        assert ans["status"] == "refused"
        assert ans["code"] == expected_code
        # §5.2 rev 15: failing protected readback clears sessions.model to NULL by CAS!
        assert eng.read("SELECT model FROM sessions WHERE id = ?", (exec_id,))[0]["model"] is None

        await h.stop_session(exec_id, 1, stop_grace_s=1.0, kill_grace_s=1.0)
        await asyncio.wait_for(sess.drained_event.wait(), timeout=5.0)

    try:
        asyncio.run(scenario())
    finally:
        h.close_stores()
        eng.close()


@pytest.mark.parametrize(
    "variant",
    [
        "real_reply", "other_provider", "missing_provider", "pending_settings",
        "missing_settings_state", "other_sources", "missing_sources", "flat_reply",
    ],
)
def test_initial_confirmation_uses_the_same_real_readback_contract(tmp_path, monkeypatch, variant):
    from test_u23_c1a_host_and_mcp import _offline_world, _seed_row

    eng, h = _offline_world(tmp_path, monkeypatch)
    execution_id = _seed_row(eng, tmp_path, model=None)
    record = real_get_settings_record()
    body = record["response"]["response"]
    if variant == "other_provider":
        body["applied"]["apiProvider"] = "bedrock"
    elif variant == "missing_provider":
        body["applied"].pop("apiProvider")
    elif variant == "pending_settings":
        body["served_settings_state"] = "pending"
    elif variant == "missing_settings_state":
        body.pop("served_settings_state")
    elif variant == "other_sources":
        body["sources"] = [{"source": "policySettings", "settings": {}}]
    elif variant == "missing_sources":
        body.pop("sources")
    elif variant == "flat_reply":
        record["response"] = body
    session = host_mod.NativeSession(
        h, sid=execution_id[3:], execution_id=execution_id, generation=1,
        process=None, spool_path=str(tmp_path / "stdout.bin"), run_dir=str(tmp_path),
    )
    try:
        session._apply_initial_settings_reply(record)
        model = eng.read("SELECT model FROM sessions WHERE id = ?", (execution_id,))[0]["model"]
        if variant == "real_reply":
            assert model == session.confirmed_canonical_model == "anthropic/claude-opus-5-5"
            assert session.route_supported is True
        else:
            assert model is None and session.confirmed_canonical_model is None
            assert session.route_supported is False
    finally:
        h.close_stores()
        eng.close()


def test_protected_write_succeeds_and_catches_race_between_readback_and_writer_guard(tmp_path, monkeypatch):
    from test_u23_c1a_host_and_mcp import _offline_world

    eng, h = _offline_world(tmp_path, monkeypatch)
    _seed_protected_world(eng)
    out_file = tmp_path / "prot_out.jsonl"
    script = tmp_path / "prot_reader.py"
    script.write_text(
        "import pathlib, sys\n"
        f"out = pathlib.Path({str(out_file)!r})\n"
        "for line in sys.stdin:\n"
        "    with out.open('a', encoding='utf-8') as f:\n"
        "        f.write(line)\n"
        "        f.flush()\n",
        encoding="utf-8",
    )
    h.model_catalog = TEST_CATALOG
    h.launch_builder = lambda gen_dir, **kw: {"argv": [sys.executable, "-u", str(script)], "env": dict(os.environ)}

    good_readback = real_get_settings_record()

    async def scenario():
        uid = str(uuid.uuid4())
        res = await h.launch(
            native_uuid=uid,
            cwd=str(tmp_path),
            model="anthropic/claude-opus-4-6",
            effort="high",
            system_prompt="",
            program="[ap:P90001]",
            auto_initialize=False,
        )
        exec_id = res["execution_id"]
        sess = h.sessions[uid]
        sess.ready = True
        with eng.write("state") as tx:
            session_writers.confirm_model(tx, session=exec_id, generation=1, model="anthropic/claude-opus-5-5")

        sess._readback_override = lambda: good_readback
        w = {"pid": os.getpid(), "pid_start": 1, "boot_id": "boot-pr2"}

        # Case 1: Model cleared / launch-race committed BETWEEN readback and NativeSession.writer's synchronous guard!
        def inject_clear_between_readback_and_write():
            with eng.write("state") as tx:
                session_writers.clear_model(tx, session=exec_id, generation=1)

        sess._before_protected_write_hook = inject_clear_between_readback_and_write
        m_race = _seed_passing(eng, session_id=exec_id, generation=1, native_id="nid-race", witness=w, key="k-race")
        ans_race = await sess.send(generation=1, message_id=m_race, native_id="nid-race", witness=w, text="must-not-write", delivery="steer")
        assert ans_race["status"] == "refused"
        assert ans_race["code"] == "model_not_confirmed"
        assert not out_file.exists() or not out_file.read_text(encoding="utf-8").strip()

        # Case 2: Re-confirm model and clear race hook -> clean protected write succeeds!
        sess._before_protected_write_hook = None
        with eng.write("state") as tx:
            session_writers.confirm_model(tx, session=exec_id, generation=1, model="anthropic/claude-opus-5-5")
        ans_ok = await sess.send(generation=1, message_id=m_race, native_id="nid-race", witness=w, text="allowed-protected", delivery="steer")
        assert ans_ok["status"] == "written"

        deadline = time.monotonic() + 3.0
        while not out_file.exists() or not out_file.read_text(encoding="utf-8").strip():
            if time.monotonic() >= deadline:
                raise AssertionError("protected write did not reach child")
            await asyncio.sleep(0.02)
        assert json.loads(out_file.read_text(encoding="utf-8").splitlines()[0])["message"]["content"] == "allowed-protected"

        await h.stop_session(exec_id, 1, stop_grace_s=1.0, kill_grace_s=1.0)
        await asyncio.wait_for(sess.drained_event.wait(), timeout=5.0)

    try:
        asyncio.run(scenario())
    finally:
        h.close_stores()
        eng.close()
