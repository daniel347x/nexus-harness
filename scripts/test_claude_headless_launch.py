"""Offline tests for the headless Claude launch policy: no CLI process, no network, no secret.

Every launch is built from an explicit ``environ`` against a scratch ``run_dir``, and the broker
token file is always redirected into the test's temporary directory, so Dan's real environment and
the real Workflowy broker token are never read or written.
"""
from __future__ import annotations

import hashlib
import inspect
import json
import os
from pathlib import Path
import re
import stat
import sys
import uuid as uuid_module

import pytest

SCRIPTS_DIR = Path(__file__).resolve().parent
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

from claude_headless import launch  # noqa: E402  (path set above)


REPO_ROOT = Path(__file__).resolve().parents[1]
MAINTAINED_PROFILE = REPO_ROOT / "config" / "claude-headless-settings.json"
LAUNCH_SOURCE = REPO_ROOT / "scripts" / "claude_headless" / "launch.py"

TOKEN = "probe-bearer-token-that-must-never-be-recorded"
PROMPT = "You are a launch-policy test seat. Never leave the scratch directory.\n"
SESSION_ID = "3ae84e1e-0d58-47d4-97a9-6111eba2a11d"
ENDPOINT = "http://172.18.176.1:8766/mcp"
MODEL = "claude-haiku-5-5"
EFFORT = "low"

# The scratch limits profile's env block, minus the positive capacity-wait cap U03 removed.
EXPECTED_PROFILE_ENV = {
    "API_TIMEOUT_MS", "API_FORCE_IDLE_TIMEOUT", "CLAUDE_ENABLE_BYTE_WATCHDOG",
    "CLAUDE_ENABLE_STREAM_WATCHDOG", "CLAUDE_STREAM_IDLE_TIMEOUT_MS", "CLAUDE_CODE_RETRY_WATCHDOG",
    "CLAUDE_CODE_MAX_RETRIES", "MCP_TIMEOUT", "MCP_CONNECT_TIMEOUT_MS",
    "CLAUDE_CODE_MCP_STARTUP_WAIT_MS", "MCP_TOOL_TIMEOUT", "CLAUDE_CODE_MCP_TOOL_IDLE_TIMEOUT",
    "CLAUDE_CODE_MCP_AUTO_BACKGROUND_MS", "BASH_DEFAULT_TIMEOUT_MS", "BASH_MAX_TIMEOUT_MS",
    "CLAUDE_CODE_PRINT_BG_WAIT_CEILING_MS", "CLAUDE_ASYNC_AGENT_STALL_TIMEOUT_MS",
    "CLAUDE_CODE_GLOB_TIMEOUT_SECONDS", "CLAUDE_CODE_WEBFETCH_DEADLINE_MS",
    "CLAUDE_CODE_SESSIONEND_HOOKS_TIMEOUT_MS", "CLAUDE_CODE_USER_DIALOG_TIMEOUT_MS",
    "DISABLE_AUTO_COMPACT", "MAX_MCP_OUTPUT_TOKENS", "CLAUDE_CODE_FILE_READ_MAX_OUTPUT_TOKENS",
    "CLAUDE_CODE_MAX_OUTPUT_TOKENS",
    "CLAUDE_CODE_MAX_MCP_DESCRIPTION_LENGTH", "ENABLE_TOOL_SEARCH",
}


@pytest.fixture(autouse=True)
def isolated_broker_token(tmp_path, monkeypatch):
    """Point token resolution at a scratch path so the real broker token is never opened."""
    monkeypatch.setattr(launch, "BROKER_TOKEN_PATH", tmp_path / "broker_token")


def build(tmp_path, **overrides):
    values = {
        "native_uuid": SESSION_ID,
        "cwd": str(tmp_path),
        "model": MODEL,
        "effort": EFFORT,
        "system_prompt": PROMPT,
        "environ": {"PATH": "/usr/bin", "WORKFLOWY_MCP_BEARER": TOKEN},
        "workflowy_url": ENDPOINT,
    }
    values.update(overrides)
    return launch.build_launch(tmp_path, **values)


def pair(argv, flag):
    return argv[argv.index(flag) + 1]


def expected_argv(settings, mcp, prompt, session_flag="--session-id"):
    return [
        launch.CLI,
        "-p",
        "--input-format", "stream-json",
        "--output-format", "stream-json",
        "--verbose",
        "--replay-user-messages",
        "--include-partial-messages",
        "--thinking-display", "summarized",
        "--permission-prompt-tool", "stdio",
        "--permission-prompts", "host",
        "--permission-mode", "manual",
        "--setting-sources", "",
        "--settings", str(settings),
        "--strict-mcp-config",
        "--mcp-config", str(mcp),
        "--model", MODEL,
        "--effort", EFFORT,
        "--append-system-prompt-file", str(prompt),
        "--tools", "default",
        session_flag, SESSION_ID,
    ]


# ---------------------------------------------------------------------------------------------
# Fixed argv
# ---------------------------------------------------------------------------------------------

def test_argv_is_the_exact_fixed_list(tmp_path):
    result = build(tmp_path)
    assert result["argv"] == expected_argv(tmp_path / "settings.json", tmp_path / "mcp.json",
                                           tmp_path / "prompt.md")
    assert all(isinstance(argument, str) for argument in result["argv"])
    assert result["safe"]["argv"] == result["argv"]


def test_argv_carries_no_forbidden_flags_or_extra_arguments(tmp_path):
    argv = build(tmp_path)["argv"]
    for forbidden in (
        "--bare",                          # skips the subscription credentials
        "--dangerously-skip-permissions",
        "--permission-mode-to-bypass",
        "--allowedTools", "--allowed-tools",  # no allow-list: the host decides every tool
        "--max-turns", "--max-budget-usd",    # no turn/budget cap
        "--continue", "--fork-session", "-c",
        "--add-dir", "--system-prompt",  # prompt body paths only, never inline
    ):
        assert forbidden not in argv


def test_build_launch_accepts_no_extra_argv_or_flags(tmp_path):
    parameters = inspect.signature(launch.build_launch).parameters
    assert list(parameters) == [
        "run_dir", "native_uuid", "cwd", "model", "effort", "system_prompt",
        "resume", "environ", "workflowy_url", "snapshot_source", "role",
    ]
    assert parameters["run_dir"].default is inspect.Parameter.empty
    for name, parameter in parameters.items():
        if name != "run_dir":
            assert parameter.kind is inspect.Parameter.KEYWORD_ONLY


def test_resume_switches_the_session_flag_and_keeps_the_uuid(tmp_path):
    argv = build(tmp_path, resume=True)["argv"]
    assert argv == expected_argv(tmp_path / "settings.json", tmp_path / "mcp.json",
                                 tmp_path / "prompt.md", session_flag="--resume")
    safe = build(tmp_path, resume=True)["safe"]
    assert safe["resume"] is True and safe["session_id"] == SESSION_ID


@pytest.mark.parametrize("resume", [False, True])
def test_summarized_thinking_is_pinned_for_fresh_and_resume(tmp_path, resume):
    result = build(tmp_path, resume=resume)
    argv = result["argv"]
    index = argv.index("--include-partial-messages")
    assert argv[index + 1:index + 3] == ["--thinking-display", "summarized"]
    assert argv.count("--thinking-display") == 1
    assert result["safe"]["thinking_display_requested"] == "summarized"
    # Requested display is launch provenance, not a fabricated native readback.
    assert "thinking_display_effective" not in result["safe"]


def test_host_manual_permission_policy_is_explicit(tmp_path):
    argv = build(tmp_path)["argv"]
    assert pair(argv, "--permission-prompt-tool") == "stdio"
    assert pair(argv, "--permission-prompts") == "host"
    assert pair(argv, "--permission-mode") == "manual"
    assert pair(argv, "--setting-sources") == ""


def test_summarized_resume_keeps_immutable_configuration_snapshots(tmp_path):
    old, new = tmp_path / "g000001", tmp_path / "g000002"
    old.mkdir(); new.mkdir()
    first = build(old)
    (old / 'launch.json').write_text(json.dumps(first['safe']))
    before = {name: (old / name).read_bytes() for name in ("prompt.md", "settings.json", "mcp.json")}
    resumed = build(new, resume=True, snapshot_source=str(old))
    assert pair(resumed["argv"], "--thinking-display") == "summarized"
    assert resumed["safe"]["thinking_display_requested"] == "summarized"
    for name, data in before.items():
        assert (old / name).read_bytes() == data
        assert (new / name).read_bytes() == data
    for key in ("prompt_sha256", "settings_sha256", "mcp_sha256"):
        assert resumed["safe"][key] == first["safe"][key]


# ---------------------------------------------------------------------------------------------
# Prompt body, secret and the safe launch record
# ---------------------------------------------------------------------------------------------

def test_prompt_body_is_written_privately_and_never_enters_argv(tmp_path):
    result = build(tmp_path)
    assert (tmp_path / "prompt.md").read_text(encoding="utf-8") == PROMPT
    assert not any(PROMPT.strip() in argument for argument in result["argv"])
    assert result["safe"]["prompt_sha256"] == hashlib.sha256(PROMPT.encode("utf-8")).hexdigest()


def test_safe_record_is_json_serializable_and_free_of_prompt_secret_and_env_values(tmp_path):
    result = build(tmp_path, environ={
        "PATH": "/usr/bin",
        "ENV_SENTINEL_VALUE": "env-value-4f19",
        "WORKFLOWY_MCP_BEARER": TOKEN,
    })
    safe = result["safe"]
    blob = json.dumps(safe)
    assert TOKEN not in blob
    assert PROMPT.strip() not in blob
    assert "env-value-4f19" not in blob
    assert set(safe) == {
        "cli", "argv", "session_id", "resume", "cwd", "model", "effort", "workflowy_url",
        "run_dir", "paths", "prompt_sha256", "settings_sha256", "mcp_sha256", "profile_sha256",
        "removed_env_names",
        "thinking_display_requested",
        "role_policy",
    }
    assert safe["cli"] == launch.CLI
    assert safe["paths"] == {
        "prompt": str(tmp_path / "prompt.md"),
        "settings": str(tmp_path / "settings.json"),
        "mcp": str(tmp_path / "mcp.json"),
    }
    assert len(safe["prompt_sha256"]) == 64


def test_secret_lives_only_in_the_child_environment(tmp_path):
    result = build(tmp_path)
    assert result["env"]["WORKFLOWY_MCP_BEARER"] == TOKEN
    assert TOKEN not in json.dumps(result["safe"])
    assert TOKEN.encode("utf-8") not in (tmp_path / "mcp.json").read_bytes()
    assert b"Bearer ${WORKFLOWY_MCP_BEARER}" in (tmp_path / "mcp.json").read_bytes()
    assert TOKEN not in (tmp_path / "settings.json").read_text(encoding="utf-8")


def test_bearer_falls_back_to_the_broker_token_file(tmp_path):
    launch.BROKER_TOKEN_PATH.write_bytes(b"broker-file-token-77\r\n")
    result = build(tmp_path, environ={"PATH": "/usr/bin"})
    assert result["env"]["WORKFLOWY_MCP_BEARER"] == "broker-file-token-77"


def test_inherited_bearer_wins_over_the_token_file(tmp_path):
    launch.BROKER_TOKEN_PATH.write_bytes(b"stale-file-token\n")
    result = build(tmp_path, environ={"PATH": "/usr/bin", "WORKFLOWY_MCP_BEARER": TOKEN})
    assert result["env"]["WORKFLOWY_MCP_BEARER"] == TOKEN


def test_missing_or_empty_bearer_fails_closed(tmp_path):
    with pytest.raises(RuntimeError):
        build(tmp_path, environ={"PATH": "/usr/bin"})
    launch.BROKER_TOKEN_PATH.write_bytes(b" \r\n")
    with pytest.raises(RuntimeError):
        build(tmp_path, environ={"PATH": "/usr/bin"})


# ---------------------------------------------------------------------------------------------
# Environment sanitization
# ---------------------------------------------------------------------------------------------

HOSTILE_ENVIRONMENT = {
    "PATH": "/usr/bin",
    "KEEP_ME": "yes",
    "ANTHROPIC_API_KEY": "sk-ant-inherited",
    "ANTHROPIC_AUTH_TOKEN": "auth-token-inherited",
    "CLAUDE_CODE_OAUTH_TOKEN": "oauth-token-inherited",
    "ANTHROPIC_BASE_URL": "https://api.example.invalid",
    "ANTHROPIC_VERTEX_BASE_URL": "https://vertex.example.invalid",
    "ANTHROPIC_BEDROCK_BASE_URL": "https://bedrock.example.invalid",
    "ANTHROPIC_CUSTOM_HEADERS": "Authorization: Bearer inherited",
    "CLAUDE_CODE_SIMPLE": "1",
    "CLAUDE_CODE_USE_BEDROCK": "1",
    "CLAUDE_CODE_USE_VERTEX": "1",
    "CLAUDE_CODE_API_KEY_HELPER_TTL_MS": "60000",
    "CLAUDE_CODE_RETRY_WATCHDOG_MAX_WAIT_MS": "600000",
    "CLAUDE_CODE_MAX_TURNS": "3",
    "CLAUDE_CODE_MAX_BUDGET_USD": "1",
    "CLAUDE_CONFIG_DIR": "/alternate/auth",
    "ANTHROPIC_MODEL": "api-model-remap",
    "ANTHROPIC_DEFAULT_HAIKU_MODEL": "api-haiku-remap",
    "CLAUDE_CODE_API_KEY_HELPER": "helper-command",
    "CLAUDE_CODE_FAST_MODE": "1",
    "MAX_STRUCTURED_OUTPUT_RETRIES": "1",
    "WORKFLOWY_MCP_BEARER": TOKEN,
}


def test_inherited_max_defeating_variables_are_removed_and_named(tmp_path):
    hostile = dict(HOSTILE_ENVIRONMENT)
    result = build(tmp_path, environ=hostile)
    environment = result["env"]
    expected_removed = sorted(name for name in hostile
                              if name not in ("PATH", "KEEP_ME", "WORKFLOWY_MCP_BEARER"))
    assert result["safe"]["removed_env_names"] == expected_removed
    for name in expected_removed:
        assert name not in environment
    assert environment["KEEP_ME"] == "yes"
    assert environment["PATH"] == "/usr/bin"
    assert environment["WORKFLOWY_MCP_BEARER"] == TOKEN
    blob = json.dumps(result["safe"])
    for value in ("sk-ant-inherited", "auth-token-inherited", "oauth-token-inherited",
                  "https://api.example.invalid", "Bearer inherited"):
        assert value not in blob
    assert hostile == HOSTILE_ENVIRONMENT  # the caller's mapping is never mutated


def test_the_profile_environment_overrides_inherited_short_values(tmp_path):
    result = build(tmp_path, environ={
        "PATH": "/usr/bin",
        "WORKFLOWY_MCP_BEARER": TOKEN,
        "API_TIMEOUT_MS": "5000",
        "MCP_TOOL_TIMEOUT": "1000",
        "CLAUDE_CODE_MAX_OUTPUT_TOKENS": "512",
        "DISABLE_AUTO_COMPACT": "0",
    })
    environment = result["env"]
    assert environment["API_TIMEOUT_MS"] == "3600000"
    assert environment["MCP_TOOL_TIMEOUT"] == "3600000"
    assert environment["CLAUDE_CODE_MAX_OUTPUT_TOKENS"] == "128000"
    assert environment["DISABLE_AUTO_COMPACT"] == "1"


def test_sanitize_environment_is_a_pure_copy_and_reports_names_only(tmp_path):
    source = {
        "A": "1",
        "ANTHROPIC_API_KEY": "x",
        "CLAUDE_CODE_USE_FOUNDRY": "1",
        "ANTHROPIC_FOUNDRY_BASE_URL": "https://foundry.example.invalid",
        "KEEP": "2",
    }
    sanitized, removed = launch.sanitize_environment(source)
    assert sanitized == {"A": "1", "KEEP": "2"}
    assert removed == ["ANTHROPIC_API_KEY", "ANTHROPIC_FOUNDRY_BASE_URL", "CLAUDE_CODE_USE_FOUNDRY"]
    assert source["ANTHROPIC_API_KEY"] == "x"  # not mutated
    default_sanitized, default_removed = launch.sanitize_environment()
    assert isinstance(default_sanitized, dict) and isinstance(default_removed, list)


def test_sanitize_environment_refuses_non_string_entries():
    with pytest.raises(ValueError):
        launch.sanitize_environment({"PATH": "/usr/bin", "BAD": None})


# ---------------------------------------------------------------------------------------------
# The maintained profile
# ---------------------------------------------------------------------------------------------

def test_maintained_profile_is_the_hour_profile_without_the_capacity_wait_cap(tmp_path):
    profile = json.loads(MAINTAINED_PROFILE.read_text(encoding="utf-8"))
    assert set(profile["env"]) == EXPECTED_PROFILE_ENV
    assert "CLAUDE_CODE_RETRY_WATCHDOG_MAX_WAIT_MS" not in profile["env"]
    assert profile["env"]["CLAUDE_CODE_RETRY_WATCHDOG"] == "1"
    assert profile["env"]["API_TIMEOUT_MS"] == "3600000"
    assert profile["env"]["MCP_TOOL_TIMEOUT"] == "3600000"
    assert profile["autoMemoryEnabled"] is False
    assert profile["fastMode"] is False
    assert profile["autoCompactEnabled"] is False
    assert profile["idleCompaction"] is False
    assert "permissions" not in profile and "apiKeyHelper" not in profile

    result = build(tmp_path)
    assert result["profile"] == profile
    assert json.loads((tmp_path / "settings.json").read_text(encoding="utf-8")) == profile
    assert result["safe"]["settings_sha256"] == hashlib.sha256(
        (tmp_path / "settings.json").read_bytes()).hexdigest()
    assert result["safe"]["profile_sha256"] == hashlib.sha256(
        MAINTAINED_PROFILE.read_bytes()).hexdigest()


DRIFT_CASES = {
    "positive capacity-wait cap returns": lambda profile: profile["env"].update(
        {"CLAUDE_CODE_RETRY_WATCHDOG_MAX_WAIT_MS": "3600000"}),
    "retry watchdog off": lambda profile: profile["env"].update(
        {"CLAUDE_CODE_RETRY_WATCHDOG": "0"}),
    "auto memory on": lambda profile: profile.update({"autoMemoryEnabled": True}),
    "fast mode on": lambda profile: profile.update({"fastMode": True}),
    "auto compact on": lambda profile: profile.update({"autoCompactEnabled": True}),
    "allow-list added": lambda profile: profile.update({"permissions": {"allow": ["Bash"]}}),
    "helper added": lambda profile: profile.update({"apiKeyHelper": "/bin/leak"}),
    "sanitized variable in env": lambda profile: profile["env"].update(
        {"ANTHROPIC_API_KEY": "sk-ant-profile"}),
    "env value not a string": lambda profile: profile["env"].update({"API_TIMEOUT_MS": 3600000}),
    "env block missing": lambda profile: profile.pop("env"),
}


@pytest.mark.parametrize("case", sorted(DRIFT_CASES))
def test_a_drifted_profile_refuses_the_launch(tmp_path, monkeypatch, case):
    profile = json.loads(MAINTAINED_PROFILE.read_text(encoding="utf-8"))
    DRIFT_CASES[case](profile)
    drifted = tmp_path / f"drifted-{uuid_module.uuid4().hex}.json"
    drifted.write_text(json.dumps(profile), encoding="utf-8")
    monkeypatch.setattr(launch, "PROFILE_PATH", drifted)
    with pytest.raises(ValueError):
        build(tmp_path)


def test_an_unreadable_or_invalid_profile_fails_with_runtime_error_or_value_error(tmp_path, monkeypatch):
    missing = tmp_path / "absent-profile.json"
    monkeypatch.setattr(launch, "PROFILE_PATH", missing)
    with pytest.raises(RuntimeError):
        build(tmp_path)
    broken = tmp_path / "broken-profile.json"
    broken.write_text("{not json", encoding="utf-8")
    monkeypatch.setattr(launch, "PROFILE_PATH", broken)
    with pytest.raises(ValueError):
        build(tmp_path)


# ---------------------------------------------------------------------------------------------
# Workflowy endpoint
# ---------------------------------------------------------------------------------------------

def test_explicit_endpoint_wins_and_lands_in_mcp_and_record(tmp_path):
    result = build(tmp_path, workflowy_url="https://workflowy.example:8443/mcp")
    assert result["safe"]["workflowy_url"] == "https://workflowy.example:8443/mcp"
    server = json.loads((tmp_path / "mcp.json").read_text(encoding="utf-8"))["mcpServers"]["workflowy"]
    assert server["url"] == "https://workflowy.example:8443/mcp"


def test_environment_endpoint_is_used_when_no_argument_is_given(tmp_path):
    result = build(tmp_path, workflowy_url=None, environ={
        "PATH": "/usr/bin",
        "WORKFLOWY_MCP_URL": "http://10.0.0.9:8766/mcp",
        "WORKFLOWY_MCP_BEARER": TOKEN,
    })
    assert result["safe"]["workflowy_url"] == "http://10.0.0.9:8766/mcp"


def test_endpoint_derives_from_the_default_gateway_when_nothing_is_given(tmp_path, monkeypatch):
    monkeypatch.setattr(launch, "default_gateway_ip", lambda: "172.18.176.1")
    result = build(tmp_path, workflowy_url=None, environ={
        "PATH": "/usr/bin",
        "WORKFLOWY_MCP_BEARER": TOKEN,
    })
    assert result["safe"]["workflowy_url"] == "http://172.18.176.1:8766/mcp"


def test_default_gateway_ip_reads_the_proc_route_table():
    if os.name != "posix" or not Path("/proc/net/route").exists():
        with pytest.raises(RuntimeError):
            launch.default_gateway_ip()
        return
    assert re.fullmatch(r"(?:\d{1,3}\.){3}\d{1,3}", launch.default_gateway_ip())


@pytest.mark.parametrize("bad_endpoint", [
    "http://user:pass@172.18.176.1:8766/mcp",
    "http://user@172.18.176.1:8766/mcp",
    "http://172.18.176.1:8766/mcp?token=private",
    "http://172.18.176.1:8766/mcp#private",
    "ftp://172.18.176.1:8766/mcp",
    "file:///mcp",
    "http:///mcp",
    "http://ho st:8766/mcp",
    "http://172.18.176.1:8766/mcp\n",
    "  http://172.18.176.1:8766/mcp",
    "not a url",
    "",
])
def test_unsafe_or_malformed_endpoints_are_refused(tmp_path, bad_endpoint):
    with pytest.raises(ValueError):
        build(tmp_path, workflowy_url=bad_endpoint)


def test_an_unsafe_environment_endpoint_is_refused_too(tmp_path):
    with pytest.raises(ValueError):
        build(tmp_path, workflowy_url=None, environ={
            "WORKFLOWY_MCP_BEARER": TOKEN,
            "WORKFLOWY_MCP_URL": "http://user:pass@172.18.176.1:8766/mcp",
        })


# ---------------------------------------------------------------------------------------------
# MCP config
# ---------------------------------------------------------------------------------------------

def test_mcp_config_is_one_strict_http_server_with_an_hour_timeout(tmp_path):
    result = build(tmp_path)
    mcp = json.loads((tmp_path / "mcp.json").read_text(encoding="utf-8"))
    assert set(mcp["mcpServers"]) == {"workflowy", "context"}
    server = mcp["mcpServers"]["workflowy"]
    assert server["type"] == "http"
    assert server["url"] == ENDPOINT
    assert server["timeout"] == launch.MCP_SERVER_TIMEOUT_MS == 3600000
    assert server["headers"] == {"Authorization": "Bearer ${WORKFLOWY_MCP_BEARER}"}
    assert "--strict-mcp-config" in result["argv"]
    assert pair(result["argv"], "--mcp-config") == str(tmp_path / "mcp.json")
    assert result["safe"]["mcp_sha256"] == hashlib.sha256(
        (tmp_path / "mcp.json").read_bytes()).hexdigest()


# ---------------------------------------------------------------------------------------------
# Input validation and privacy of the run directory
# ---------------------------------------------------------------------------------------------

def test_input_validation_fails_closed(tmp_path):
    missing = tmp_path / "absent"
    with pytest.raises(ValueError):
        launch.build_launch(missing, native_uuid=SESSION_ID, cwd=str(tmp_path), model=MODEL,
                            effort=EFFORT, system_prompt=PROMPT)
    a_file = tmp_path / "not-a-directory"
    a_file.write_text("x", encoding="utf-8")
    with pytest.raises(ValueError):
        build(a_file)

    with pytest.raises(ValueError):
        build(tmp_path, cwd=str(missing))
    with pytest.raises(ValueError):
        build(tmp_path, cwd="relative/dir")

    for bad_uuid in ("not-a-uuid", "", 42, None):
        with pytest.raises(ValueError):
            build(tmp_path, native_uuid=bad_uuid)
    for bad_model in ("", "-haiku", "two words", "model\n", 7):
        with pytest.raises(ValueError):
            build(tmp_path, model=bad_model)
    for bad_effort in ("", "extreme", "LOW", "high ", None):
        with pytest.raises(ValueError):
            build(tmp_path, effort=bad_effort)
    with pytest.raises(ValueError):
        build(tmp_path, system_prompt=None)
    with pytest.raises(ValueError):
        build(tmp_path, resume="yes")


def test_a_braced_or_upper_case_uuid_is_canonicalized(tmp_path):
    braced = "{" + SESSION_ID.upper() + "}"
    result = build(tmp_path, native_uuid=braced)
    assert pair(result["argv"], "--session-id") == SESSION_ID
    assert result["safe"]["session_id"] == SESSION_ID


def test_valid_models_and_efforts_are_accepted(tmp_path):
    for effort in launch.EFFORT_LEVELS:
        assert pair(build(tmp_path, effort=effort)["argv"], "--effort") == effort
    for model in ("haiku", "sonnet", "opus", "claude-sonnet-5-5", "claude-opus-5-5"):
        assert pair(build(tmp_path, model=model)["argv"], "--model") == model
    for model in ('gpt-6', 'fable', 'claude-opus-5-5[1m]', 'default'):
        with pytest.raises(ValueError, match='unqualified'):
            build(tmp_path, model=model)


@pytest.mark.skipif(os.name != "posix", reason="POSIX permission bits only")
def test_snapshots_are_written_with_owner_only_permissions(tmp_path):
    build(tmp_path)
    for name in ("prompt.md", "settings.json", "mcp.json"):
        mode = stat.S_IMODE(os.stat(tmp_path / name).st_mode)
        assert mode == 0o600, f"{name} mode {oct(mode)}"
    (tmp_path / "mcp.json").chmod(0o666)
    build(tmp_path)
    assert stat.S_IMODE(os.stat(tmp_path / "mcp.json").st_mode) == 0o600


def test_snapshots_are_overwritten_not_appended(tmp_path):
    build(tmp_path)
    build(tmp_path, system_prompt="second prompt only\n")
    assert (tmp_path / "prompt.md").read_text(encoding="utf-8") == "second prompt only\n"
    json.loads((tmp_path / "settings.json").read_text(encoding="utf-8"))
    json.loads((tmp_path / "mcp.json").read_text(encoding="utf-8"))
    first, second = build(tmp_path), build(tmp_path)
    assert first["safe"]["settings_sha256"] == second["safe"]["settings_sha256"]


def test_the_launch_module_keeps_its_opc_basic_beacon():
    source = LAUNCH_SOURCE.read_text(encoding="utf-8")
    assert "@beacon[" in source
    assert "id=claude-headless@build_launch" in source
    assert "slice_labels=opc-basic" in source


def test_the_launch_module_has_no_logging_surface_at_all():
    """The bearer token cannot leak into a log if the policy module never logs."""
    source = LAUNCH_SOURCE.read_text(encoding="utf-8")
    assert "import logging" not in source
    assert "print(" not in source
    assert "sys.stderr" not in source
