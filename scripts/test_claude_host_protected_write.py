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
    "label,expected_code,should_clear",
    [
        # Positive other-provider or other/extra settings source -> refuse AND clear sessions.model + resident confirmations
        ("api_provider_other", "readback_ineligible", True),
        ("api_key_set", "readback_ineligible", True),
        ("api_key_body", "readback_ineligible", True),
        ("api_key_applied", "readback_ineligible", True),
        ("sources_other", "readback_ineligible", True),
        ("sources_extra", "readback_ineligible", True),
        # Every other refusal -> refuse AND leave sessions.model + resident confirmations unchanged
        ("readback_failed", "readback_failed", False),
        ("flat_envelope", "readback_missing_field", False),
        ("ineligible_true", "readback_ineligible", False),
        ("missing_applied", "readback_missing_field", False),
        ("missing_model", "readback_missing_field", False),
        ("errors_null", "readback_errors", False),
        ("errors_nonlist", "readback_errors", False),
        ("errors_nonempty", "readback_errors", False),
        ("withheld_true", "readback_withheld", False),
        ("withheld_null", "readback_withheld", False),
        ("missing_api_provider", "readback_missing_field", False),
        ("api_provider_null", "readback_ineligible", False),
        ("missing_served_settings_state", "readback_missing_field", False),
        ("served_settings_state_pending", "readback_ineligible", False),
        ("served_settings_state_stale_cache", "readback_ineligible", False),
        ("served_settings_state_failed", "readback_ineligible", False),
        ("missing_sources", "readback_missing_field", False),
        ("sources_empty", "readback_ineligible", False),
        ("excluded_family", "not_proved", False),
        ("unrecognized_model", "not_proved", False),
    ],
)
def test_protected_write_readback_refusals_clear_only_on_positive_other_route(
    tmp_path, monkeypatch, label, expected_code, should_clear
):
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
        "api_key_body": ("apiKey", "sk-test"),
        "served_settings_state_pending": ("served_settings_state", "pending"),
        "served_settings_state_stale_cache": ("served_settings_state", "stale_cache"),
        "served_settings_state_failed": ("served_settings_state", "failed"),
        "sources_other": ("sources", [{"source": "policySettings", "settings": {}}]),
        "sources_extra": (
            "sources",
            [{"source": "flagSettings", "settings": {}}, {"source": "policySettings", "settings": {}}],
        ),
        "sources_empty": ("sources", []),
    }
    if label == "readback_failed":
        readback = {"status": "error", "error": "control failed"}
    elif label in changes:
        key, value = changes[label]
        body[key] = value
    elif label == "missing_applied":
        body.pop("applied")
    elif label == "missing_model":
        body["applied"].pop("model")
    elif label == "api_provider_other":
        body["applied"]["apiProvider"] = "bedrock"
    elif label == "api_provider_null":
        body["applied"]["apiProvider"] = None
    elif label == "api_key_applied":
        body["applied"]["apiKeySource"] = "apiKeyHelper"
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
    elif label == "unrecognized_model":
        body["applied"]["model"] = "claude-unrecognized-99"

    # Direct validator contract check: 4-tuple unpacking preserved and clear_model matches exactly.
    v_res = host_mod.validate_protected_readback(readback, frozenset({"deepseek", "glm"}), TEST_CATALOG)
    v_ok, _v_model, v_code, _v_detail = v_res
    assert v_ok is False
    assert v_code == expected_code
    assert v_res.clear_model is should_clear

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
        sess.applied_model = "claude-opus-4-6"
        sess.confirmed_canonical_model = "anthropic/claude-opus-4-6"
        with eng.write("state") as tx:
            session_writers.confirm_model(tx, session=exec_id, generation=1, model="anthropic/claude-opus-4-6")

        sess._readback_override = lambda: readback
        w = {"pid": os.getpid(), "pid_start": 1, "boot_id": "boot-pr"}
        mid = _seed_passing(eng, session_id=exec_id, generation=1, native_id=f"nid-{label}", witness=w, key=f"k-{label}")
        ans = await sess.send(generation=1, message_id=mid, native_id=f"nid-{label}", witness=w, text="secret", delivery="steer")
        assert ans["status"] == "refused"
        assert ans["code"] == expected_code
        stored_model = eng.read("SELECT model FROM sessions WHERE id = ?", (exec_id,))[0]["model"]
        if should_clear:
            # §5.2:46 & §11.3:39: positive other-provider or other/extra-source report clears model + resident confirmations.
            assert stored_model is None
            assert sess.applied_model is None
            assert sess.confirmed_canonical_model is None
        else:
            # §5.2:46 & §11.3:39: every other refusal preserves previously confirmed sessions.model + resident confirmations.
            assert stored_model == "anthropic/claude-opus-4-6"
            assert sess.applied_model == "claude-opus-4-6"
            assert sess.confirmed_canonical_model == "anthropic/claude-opus-4-6"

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


def test_served_settings_state_ineligible_is_a_confirmed_first_party_route():
    """A Max login is ineligible for server-managed settings (Teams/Enterprise only) and is served none:
    the readback confirms the model exactly as "ok" does; the other route checks still apply."""
    readback = real_get_settings_record()
    body = readback["response"]["response"]
    body["served_settings_state"] = "ineligible"
    ok, model, code, _detail = host_mod._validate_settings_readback(readback)
    assert ok is True and code is None and model == body["applied"]["model"].strip()
    body["sources"] = [{"source": "flagSettings", "settings": {}}, {"source": "policySettings", "settings": {}}]
    ok, _model, code, _detail = host_mod._validate_settings_readback(readback)
    assert ok is False and code == "readback_ineligible"


def test_default_host_loads_provider_catalog_for_claude_and_neon_exclusions(tmp_path, monkeypatch):
    """Host() without model_catalog loads config/allocator-providers.json so Claude and Neon X11 admission works."""
    from claude_headless import channels
    from engine.state import StateRefused
    from test_neon_gate import _fake_neon_script, _plain_scope_spawner
    from test_u23_c1a_host_and_mcp import _offline_world

    eng, h = _offline_world(tmp_path, monkeypatch)
    _seed_protected_world(eng, prog_id="[ap:KO7962]")
    with eng.write(start_write_modules()) as tx:
        programs.birth(
            tx,
            id="[ap:EXCCLD]",
            kind="full",
            started_by="ses_mgr",
            excluded_families=["claude"],
            env={},
            now=100.0,
        )
        programs.birth(
            tx,
            id="[ap:EXCGEM]",
            kind="full",
            started_by="ses_mgr",
            excluded_families=["gemini"],
            env={},
            now=100.0,
        )

    neon_script = _fake_neon_script(tmp_path)
    h.launch_builder = lambda gen_dir, **kw: {
        "argv": [sys.executable, "-c", "import sys; sys.stdin.read()"],
        "env": dict(os.environ),
    }
    h.antigravity.builder = lambda **kw: {
        "argv": [sys.executable, "-u", str(neon_script)],
        "env": dict(os.environ),
        "mcp_servers": [],
    }
    h.antigravity.scope_spawner = _plain_scope_spawner

    async def scenario():
        tail_task = asyncio.create_task(channels.tail_tick(h))
        try:
            # 1. Allowed under rule:no_chinese ([ap:KO7962] / [ap:SWSMP1]): both Claude and Neon admit.
            claude_uid = str(uuid.uuid4())
            claude_res = await h.launch(
                native_uuid=claude_uid,
                cwd=str(tmp_path),
                model="anthropic/claude-opus-5-5",
                effort="high",
                system_prompt="",
                program="[ap:KO7962]",
                auto_initialize=False,
            )
            claude_sess = h.sessions[claude_uid]
            try:
                assert claude_res["execution_id"].startswith("cc-")
            finally:
                await h.stop_session(claude_res["execution_id"], 1, stop_grace_s=1.0, kill_grace_s=1.0)
                await asyncio.wait_for(claude_sess.drained_event.wait(), timeout=5.0)

            neon_res = await h.antigravity.launch(
                model="antigravity/gemini-4-neon",
                effort="xhigh",
                cwd=str(tmp_path),
                program="[ap:KO7962]",
                auto_setup=True,
            )
            neon_sess = h.antigravity.sessions[neon_res["execution_id"].removeprefix("agy-")]
            try:
                assert neon_res["execution_id"].startswith("agy-")
            finally:
                await h.antigravity.close(session_id=neon_res["execution_id"])
                await asyncio.wait_for(neon_sess.drained_event.wait(), timeout=5.0)

            # 2. Excluded families fail closed with the loaded catalog (real enforcement, not bypass).
            with pytest.raises(StateRefused) as claude_exc:
                await h.launch(
                    native_uuid=str(uuid.uuid4()),
                    cwd=str(tmp_path),
                    model="anthropic/claude-opus-5-5",
                    effort="high",
                    system_prompt="",
                    program="[ap:EXCCLD]",
                    auto_initialize=False,
                )
            assert claude_exc.value.code == "not_proved"
            assert "claude" in claude_exc.value.message

            with pytest.raises(StateRefused) as neon_exc:
                await h.antigravity.launch(
                    model="antigravity/gemini-4-neon",
                    effort="xhigh",
                    cwd=str(tmp_path),
                    program="[ap:EXCGEM]",
                    auto_setup=True,
                )
            assert neon_exc.value.code == "not_proved"
            assert "gemini" in neon_exc.value.message
        finally:
            tail_task.cancel()
            await asyncio.gather(tail_task, return_exceptions=True)

    try:
        asyncio.run(scenario())
    finally:
        h.close_stores()
        eng.close()


@pytest.mark.parametrize("kind", ["missing", "corrupt"])
def test_default_host_fails_loudly_on_unreadable_provider_catalog(tmp_path, monkeypatch, capsys, kind):
    """Host() and claude_host.main serve fail loudly before side effects when allocator-providers.json is unreadable."""
    import allocator_providers
    import claude_host

    bad_path = tmp_path / ("missing-providers.json" if kind == "missing" else "corrupt-providers.json")
    if kind == "corrupt":
        bad_path.write_text("{not valid json", encoding="utf-8")

    async def _forbid_serve(self):
        self.close_stores()
        raise AssertionError("Host.serve() must not run when provider catalog is unreadable")

    eng = _open_engine(tmp_path)
    monkeypatch.setattr(allocator_providers, "DATA_PATH", bad_path)
    monkeypatch.setattr(host_mod.Host, "serve", _forbid_serve)
    allocator_providers.load_provider_data.cache_clear()
    unexpected_host = None
    try:
        host_root = tmp_path / f"host-{kind}"
        with pytest.raises(allocator_providers.ProviderDataError):
            unexpected_host = host_mod.Host(root=host_root, socket_path=tmp_path / f"{kind}.sock", engine_store=eng)
        assert not host_root.exists()

        serve_root = tmp_path / f"serve-{kind}"
        rc = claude_host.main(
            ["--state-root", str(serve_root), "--socket-path", str(tmp_path / f"serve-{kind}.sock"), "serve"]
        )
        assert rc == 1
        assert "ProviderDataError" in capsys.readouterr().err
        assert not serve_root.exists()
    finally:
        if unexpected_host is not None:
            unexpected_host.close_stores()
        allocator_providers.load_provider_data.cache_clear()
        eng.close()
