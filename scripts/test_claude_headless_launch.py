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
import workflowy_endpoint  # noqa: E402  (path set above)


REPO_ROOT = Path(__file__).resolve().parents[1]
MAINTAINED_PROFILE = REPO_ROOT / "config" / "claude-headless-settings.json"
LAUNCH_SOURCE = REPO_ROOT / "scripts" / "claude_headless" / "launch.py"

TOKEN = "probe-bearer-token-that-must-never-be-recorded"
PROMPT = "You are a launch-policy test seat. Never leave the scratch directory.\n"
SESSION_ID = "3ae84e1e-0d58-47d4-97a9-6111eba2a11d"
FORK_ID = "7c1d2a9e-5b44-4f0e-8d21-0a6f3e9b4c11"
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


DEFAULT_ACCOUNT = {
    "label": "default",
    "config_dir": None,
    "identity": "oauth:fixture@example.invalid",
    "epoch": 1,
}


def stage_workflowy_config(root: Path, *, url: str = ENDPOINT, token: str = TOKEN) -> tuple[Path, Path]:
    """Write a private opencode.json + token file under ``root`` for workflowy_endpoint."""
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
    return cfg_path, tok_path


@pytest.fixture(autouse=True)
def isolated_broker_token(tmp_path, monkeypatch):
    """Use scratch Workflowy config/token and account paths; never read real config or broker token."""
    cfg_path, _ = stage_workflowy_config(tmp_path)
    monkeypatch.setattr(workflowy_endpoint, "DEFAULT_OPENCODE_CONFIG", cfg_path)
    monkeypatch.setenv('HOME', str(tmp_path / 'home'))


def build(tmp_path, **overrides):
    values = {
        "native_uuid": SESSION_ID,
        "cwd": str(tmp_path),
        "model": MODEL,
        "effort": EFFORT,
        "system_prompt": PROMPT,
        "environ": {"PATH": "/usr/bin"},
        "workflowy_url": ENDPOINT,
        "account": dict(DEFAULT_ACCOUNT),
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
        # The repository's explicit worker policy (U1a): collectable; every seat role now carries
        # Edit/Write and the web tools, no Agent.
        "--tools", "Bash,Read,Edit,Write,Grep,Glob,WebFetch,WebSearch,TaskStop",
        "--disable-slash-commands",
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


FORBIDDEN_FLAGS = (
    "--bare",                          # skips the subscription credentials
    "--dangerously-skip-permissions",
    "--permission-mode-to-bypass",
    "--allowedTools", "--allowed-tools",  # no allow-list: the host decides every tool
    "--max-turns", "--max-budget-usd",    # no turn/budget cap
    "--continue", "--fork-session", "-c",
    "--add-dir", "--system-prompt",  # prompt body paths only, never inline
)


def test_argv_carries_no_forbidden_flags_or_extra_arguments(tmp_path):
    """`--fork-session` stays forbidden on every launch except a fork (fork_from), which carries it exactly once."""
    old, new = tmp_path / "g000001", tmp_path / "g000002"
    old.mkdir(); new.mkdir()
    first = build(old)
    (old / "launch.json").write_text(json.dumps(first["safe"]), encoding="utf-8")
    for argv in (first["argv"], build(new, resume=True, snapshot_source=str(old))["argv"]):
        for forbidden in FORBIDDEN_FLAGS:
            assert forbidden not in argv
    fork = build(new, native_uuid=FORK_ID, fork_from=SESSION_ID, snapshot_source=str(old))["argv"]
    assert fork.count("--fork-session") == 1
    for forbidden in FORBIDDEN_FLAGS:
        if forbidden != "--fork-session":
            assert forbidden not in fork


def test_build_launch_accepts_no_extra_argv_or_flags(tmp_path):
    parameters = inspect.signature(launch.build_launch).parameters
    assert list(parameters) == [
        "run_dir", "native_uuid", "cwd", "model", "effort", "system_prompt",
        "resume", "environ", "workflowy_url", "snapshot_source", "role", "fork_from", "account",
        "annual_credential", "verified_monthly", "generation", "write", "quick_worker_agents_sha256",
        "sealed_writer", "output_tokens",
    ]
    assert parameters["run_dir"].kind is inspect.Parameter.POSITIONAL_OR_KEYWORD
    assert parameters["run_dir"].default is inspect.Parameter.empty
    assert all(p.kind is inspect.Parameter.KEYWORD_ONLY for p in list(parameters.values())[1:])
    assert parameters["annual_credential"].default is None
    assert parameters["verified_monthly"].default is False
    # Line R2 ([ap:BQKQDF] 139): the snapshots' writer (group sync's, from Host.launch), never a flag or an argv entry.
    assert parameters["write"].default is None
    written = []
    def write(path, data):
        written.append(path.name)
        path.write_bytes(data)
    assert build(tmp_path, write=write)["argv"] == build(tmp_path)["argv"]
    assert sorted(written) == ["mcp.json", "prompt.md", "settings.json"]
    with pytest.raises(TypeError, match="unexpected keyword argument 'extra_argv'"):
        build(tmp_path, extra_argv=["--max-turns", "1"])

    fixed = expected_argv(tmp_path / "settings.json", tmp_path / "mcp.json", tmp_path / "prompt.md")
    with pytest.raises(ValueError, match="annual_login_refused"):
        build(tmp_path, annual_credential=object())
    monthly = build(tmp_path, verified_monthly=True)
    assert monthly["argv"] == monthly["safe"]["argv"] == fixed
    assert "CLAUDE_CODE_OAUTH_TOKEN" not in monthly["env"]


def test_resume_switches_the_session_flag_and_keeps_the_uuid(tmp_path):
    argv = build(tmp_path, resume=True)["argv"]
    assert argv == expected_argv(tmp_path / "settings.json", tmp_path / "mcp.json",
                                 tmp_path / "prompt.md", session_flag="--resume")
    safe = build(tmp_path, resume=True)["safe"]
    assert safe["resume"] is True and safe["session_id"] == SESSION_ID


def base_snapshot(tmp_path, **overrides):
    """A base's stored generation (its launch.json written as the host writes it) and an empty run dir for a fork."""
    base, fork = tmp_path / "base-g000001", tmp_path / "fork-g000001"
    base.mkdir(); fork.mkdir()
    first = build(base, **overrides)
    (base / "launch.json").write_text(json.dumps(first["safe"]), encoding="utf-8")
    return base, fork, first


def test_a_fork_resumes_the_base_with_fork_session_and_its_own_preset_id(tmp_path):
    base, fork, _ = base_snapshot(tmp_path)
    result = build(fork, native_uuid=FORK_ID, fork_from=SESSION_ID, snapshot_source=str(base), effort="high")
    expected = expected_argv(fork / "settings.json", fork / "mcp.json", fork / "prompt.md")[:-2]
    expected[expected.index("--effort") + 1] = "high"     # a level change keeps the cache (Part A, T4)
    assert result["argv"] == expected + ["--resume", SESSION_ID, "--fork-session", "--session-id", FORK_ID]
    safe = result["safe"]
    assert safe["argv"] == result["argv"] and safe["session_id"] == FORK_ID and safe["resume"] is False
    assert safe["forked_from"] == SESSION_ID and safe["fork_snapshot_source"] == str(base)


def test_a_fork_writes_the_base_snapshot_bytes_exactly(tmp_path):
    """Identical prompt, settings and MCP bytes are what make the fork's first call read the base from the cache."""
    base, fork, first = base_snapshot(tmp_path)
    result = build(fork, native_uuid=FORK_ID, fork_from=SESSION_ID, snapshot_source=str(base))
    for name in ("prompt.md", "settings.json", "mcp.json"):
        assert (fork / name).read_bytes() == (base / name).read_bytes()
    for key in ("prompt_sha256", "settings_sha256", "mcp_sha256"):
        assert result["safe"][key] == first["safe"][key]
    assert result["safe"]["role_policy"] == first["safe"]["role_policy"]
    assert result["safe"]["workflowy_url_changed"] is False


def test_a_fork_migrates_only_a_moved_config_url(tmp_path, monkeypatch):
    cfg_path, _ = stage_workflowy_config(tmp_path, url="http://172.18.176.1:8766/mcp")
    monkeypatch.setattr(workflowy_endpoint, "DEFAULT_OPENCODE_CONFIG", cfg_path)
    env = {"PATH": "/usr/bin"}
    base, fork, _ = base_snapshot(tmp_path, workflowy_url=None, environ=env)
    cfg_path2, _ = stage_workflowy_config(tmp_path, url="http://172.31.0.1:8766/mcp")
    monkeypatch.setattr(workflowy_endpoint, "DEFAULT_OPENCODE_CONFIG", cfg_path2)
    result = build(fork, native_uuid=FORK_ID, fork_from=SESSION_ID, snapshot_source=str(base),
                   workflowy_url=None, environ=env)
    assert result["safe"]["workflowy_url"] == "http://172.31.0.1:8766/mcp"
    assert result["safe"]["workflowy_url_source"] == "config"
    assert (fork / "settings.json").read_bytes() == (base / "settings.json").read_bytes()
    assert launch.mcp_url_only_change((base / "mcp.json").read_bytes(), (fork / "mcp.json").read_bytes())["url_only"]


def test_a_fork_refuses_what_would_not_be_a_fork_of_that_base(tmp_path, manager_doctrine):
    base, fork, _ = base_snapshot(tmp_path)
    cases = [
        (dict(fork_from=SESSION_ID, snapshot_source=str(base), resume=True), "never a resume"),
        (dict(fork_from=SESSION_ID), "snapshot_source"),
        (dict(native_uuid=SESSION_ID, fork_from=SESSION_ID, snapshot_source=str(base)), "cannot fork itself"),
        (dict(fork_from=SESSION_ID, snapshot_source=str(base), role="manager"), "never runs as a Manager"),
        (dict(fork_from=SESSION_ID, snapshot_source=str(base), role="manager_sub"), "never runs as a Manager"),
        (dict(fork_from="not-a-uuid", snapshot_source=str(base)), "valid UUID"),
        (dict(fork_from=SESSION_ID, snapshot_source=str(base), system_prompt="another persona\n"),
         "fork prompt differs"),
        (dict(snapshot_source=str(base)), "resume or a fork only"),
    ]
    for overrides, message in cases:
        with pytest.raises(ValueError, match=message):
            build(fork, **{"native_uuid": FORK_ID, **overrides})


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
        "workflowy_url_source",
        "run_dir", "paths", "prompt_sha256", "settings_sha256", "mcp_sha256", "profile_sha256",
        "removed_env_names",
        "thinking_display_requested",
        "role_policy",
        "collector_envelope", "account",
        "companion_source",
    }
    assert safe["workflowy_url_source"] == "explicit"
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


def test_bearer_reads_exclusively_from_workflowy_endpoint_and_ignores_env(tmp_path, monkeypatch):
    cfg_path, _ = stage_workflowy_config(tmp_path, token="broker-file-token-77")
    monkeypatch.setattr(workflowy_endpoint, "DEFAULT_OPENCODE_CONFIG", cfg_path)
    result = build(tmp_path, environ={"PATH": "/usr/bin", "WORKFLOWY_MCP_BEARER": "ignored-env-token"})
    assert result["env"]["WORKFLOWY_MCP_BEARER"] == "broker-file-token-77"
    assert not hasattr(launch, "BROKER_TOKEN_PATH")


def test_missing_or_empty_bearer_fails_closed(tmp_path, monkeypatch):
    monkeypatch.setattr(workflowy_endpoint, "DEFAULT_OPENCODE_CONFIG", tmp_path / "missing-opencode.json")
    with pytest.raises(workflowy_endpoint.WorkflowyEndpointError):
        build(tmp_path, environ={"PATH": "/usr/bin", "WORKFLOWY_MCP_BEARER": TOKEN})
    cfg_path, tok_path = stage_workflowy_config(tmp_path, token="   ")
    tok_path.write_bytes(b" \r\n")
    monkeypatch.setattr(workflowy_endpoint, "DEFAULT_OPENCODE_CONFIG", cfg_path)
    with pytest.raises(workflowy_endpoint.WorkflowyEndpointError):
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
    "CLAUDE_SECURESTORAGE_CONFIG_DIR": "/alternate/credential-store",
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
        "SHELL": "/bin/bash",
        "ANTHROPIC_API_KEY": "x",
        "CLAUDE_CODE_USE_FOUNDRY": "1",
        "ANTHROPIC_FOUNDRY_BASE_URL": "https://foundry.example.invalid",
        "KEEP": "2",
    }
    sanitized, removed = launch.sanitize_environment(source)
    assert sanitized == {"A": "1", "SHELL": "/bin/bash", "KEEP": "2"}
    assert removed == ["ANTHROPIC_API_KEY", "ANTHROPIC_FOUNDRY_BASE_URL", "CLAUDE_CODE_USE_FOUNDRY"]
    assert source["ANTHROPIC_API_KEY"] == "x"  # not mutated
    default_sanitized, default_removed = launch.sanitize_environment()
    assert isinstance(default_sanitized, dict) and isinstance(default_removed, list)


def test_sanitize_environment_refuses_non_string_entries():
    with pytest.raises(ValueError):
        launch.sanitize_environment({"PATH": "/usr/bin", "BAD": None})


# The host was started by a Claude tool call. These caller-local names poisoned every production
# launch envelope, even though its explicit tools/settings/native settlement proof were qualified.
PARENT_SESSION_ENVIRONMENT = {
    "CLAUDECODE": "1",
    "CLAUDE_CODE_CHILD_SESSION": "parent-child-sentinel",
    "CLAUDE_CODE_CHILD_NOTES_DIR": "/parent/notes-directory-sentinel",
    "CLAUDE_CODE_ENTRYPOINT": "parent-entrypoint-sentinel",
    "CLAUDE_CODE_EXECPATH": "/parent/runtime-sentinel",
    "CLAUDE_CODE_LAUNCHED_BY_SESSION_IDS": "parent-launched-by-sentinel",
    "CLAUDE_CODE_MESSAGING_SOCKET": "/parent/messaging-sentinel.sock",
    "CLAUDE_CODE_MESSAGING_TOKEN": "parent-messaging-secret-sentinel",
    "CLAUDE_CODE_SESSION_ATTENDED": "parent-attended-sentinel",
    "CLAUDE_CODE_SESSION_ID": "parent-session-sentinel",
    "CLAUDE_CODE_STARTER_MAY_HOLD_CONNECTOR_FILE": "parent-starter-connector-sentinel",
    "CLAUDE_CODE_STARTER_READS_FOLDER_SETTINGS": "parent-starter-reads-folder-settings-sentinel",
    "CLAUDE_CODE_STARTER_SAVES_NOTHING": "parent-starter-saves-nothing-sentinel",
    "CLAUDE_EFFORT": "parent-effort-sentinel",
    "CLAUDE_PID": "987654321",
}


@pytest.mark.parametrize("role,mode", [
    (role, mode) for role in ("manager", "manager_sub", "conductor", "worker", "helper", "base")
    for mode in ("fresh", "resume", "fork") if (role, mode) not in (("manager", "fork"), ("manager_sub", "fork"))
])
def test_parent_claude_context_is_stripped_before_envelope_for_every_launch(tmp_path, mode, role):
    old, new = tmp_path / "g000001", tmp_path / "g000002"
    old.mkdir(); new.mkdir()
    first = build(old, role=role)
    (old / "launch.json").write_text(json.dumps(first["safe"]), encoding="utf-8")
    inherited = {"PATH": "/usr/bin", "WORKFLOWY_MCP_BEARER": TOKEN, **PARENT_SESSION_ENVIRONMENT}
    before = dict(inherited)
    extra = ({"resume": True, "snapshot_source": str(old)} if mode == "resume" else
             {"fork_from": SESSION_ID, "native_uuid": FORK_ID, "snapshot_source": str(old)}
             if mode == "fork" else {})
    result = build(new, role=role, environ=inherited, **extra)
    assert inherited == before
    assert result["safe"]["removed_env_names"] == sorted(PARENT_SESSION_ENVIRONMENT)
    assert not (set(PARENT_SESSION_ENVIRONMENT) & result["env"].keys())
    assert result["safe"]["collector_envelope"]["eligible"] is True
    assert result["safe"]["collector_envelope"]["facts"]["unknown_env_names"] == []
    # Exact snapshots on resume/fork, and no inherited identity or private messaging capability
    # persisted by any path. A new process regenerates its own native context, never the parent's.
    if mode != "fresh":
        for name in ("prompt.md", "settings.json", "mcp.json"):
            assert (new / name).read_bytes() == (old / name).read_bytes()
    recorded = json.dumps(result["safe"]) + "".join(path.read_text() for path in new.iterdir())
    for name, value in PARENT_SESSION_ENVIRONMENT.items():
        if name != "CLAUDECODE":  # the ubiquitous '1' is not a unique value sentinel
            assert value not in recorded


@pytest.mark.parametrize("mode", ["resume", "fork"])
def test_old_parent_notes_envelope_is_not_reused_for_a_new_generation(tmp_path, mode):
    """A generation launched before V1b stored an ineligible envelope naming the child notes directory.

    That name is the child rule's now (an inherited one never reaches the child), so a resume or fork builds a fresh
    eligible envelope while reusing the stored prompt, settings and mcp snapshots unchanged (P5 §3.4).
    """
    old, new = tmp_path / "g000001", tmp_path / "g000002"
    old.mkdir(); new.mkdir()
    name = "CLAUDE_CODE_CHILD_NOTES_DIR"
    inherited = {"PATH": "/usr/bin", "WORKFLOWY_MCP_BEARER": TOKEN,
                 name: PARENT_SESSION_ENVIRONMENT[name]}
    first = build(old, environ=inherited)
    assert name not in first["env"] and name in first["safe"]["removed_env_names"]
    # The historical record: the old envelope named the inherited directory as an unreviewed name.
    first["safe"]["collector_envelope"] = {
        "eligible": False,
        "reasons": [f"unknown_env_names: {name}"],
        "facts": {"unknown_env_names": [name]},
    }
    (old / "launch.json").write_text(json.dumps(first["safe"]), encoding="utf-8")
    extra = ({"resume": True} if mode == "resume" else
             {"fork_from": SESSION_ID, "native_uuid": FORK_ID})
    result = build(new, environ=inherited, snapshot_source=str(old), **extra)
    assert name not in result["env"]
    assert name in result["safe"]["removed_env_names"]
    assert result["safe"]["collector_envelope"]["eligible"] is True
    for filename in ("prompt.md", "settings.json", "mcp.json"):
        assert (new / filename).read_bytes() == (old / filename).read_bytes()


# The host was started from an OpenCode agent's shell (OpenCode 2.3.0 sets these on it).
OPENCODE_PARENT_ENVIRONMENT = {
    "AGENT": "1",
    "OPENCODE": "1",
    "OPENCODE_SESSION_ID": "ses_parent-opencode-session-sentinel",
    "OPENCODE_TERMINAL": "1",
    "OPENCODE_PTY_HANDOFF": '{"directory":"/stale-handoff-sentinel"}',
}
# What such a shell also carries that is not a session's identity: kept.
OPENCODE_SHELL_KEPT = {"TERM": "xterm-256color"}
# Names the same shell carries that the child rule now drops with the rest: Claude's agent marker and OpenCode's.
OPENCODE_SHELL_DROPPED = {"AI_AGENT": "opencode", "OPENCODE_CONFIG_DIR": "/home/someone/oc"}


@pytest.mark.parametrize("mode", ["fresh", "resume", "fork"])
def test_parent_opencode_context_is_stripped_and_a_resume_from_before_still_resumes(tmp_path, mode):
    inherited = {"PATH": "/usr/bin", "WORKFLOWY_MCP_BEARER": TOKEN, **PARENT_SESSION_ENVIRONMENT,
                 **OPENCODE_PARENT_ENVIRONMENT, **OPENCODE_SHELL_KEPT, **OPENCODE_SHELL_DROPPED}
    old, new = tmp_path / "g000001", tmp_path / "g000002"
    old.mkdir(); new.mkdir()
    # The first generation launched before V1b: its stored record named only the Claude names.
    first = build(old, environ=inherited)
    first["safe"]["removed_env_names"] = sorted(PARENT_SESSION_ENVIRONMENT)
    (old / "launch.json").write_text(json.dumps(first["safe"]), encoding="utf-8")
    extra = ({"resume": True, "snapshot_source": str(old)} if mode == "resume" else
             {"fork_from": SESSION_ID, "native_uuid": FORK_ID, "snapshot_source": str(old)}
             if mode == "fork" else {})
    result = build(new, environ=inherited, **extra)
    # V1b's child rule: AI_AGENT and OPENCODE_CONFIG_DIR are dropped with OpenCode's own session names, and TERM, a
    # non-runtime name, survives.
    assert result["safe"]["removed_env_names"] == sorted(
        {**PARENT_SESSION_ENVIRONMENT, **OPENCODE_PARENT_ENVIRONMENT, **OPENCODE_SHELL_DROPPED})
    assert not (set(PARENT_SESSION_ENVIRONMENT) & result["env"].keys())
    assert not (set(OPENCODE_PARENT_ENVIRONMENT) & result["env"].keys())
    assert not (set(OPENCODE_SHELL_DROPPED) & result["env"].keys())
    assert {name: result["env"].get(name) for name in OPENCODE_SHELL_KEPT} == OPENCODE_SHELL_KEPT
    assert result["safe"]["collector_envelope"]["eligible"] is True
    assert result["safe"]["collector_envelope"]["facts"]["unknown_env_names"] == []
    if mode != "fresh":  # the stored snapshots carry no environment: a resume or fork reads them unchanged
        for name in ("prompt.md", "settings.json", "mcp.json"):
            assert (new / name).read_bytes() == (old / name).read_bytes()
    recorded = json.dumps(result["safe"]) + "".join(path.read_text() for path in new.iterdir())
    for value in ("ses_parent-opencode-session-sentinel", "stale-handoff-sentinel"):
        assert value not in recorded


def test_stripping_parent_context_does_not_qualify_unknown_features(tmp_path, monkeypatch):
    """Both halves of V1b's rule: inherited names are dropped, and a profile-set unreviewed name still flags."""
    result = build(tmp_path, environ={
        "WORKFLOWY_MCP_BEARER": TOKEN, **PARENT_SESSION_ENVIRONMENT,
        "CLAUDE_CODE_FUTURE_FEATURE": "1", "ENABLE_MONITOR": "1",
    })
    assert "CLAUDE_CODE_FUTURE_FEATURE" not in result["env"]
    assert "ENABLE_MONITOR" not in result["env"]
    assert {"CLAUDE_CODE_FUTURE_FEATURE", "ENABLE_MONITOR"} <= set(result["safe"]["removed_env_names"])
    envelope = result["safe"]["collector_envelope"]
    assert envelope["eligible"] is True
    assert envelope["facts"]["unknown_env_names"] == []

    # The profile itself setting an unreviewed gate is still unknown feature enablement (fail closed).
    profile = json.loads(MAINTAINED_PROFILE.read_text(encoding="utf-8"))
    profile["env"]["CLAUDE_CODE_FUTURE_FEATURE"] = "1"
    monkeypatch.setattr(launch, "_profile_bytes", lambda: json.dumps(profile).encode("utf-8"))
    second = tmp_path / "second"
    second.mkdir()
    flagged = build(second, environ={"WORKFLOWY_MCP_BEARER": TOKEN})
    flagged_envelope = flagged["safe"]["collector_envelope"]
    assert flagged_envelope["eligible"] is False
    assert flagged_envelope["facts"]["unknown_env_names"] == ["CLAUDE_CODE_FUTURE_FEATURE"]


@pytest.mark.parametrize("name", PARENT_SESSION_ENVIRONMENT)
@pytest.mark.parametrize("mode", ["fresh", "resume"])
def test_explicit_parent_context_profile_is_preserved_not_newly_forbidden(tmp_path, monkeypatch, name, mode):
    profile = json.loads(MAINTAINED_PROFILE.read_bytes())
    profile["env"][name] = PARENT_SESSION_ENVIRONMENT[name]
    monkeypatch.setattr(launch, "_profile_bytes", lambda: json.dumps(profile).encode())
    old, new = tmp_path / "g000001", tmp_path / "g000002"
    old.mkdir(); new.mkdir()
    first = build(old)
    (old / "launch.json").write_text(json.dumps(first["safe"]), encoding="utf-8")
    extra = {"resume": True, "snapshot_source": str(old)} if mode == "resume" else {}
    result = build(new, **extra)
    assert result["env"][name] == PARENT_SESSION_ENVIRONMENT[name]
    assert result["profile"]["env"][name] == PARENT_SESSION_ENVIRONMENT[name]
    assert result["safe"]["collector_envelope"]["eligible"] is False
    assert result["safe"]["collector_envelope"]["facts"]["unknown_env_names"] == [name]
    if mode == "resume":
        assert (new / "settings.json").read_bytes() == (old / "settings.json").read_bytes()


# ---------------------------------------------------------------------------------------------
# The maintained profile
# ---------------------------------------------------------------------------------------------

def test_maintained_profile_is_the_hour_profile_without_the_capacity_wait_cap(tmp_path):
    profile = json.loads(MAINTAINED_PROFILE.read_text(encoding="utf-8"))
    # The maintained file may carry the collector's forced gates or leave them to launch.py;
    # nothing else may appear. The envelope's reviewed-name list must cover whatever the file has.
    assert set(profile["env"]) == EXPECTED_PROFILE_ENV | (
        set(launch.FORCED_LAUNCH_ENV) & set(profile["env"]))
    assert set(profile["env"]) <= launch.ENVELOPE_REVIEWED_PROFILE_ENV
    assert "CLAUDE_CODE_RETRY_WATCHDOG_MAX_WAIT_MS" not in profile["env"]
    assert profile["env"]["CLAUDE_CODE_RETRY_WATCHDOG"] == "1"
    assert profile["env"]["API_TIMEOUT_MS"] == "3600000"
    assert profile["env"]["MCP_TOOL_TIMEOUT"] == "3600000"
    assert profile["autoMemoryEnabled"] is False
    assert profile["fastMode"] is False
    assert profile["autoCompactEnabled"] is False
    assert profile["idleCompaction"] is False
    assert "permissions" not in profile and "apiKeyHelper" not in profile

    assert set(profile) - launch.ENVELOPE_REVIEWED_PROFILE_KEYS == set()

    result = build(tmp_path)
    applied = {**launch.FORCED_PROFILE_SETTINGS, **json.loads(json.dumps(profile))}
    applied["env"] = {**profile["env"], **launch.FORCED_LAUNCH_ENV, **launch.UNRECOGNIZED_MODEL_ENV,
                      **launch.FORCED_PROFILE_ENV}
    assert applied["cleanupPeriodDays"] >= 3650   # Claude Code's 30-day transcript sweep never applies
    assert result["profile"] == applied
    assert json.loads((tmp_path / "settings.json").read_text(encoding="utf-8")) == applied
    assert result["safe"]["settings_sha256"] == hashlib.sha256(
        (tmp_path / "settings.json").read_bytes()).hexdigest()
    assert result["safe"]["profile_sha256"] == hashlib.sha256(
        MAINTAINED_PROFILE.read_bytes()).hexdigest()
    for name, value in launch.FORCED_LAUNCH_ENV.items():
        assert result["profile"]["env"][name] == value
        assert result["env"][name] == value


def test_every_launch_gives_an_unrecognized_model_its_real_window_and_stays_collectable(tmp_path):
    # Claude Code 2.1.300 assumes 200K for claude-fable-5-2 and refuses a longer turn; these two
    # variables give it its 1M (recognized models keep their own windows). A reviewed stopgap.
    assert launch.UNRECOGNIZED_MODEL_ENV == {"CLAUDE_CODE_MAX_CONTEXT_TOKENS": "1000000", "DISABLE_COMPACT": "1"}
    assert set(launch.UNRECOGNIZED_MODEL_ENV) <= launch.ENVELOPE_REVIEWED_PROFILE_ENV
    result = build(tmp_path, model="claude-fable-5-2", effort="xhigh")
    written = json.loads((tmp_path / "settings.json").read_text(encoding="utf-8"))
    for name, value in launch.UNRECOGNIZED_MODEL_ENV.items():
        assert result["env"][name] == value and written["env"][name] == value
    assert pair(result["argv"], "--model") == "claude-fable-5-2" and pair(result["argv"], "--effort") == "xhigh"
    envelope = result["safe"]["collector_envelope"]
    assert envelope["eligible"] is True and envelope["reasons"] == []


DRIFT_CASES = {
    "positive capacity-wait cap returns": lambda profile: profile["env"].update(
        {"CLAUDE_CODE_RETRY_WATCHDOG_MAX_WAIT_MS": "3600000"}),
    "retry watchdog off": lambda profile: profile["env"].update(
        {"CLAUDE_CODE_RETRY_WATCHDOG": "0"}),
    "auto memory on": lambda profile: profile.update({"autoMemoryEnabled": True}),
    "fast mode on": lambda profile: profile.update({"fastMode": True}),
    "auto compact on": lambda profile: profile.update({"autoCompactEnabled": True}),
    "transcript retention shortened": lambda profile: profile.update({"cleanupPeriodDays": 30}),
    "transcript retention not a number": lambda profile: profile.update({"cleanupPeriodDays": "3650"}),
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


def test_config_endpoint_is_used_when_no_argument_is_given_and_env_is_ignored(tmp_path, monkeypatch):
    cfg_path, _ = stage_workflowy_config(tmp_path, url="http://172.18.176.1:8766/mcp")
    monkeypatch.setattr(workflowy_endpoint, "DEFAULT_OPENCODE_CONFIG", cfg_path)
    result = build(tmp_path, workflowy_url=None, environ={
        "PATH": "/usr/bin",
        "WORKFLOWY_MCP_URL": "http://10.0.0.9:8766/mcp",
    })
    assert result["safe"]["workflowy_url"] == "http://172.18.176.1:8766/mcp"
    assert result["safe"]["workflowy_url_source"] == "config"
    assert not hasattr(launch, "default_gateway_ip")
    assert not hasattr(launch, "WORKFLOWY_URL_ENV")
    assert not hasattr(launch, "WORKFLOWY_PORT")
    assert not hasattr(launch, "WORKFLOWY_PATH")


def test_missing_config_endpoint_fails_closed(tmp_path, monkeypatch):
    monkeypatch.setattr(workflowy_endpoint, "DEFAULT_OPENCODE_CONFIG", tmp_path / "absent.json")
    with pytest.raises(workflowy_endpoint.WorkflowyEndpointError):
        build(tmp_path, workflowy_url=None, environ={
            "PATH": "/usr/bin",
            "WORKFLOWY_MCP_URL": "http://10.0.0.9:8766/mcp",
        })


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


def test_an_unsafe_config_endpoint_is_refused_too(tmp_path, monkeypatch):
    cfg_path, _ = stage_workflowy_config(tmp_path, url="http://user:pass@172.18.176.1:8766/mcp")
    monkeypatch.setattr(workflowy_endpoint, "DEFAULT_OPENCODE_CONFIG", cfg_path)
    with pytest.raises(ValueError):
        build(tmp_path, workflowy_url=None, environ={"PATH": "/usr/bin"})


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
    for model in ("haiku", "sonnet", "opus", "fable", "claude-sonnet-5-5", "claude-opus-5-5", "claude-fable-5-1",
                  "claude-fable-5-2", "claude-fable-5"):
        assert pair(build(tmp_path, model=model)["argv"], "--model") == model
    for model in ('gpt-6', 'fables', 'claude-fable', 'claude-opus-5-5[1m]', 'default'):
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
    for beacon_id in ("claude-headless@build_launch", "claude-headless@migrate_mcp_endpoint",
                      "claude-headless@collector_envelope", "claude-headless@role_policy",
                      "claude-headless@sanitize_environment"):
        assert f"id={beacon_id}" in source
    assert source.count("slice_labels=opc-basic") == 5


# ---------------------------------------------------------------------------------------------
# The collector feature envelope
# ---------------------------------------------------------------------------------------------

@pytest.fixture
def manager_doctrine(tmp_path, monkeypatch):
    """Retained no-op fixture after manager-quick retirement ([ap:U2PV19])."""
    return None


def envelope_inputs(*, tools=("Bash", "Read"), sources="", profile_env=None, inherited_env=None,
                    profile_env_removed=(), profile_extra=None):
    """One crafted collector-envelope input set.

    ``profile_env`` models the settings ``env`` block (it outranks the child environment),
    ``inherited_env`` names only the child environment carries, and ``profile_env_removed`` drops
    names from both so a gate can be absent everywhere.
    """
    profile = {**launch.FORCED_PROFILE_SETTINGS, **json.loads(MAINTAINED_PROFILE.read_text(encoding="utf-8"))}
    merged = {**profile["env"], **launch.FORCED_LAUNCH_ENV, **(profile_env or {})}
    for name in profile_env_removed:
        merged.pop(name, None)
    profile["env"] = merged
    if profile_extra:
        profile.update(profile_extra)
    env = {**merged, **(inherited_env or {})}
    tools = tools if isinstance(tools, str) else list(tools)
    policy = {"system_prompt_mode": "replace", "tools": tools, "disable_skills": True}
    argv = [launch.CLI, "--setting-sources", sources, "--thinking-display", "summarized"]
    return launch.collector_envelope(profile, policy, argv, env)


def test_collector_envelope_baseline_is_eligible_with_explicit_tools():
    envelope = envelope_inputs()
    assert envelope["eligible"] is True
    assert envelope["reasons"] == []
    # No Claude Code version is pinned: the collector's per-process native proof decides.
    assert "qualified_cli_version" not in envelope and not hasattr(launch, "QUALIFIED_CLI_VERSION")
    assert "any version" in envelope["version_note"]
    assert envelope["facts"]["monitor_not_offered"] is True
    assert envelope["facts"]["tools_policy"] == ["Bash", "Read"]
    assert envelope["facts"]["state_events_variable"] == "CLAUDE_CODE_EMIT_SESSION_STATE_EVENTS"
    assert json.dumps(envelope)  # the whole envelope is a safe JSON record


def test_collector_envelope_accepts_the_sdk_state_reads_variable():
    envelope = envelope_inputs(profile_env={"CLAUDE_CODE_EMIT_SESSION_STATE_EVENTS": "0"},
                               inherited_env={"CLAUDE_CODE_SDK_READS_SESSION_STATE": "1"})
    assert envelope["eligible"] is True
    assert envelope["facts"]["state_events_variable"] == "CLAUDE_CODE_SDK_READS_SESSION_STATE"


def test_settings_env_outranks_the_child_environment_in_the_envelope():
    """The profile snapshot wins (settings.env overrides child env), so a deliberate 0 stays 0."""
    deliberate_off = envelope_inputs(profile_env={"DISABLE_CRON": "0"},
                                     inherited_env={"DISABLE_CRON": "1"})
    assert deliberate_off["eligible"] is False
    assert any("cron_gate_open" in reason for reason in deliberate_off["reasons"])
    deliberate_on = envelope_inputs(profile_env={"DISABLE_CRON": "1"},
                                    inherited_env={"DISABLE_CRON": "0"})
    assert deliberate_on["eligible"] is True


ENVELOPE_REFUSAL_CASES = {
    "state events missing": (
        {"profile_env_removed": ("CLAUDE_CODE_EMIT_SESSION_STATE_EVENTS",)},
        "state_events_missing"),
    "cron gate missing": ({"profile_env_removed": ("DISABLE_CRON",)}, "cron_gate_open"),
    "cron gate wrong": ({"profile_env": {"DISABLE_CRON": "0"}}, "cron_gate_open"),
    "cron gate inherited off": ({"profile_env_removed": ("DISABLE_CRON",),
                                 "inherited_env": {"DISABLE_CRON": "0"}}, "cron_gate_open"),
    "default tools": ({"tools": "default"}, "default_tools"),
    "monitor offered": ({"tools": ["Bash", "Monitor"]}, "monitor_offered"),
    "hooks present": ({"profile_extra": {"hooks": {}}}, "hooks_present"),
    "setting sources not empty": ({"sources": "user"}, "setting_sources_not_empty"),
    "auto compaction on": ({"profile_extra": {"autoCompactEnabled": True}},
                           "auto_compaction_not_off"),
    "auto compaction env gate open": ({"profile_env": {"DISABLE_AUTO_COMPACT": "0"}},
                                      "auto_compaction_not_off"),
    "idle compaction on": ({"profile_extra": {"idleCompaction": True}}, "idle_compaction_not_off"),
    "auto memory on": ({"profile_extra": {"autoMemoryEnabled": True}}, "auto_memory_not_off"),
    "fast mode on": ({"profile_extra": {"fastMode": True}}, "fast_mode_not_off"),
    "prompt suggestions requested": ({"profile_extra": {"promptSuggestions": True}},
                                     "prompt_suggestions_requested"),
    "progress summaries requested": ({"profile_extra": {"showThinkingSummaries": True}},
                                     "progress_summaries_requested"),
    "unknown profile key": ({"profile_extra": {"telemetry": {"enabled": False}}},
                            "unknown_profile_keys"),
    "unknown profile env": ({"profile_env": {"CLAUDE_CODE_ENABLE_OBSERVER": "1"}},
                            "unknown_env_names"),
    "unknown profile enable gate": ({"profile_env": {"ENABLE_MONITOR": "1"}},
                                    "unknown_env_names"),
    "unknown profile disable gate": ({"profile_env": {"DISABLE_OBSERVER_LOOP": "1"}},
                                     "unknown_env_names"),
    "profile auxiliary summaries gate": ({"profile_env": {"ENABLE_PROGRESS_SUMMARIES": "1"}},
                                         "progress_summaries_requested"),
    "profile auxiliary suggestions gate": ({"profile_env": {"ENABLE_PROMPT_SUGGESTIONS": "1"}},
                                           "prompt_suggestions_requested"),
}


@pytest.mark.parametrize("case", sorted(ENVELOPE_REFUSAL_CASES))
def test_collector_envelope_reports_each_missing_or_unknown_fact(case):
    changes, reason = ENVELOPE_REFUSAL_CASES[case]
    envelope = envelope_inputs(**changes)
    assert envelope["eligible"] is False, case
    assert any(reason in item for item in envelope["reasons"]), (case, envelope["reasons"])


def test_forced_collector_gates_are_materialized_and_override_hostile_inheritance(
        tmp_path, manager_doctrine):
    hostile = {
        "PATH": "/usr/bin",
        "WORKFLOWY_MCP_BEARER": TOKEN,
        "CLAUDE_CODE_EMIT_SESSION_STATE_EVENTS": "0",
        "CLAUDE_CODE_SDK_READS_SESSION_STATE": "0",
        "DISABLE_CRON": "0",
    }
    result = build(tmp_path, environ=hostile, role="manager")
    assert set(launch.FORCED_LAUNCH_ENV) == {
        "CLAUDE_CODE_EMIT_SESSION_STATE_EVENTS", "DISABLE_CRON"}
    written = json.loads((tmp_path / "settings.json").read_text(encoding="utf-8"))
    for name, value in launch.FORCED_LAUNCH_ENV.items():
        assert result["env"][name] == value       # the inherited "0" never reaches the child
        assert result["profile"]["env"][name] == value
        assert written["env"][name] == value
    envelope = result["safe"]["collector_envelope"]
    assert envelope["eligible"] is True and envelope["reasons"] == []
    assert envelope["facts"]["state_events_enabled"] is True
    assert envelope["facts"]["cron_disabled"] is True
    assert envelope["facts"]["monitor_not_offered"] is True


def test_repository_seat_roles_are_explicit_and_collectable(tmp_path, manager_doctrine):
    """U1a: every non-Manager role names its tools, so the collector can close settled seats. Dan's
    all-or-nothing ruling: every seat role carries the same built-ins, WebFetch/WebSearch and Edit/Write included."""
    seat_tools = ["Bash", "Read", "Edit", "Write", "Grep", "Glob", "WebFetch", "WebSearch", "TaskStop"]
    expected = {
        role: seat_tools
        for role in (
            "worker", "helper", "base", "seat", "standing",
            "desk-run", "desk-explain", "desk-grill",
            "relay-leg", "relay-auditor", "conductor",
        )
    }
    for role, tools in expected.items():
        result = build(tmp_path, role=role)
        policy = result["safe"]["role_policy"]
        assert policy["tools"] == tools and policy["disable_skills"] is True
        assert policy["system_prompt_mode"] == ("replace" if role == "conductor" else "append")
        for denied in ("Agent", "Monitor"):
            assert denied not in tools
        envelope = result["safe"]["collector_envelope"]
        assert envelope["eligible"] is True and envelope["reasons"] == [], (role, envelope["reasons"])
        assert "--forward-subagent-text" not in result["argv"] and "--agents" not in result["argv"]


def test_collector_envelope_refuses_default_tools_and_monitor(tmp_path, monkeypatch,
                                                              manager_doctrine):
    defaults = tmp_path / "roles-default.json"
    defaults.write_text(json.dumps({
        "worker": {"system_prompt_mode": "append", "tools": "default", "disable_skills": False}}),
        encoding="utf-8")
    monkeypatch.setattr(launch, "ROLE_POLICY_PATH", defaults)
    worker = build(tmp_path, role="worker")["safe"]["collector_envelope"]
    assert worker["eligible"] is False
    assert worker["facts"]["monitor_not_offered"] is False
    assert any("default_tools" in reason for reason in worker["reasons"])

    roles = tmp_path / "roles-monitor.json"
    roles.write_text(json.dumps({
        "default": {"system_prompt_mode": "append", "tools": "default", "disable_skills": False},
        "manager": {"system_prompt_mode": "replace", "tools": ["Bash", "Monitor"],
                    "disable_skills": True},
    }), encoding="utf-8")
    monkeypatch.setattr(launch, "ROLE_POLICY_PATH", roles)
    manager = build(tmp_path, role="manager")["safe"]["collector_envelope"]
    assert manager["eligible"] is False
    assert any("monitor_offered" in reason for reason in manager["reasons"])
    assert manager["facts"]["tools_policy"] == ["Bash", "Monitor"]


def test_collector_envelope_flags_unknown_enablement_without_refusing_the_launch(
        tmp_path, monkeypatch, manager_doctrine):
    profile = json.loads(MAINTAINED_PROFILE.read_text(encoding="utf-8"))
    profile["promptSuggestions"] = True
    drifted = tmp_path / "profile-enablement.json"
    drifted.write_text(json.dumps(profile), encoding="utf-8")
    monkeypatch.setattr(launch, "PROFILE_PATH", drifted)
    envelope = build(tmp_path, role="manager")["safe"]["collector_envelope"]
    assert envelope["eligible"] is False
    assert any("promptSuggestions" in reason for reason in envelope["reasons"])
    assert any("prompt_suggestions_requested" in reason for reason in envelope["reasons"])

    profile["env"]["CLAUDE_CODE_ENABLE_OBSERVER"] = "1"
    drifted.write_text(json.dumps(profile), encoding="utf-8")
    envelope = build(tmp_path, role="manager")["safe"]["collector_envelope"]
    assert envelope["eligible"] is False
    assert any("CLAUDE_CODE_ENABLE_OBSERVER" in reason for reason in envelope["reasons"])


def test_a_deliberate_profile_gate_value_is_never_forced_over(tmp_path, monkeypatch):
    """A profile that enables cron / disables the state push is reported ineligible, never rewritten."""
    profile = json.loads(MAINTAINED_PROFILE.read_text(encoding="utf-8"))
    profile["env"]["DISABLE_CRON"] = "0"
    profile["env"]["CLAUDE_CODE_EMIT_SESSION_STATE_EVENTS"] = "0"
    drifted = tmp_path / "profile-gates-off.json"
    drifted.write_text(json.dumps(profile), encoding="utf-8")
    monkeypatch.setattr(launch, "PROFILE_PATH", drifted)
    result = build(tmp_path)
    written = json.loads((tmp_path / "settings.json").read_text(encoding="utf-8"))
    for name in ("DISABLE_CRON", "CLAUDE_CODE_EMIT_SESSION_STATE_EVENTS"):
        assert result["env"][name] == "0"          # the deliberate profile value stands
        assert result["profile"]["env"][name] == "0"
        assert written["env"][name] == "0"
    envelope = result["safe"]["collector_envelope"]
    assert envelope["eligible"] is False
    reasons = " ".join(envelope["reasons"])
    assert "cron_gate_open" in reasons and "state_events_missing" in reasons


def test_unknown_profile_feature_gates_make_the_envelope_ineligible(tmp_path, monkeypatch, manager_doctrine):
    """ENABLE_/DISABLE_ gates outside the reviewed list fail closed from the profile.

    V1b removes the effective-environment half: an inherited gate is dropped by the child rule, so the profile's own
    ``env`` block is the one source of an unreviewed name left (P5 §3.4, §11.3).
    """
    profile = json.loads(MAINTAINED_PROFILE.read_text(encoding="utf-8"))
    profile["env"].update({"ENABLE_MONITOR": "1", "DISABLE_OBSERVER_LOOP": "1"})
    monkeypatch.setattr(launch, "_profile_bytes", lambda: json.dumps(profile).encode("utf-8"))
    envelope = build(tmp_path, role="manager", environ={
        "PATH": "/usr/bin",
        "WORKFLOWY_MCP_BEARER": TOKEN,
    })["safe"]["collector_envelope"]
    assert envelope["eligible"] is False
    reasons = " ".join(envelope["reasons"])
    assert "ENABLE_MONITOR" in reasons and "DISABLE_OBSERVER_LOOP" in reasons
    assert envelope["facts"]["unknown_env_names"] == ["DISABLE_OBSERVER_LOOP", "ENABLE_MONITOR"]


def test_auxiliary_inference_in_the_effective_environment_is_seen(tmp_path, monkeypatch, manager_doctrine):
    profile = json.loads(MAINTAINED_PROFILE.read_text(encoding="utf-8"))
    profile["env"]["ENABLE_PROGRESS_SUMMARIES"] = "1"
    monkeypatch.setattr(launch, "_profile_bytes", lambda: json.dumps(profile).encode("utf-8"))
    on = build(tmp_path, role="manager", environ={
        "PATH": "/usr/bin", "WORKFLOWY_MCP_BEARER": TOKEN,
    })["safe"]["collector_envelope"]
    assert on["eligible"] is False
    reasons = " ".join(on["reasons"])
    assert "progress_summaries_requested" in reasons and "ENABLE_PROGRESS_SUMMARIES" in reasons

    profile["env"]["ENABLE_PROGRESS_SUMMARIES"] = "0"
    off = build(tmp_path, role="manager", environ={
        "PATH": "/usr/bin", "WORKFLOWY_MCP_BEARER": TOKEN,
    })["safe"]["collector_envelope"]
    assert off["eligible"] is False  # an unreviewed gate name still fails closed
    assert any("unknown_env_names" in reason for reason in off["reasons"])
    assert not any("progress_summaries_requested" in reason for reason in off["reasons"])


def test_reviewed_inert_telemetry_optouts_are_permitted(tmp_path, manager_doctrine):
    """The private acceptance fixture's telemetry/updater opt-outs must not block eligibility."""
    fixture_env = {
        "PATH": "/usr/bin",
        "WORKFLOWY_MCP_BEARER": TOKEN,
        "HOME": str(tmp_path / "home"),
        "TMPDIR": str(tmp_path / "tmp"),
        "NODE_EXTRA_CA_CERTS": str(tmp_path / "ca.pem"),
        "HTTPS_PROXY": "http://127.0.0.1:1",
        "DISABLE_TELEMETRY": "1",
        "DISABLE_ERROR_REPORTING": "1",
        "DISABLE_AUTOUPDATER": "1",
        "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC": "1",
    }
    spec = build(tmp_path, role="manager", environ=fixture_env)
    envelope = spec["safe"]["collector_envelope"]
    assert envelope["eligible"] is True and envelope["reasons"] == []
    assert launch.ENVELOPE_REVIEWED_INERT_TELEMETRY_ENV <= launch.ENVELOPE_REVIEWED_PROFILE_ENV
    # The private fixture recomputes the envelope on its final environment; that must agree.
    final_env = {**spec["env"], **fixture_env}
    recomputed = launch.collector_envelope(spec["profile"], spec["safe"]["role_policy"],
                                           spec["argv"], final_env)
    assert recomputed["eligible"] is True and recomputed["reasons"] == []


# ---------------------------------------------------------------------------------------------
# Endpoint resolution, resume migration and byte fidelity
# ---------------------------------------------------------------------------------------------

def test_resolve_workflowy_endpoint_reports_its_source(tmp_path, monkeypatch):
    cfg_path, _ = stage_workflowy_config(tmp_path, url="http://172.18.176.1:8766/mcp")
    monkeypatch.setattr(workflowy_endpoint, "DEFAULT_OPENCODE_CONFIG", cfg_path)
    assert launch.resolve_workflowy_endpoint(ENDPOINT, {}) == {
        "url": ENDPOINT, "source": "explicit"}
    assert launch.resolve_workflowy_endpoint(None, {
        "WORKFLOWY_MCP_URL": "http://10.0.0.9:8766/mcp"}) == {
        "url": "http://172.18.176.1:8766/mcp", "source": "config"}
    with pytest.raises(ValueError):
        launch.resolve_workflowy_endpoint("http://user:pass@172.18.176.1:8766/mcp", {})


ODD_MCP = (
    b'{\n "mcpServers": {\n  "context": {"env": {"X": "${CC_CONTEXT_BINDING}"}},\n'
    b'  "workflowy": {"type":"http", "url" : "http://old.example:8766/mcp" ,'
    b' "headers": {"Authorization": "Bearer ${WORKFLOWY_MCP_BEARER}"}, "timeout": 3600000}\n },\n'
    b' "extra": "keep\\u00e9\\nbytes"\n}\n')


def test_migrate_mcp_endpoint_replaces_only_the_url_span(tmp_path):
    build(tmp_path)
    original = (tmp_path / "mcp.json").read_bytes()
    result = launch.migrate_mcp_endpoint(original, "http://10.9.9.9:8766/mcp")
    assert result["changed"] is True
    assert result["previous_url"] == ENDPOINT
    assert result["url"] == "http://10.9.9.9:8766/mcp"
    start, end = result["url_span"]
    assert result["bytes"] == (
        original[:start] + json.dumps("http://10.9.9.9:8766/mcp").encode() + original[end:])
    before = json.loads(original)
    after = json.loads(result["bytes"])
    expected = json.loads(json.dumps(before))
    expected["mcpServers"]["workflowy"]["url"] = "http://10.9.9.9:8766/mcp"
    assert after == expected
    same = launch.migrate_mcp_endpoint(original, ENDPOINT)
    assert same["changed"] is False and same["bytes"] == original


def test_migrate_mcp_endpoint_keeps_every_other_byte_of_an_odd_snapshot():
    result = launch.migrate_mcp_endpoint(ODD_MCP, "https://new.example/mcp")
    start, end = result["url_span"]
    assert result["bytes"] == ODD_MCP[:start] + b'"https://new.example/mcp"' + ODD_MCP[end:]
    assert result["previous_url"] == "http://old.example:8766/mcp"
    assert b'  "workflowy": {"type":"http", "url" : ' in result["bytes"]
    assert b'"keep\\u00e9\\nbytes"' in result["bytes"]


@pytest.mark.parametrize("bad", [
    b"not json",
    b"{}",
    b'{"mcpServers": {"workflowy": {}}}',
    b'{"mcpServers": {"workflowy": {"url": 5}}}',
    b'{"mcpServers": {"workflowy": {"url": "http://x/mcp"}} trailing',
])
def test_migrate_mcp_endpoint_fails_closed_on_a_snapshot_without_the_url(bad):
    with pytest.raises(ValueError):
        launch.migrate_mcp_endpoint(bad, ENDPOINT)


def test_mcp_url_only_change_admits_only_the_url_delta(tmp_path):
    build(tmp_path)
    prior = (tmp_path / "mcp.json").read_bytes()
    migrated = launch.migrate_mcp_endpoint(prior, "http://10.0.0.2:8766/mcp")["bytes"]
    assert launch.mcp_url_only_change(prior, migrated) == {
        "identical": False, "url_only": True,
        "previous_url": ENDPOINT, "current_url": "http://10.0.0.2:8766/mcp"}
    assert launch.mcp_url_only_change(prior, prior) == {
        "identical": True, "url_only": True,
        "previous_url": ENDPOINT, "current_url": ENDPOINT}
    other = launch.mcp_url_only_change(prior, prior.replace(b"3600000", b"3600001"))
    assert other["identical"] is False and other["url_only"] is False
    damaged = launch.mcp_url_only_change(prior, b"{}")
    assert damaged["identical"] is False and damaged["url_only"] is False
    assert "error" in damaged


def test_resume_keeps_stored_bytes_and_migrates_only_the_config_url(tmp_path, monkeypatch):
    old, new = tmp_path / "g000001", tmp_path / "g000002"
    old.mkdir(); new.mkdir()
    cfg1, _ = stage_workflowy_config(tmp_path, url="http://172.18.176.1:8766/mcp")
    monkeypatch.setattr(workflowy_endpoint, "DEFAULT_OPENCODE_CONFIG", cfg1)
    first = build(old, workflowy_url=None, environ={"PATH": "/usr/bin"})
    assert first["safe"]["workflowy_url_source"] == "config"
    (old / "launch.json").write_text(json.dumps(first["safe"]), encoding="utf-8")
    stored = {name: (old / name).read_bytes() for name in ("prompt.md", "settings.json", "mcp.json")}

    cfg2, _ = stage_workflowy_config(tmp_path, url="http://172.31.0.1:8766/mcp")
    monkeypatch.setattr(workflowy_endpoint, "DEFAULT_OPENCODE_CONFIG", cfg2)
    resumed = build(new, resume=True, snapshot_source=str(old), workflowy_url=None,
                    environ={"PATH": "/usr/bin"})
    assert resumed["safe"]["workflowy_url"] == "http://172.31.0.1:8766/mcp"
    assert resumed["safe"]["workflowy_url_previous"] == "http://172.18.176.1:8766/mcp"
    assert resumed["safe"]["workflowy_url_changed"] is True
    assert resumed["safe"]["workflowy_url_source"] == "config"
    assert (new / "prompt.md").read_bytes() == stored["prompt.md"]
    assert (new / "settings.json").read_bytes() == stored["settings.json"]
    delta = launch.mcp_url_only_change(stored["mcp.json"], (new / "mcp.json").read_bytes())
    assert delta["url_only"] is True
    assert delta["previous_url"] == "http://172.18.176.1:8766/mcp"
    assert delta["current_url"] == "http://172.31.0.1:8766/mcp"


def test_resume_preserves_an_explicit_operator_endpoint(tmp_path, monkeypatch):
    old, new = tmp_path / "g000001", tmp_path / "g000002"
    old.mkdir(); new.mkdir()
    first = build(old)
    assert first["safe"]["workflowy_url_source"] == "explicit"
    (old / "launch.json").write_text(json.dumps(first["safe"]), encoding="utf-8")
    cfg2, _ = stage_workflowy_config(tmp_path, url="http://172.31.0.1:8766/mcp")
    monkeypatch.setattr(workflowy_endpoint, "DEFAULT_OPENCODE_CONFIG", cfg2)
    resumed = build(new, resume=True, snapshot_source=str(old), workflowy_url=None,
                    environ={"PATH": "/usr/bin", "WORKFLOWY_MCP_URL": "http://10.1.1.1:8766/mcp"})
    assert resumed["safe"]["workflowy_url"] == ENDPOINT
    assert resumed["safe"]["workflowy_url_source"] == "explicit"
    assert resumed["safe"]["workflowy_url_changed"] is False
    assert (new / "mcp.json").read_bytes() == (old / "mcp.json").read_bytes()


def test_resume_migrates_legacy_sources_to_config_and_honors_a_new_override(tmp_path, monkeypatch):
    old, new = tmp_path / "g000001", tmp_path / "g000002"
    old.mkdir(); new.mkdir()
    cfg1, _ = stage_workflowy_config(tmp_path, url="http://172.18.176.1:8766/mcp")
    monkeypatch.setattr(workflowy_endpoint, "DEFAULT_OPENCODE_CONFIG", cfg1)
    first = build(old, workflowy_url=None, environ={"PATH": "/usr/bin"})
    (old / "launch.json").write_text(
        json.dumps({**first["safe"], "workflowy_url_source": "gateway"}), encoding="utf-8"
    )
    cfg2, _ = stage_workflowy_config(tmp_path, url="http://10.2.2.2:8766/mcp")
    monkeypatch.setattr(workflowy_endpoint, "DEFAULT_OPENCODE_CONFIG", cfg2)
    resumed = build(new, resume=True, snapshot_source=str(old), workflowy_url=None,
                    environ={"PATH": "/usr/bin", "WORKFLOWY_MCP_URL": "http://10.9.9.9:8766/mcp"})
    assert resumed["safe"]["workflowy_url_source"] == "config"
    assert resumed["safe"]["workflowy_url"] == "http://10.2.2.2:8766/mcp"
    overridden = build(new, resume=True, snapshot_source=str(old),
                       workflowy_url="https://operator.example:8443/mcp",
                       environ={"PATH": "/usr/bin"})
    assert overridden["safe"]["workflowy_url_source"] == "explicit"
    assert overridden["safe"]["workflowy_url"] == "https://operator.example:8443/mcp"


def test_a_pre_source_record_falls_back_to_config_resolution(tmp_path, monkeypatch):
    old, new = tmp_path / "g000001", tmp_path / "g000002"
    old.mkdir(); new.mkdir()
    first = build(old)
    record = {key: value for key, value in first["safe"].items()
              if key != "workflowy_url_source"}   # a launch record from before the field existed
    (old / "launch.json").write_text(json.dumps(record), encoding="utf-8")
    cfg2, _ = stage_workflowy_config(tmp_path, url="http://172.31.0.1:8766/mcp")
    monkeypatch.setattr(workflowy_endpoint, "DEFAULT_OPENCODE_CONFIG", cfg2)
    resumed = build(new, resume=True, snapshot_source=str(old), workflowy_url=None,
                    environ={"PATH": "/usr/bin"})
    assert resumed["safe"]["workflowy_url_source"] == "config"
    assert resumed["safe"]["workflowy_url"] == "http://172.31.0.1:8766/mcp"


def test_resume_injects_the_collector_gates_without_rewriting_stored_settings(
        tmp_path, manager_doctrine):
    old, new = tmp_path / "g000001", tmp_path / "g000002"
    old.mkdir(); new.mkdir()
    first = build(old, role="manager")
    (old / "launch.json").write_text(json.dumps(first["safe"]), encoding="utf-8")
    # Emulate a pre-change generation whose stored settings never carried the collector gates.
    stored = json.loads((old / "settings.json").read_text(encoding="utf-8"))
    for name in launch.FORCED_LAUNCH_ENV:
        stored["env"].pop(name, None)
    (old / "settings.json").write_text(json.dumps(stored, indent=2, sort_keys=True) + "\n",
                                       encoding="utf-8")
    for name in launch.UNRECOGNIZED_MODEL_ENV:
        stored["env"].pop(name, None)
    (old / "settings.json").write_text(json.dumps(stored, indent=2, sort_keys=True) + "\n",
                                       encoding="utf-8")
    resumed = build(new, role="manager", resume=True, snapshot_source=str(old))
    for name, value in {**launch.FORCED_LAUNCH_ENV, **launch.UNRECOGNIZED_MODEL_ENV}.items():
        assert resumed["env"][name] == value
        assert name not in json.loads(
            (new / "settings.json").read_text(encoding="utf-8"))["env"]
    assert (new / "settings.json").read_bytes() == (old / "settings.json").read_bytes()
    assert resumed["safe"]["collector_envelope"]["eligible"] is True
    assert resumed["safe"]["settings_sha256"] == hashlib.sha256(
        (new / "settings.json").read_bytes()).hexdigest()


def test_resume_keeps_a_stored_profile_without_retention_byte_identical(tmp_path, manager_doctrine):
    """A pre-retention snapshot resumes as stored, silently: under empty setting sources a profile
    without cleanupPeriodDays makes Claude Code skip its transcript sweep, and the host refuses
    changed snapshot bytes, so the resume neither adds the key nor warns."""
    old, new = tmp_path / "g000001", tmp_path / "g000002"
    old.mkdir(); new.mkdir()
    first = build(old)
    assert first["profile"]["cleanupPeriodDays"] == launch.FORCED_PROFILE_SETTINGS["cleanupPeriodDays"]
    (old / "launch.json").write_text(json.dumps(first["safe"]), encoding="utf-8")
    stored = json.loads((old / "settings.json").read_text(encoding="utf-8"))
    del stored["cleanupPeriodDays"]
    (old / "settings.json").write_text(json.dumps(stored, indent=2, sort_keys=True) + "\n",
                                       encoding="utf-8")
    resumed = build(new, resume=True, snapshot_source=str(old))
    assert (new / "settings.json").read_bytes() == (old / "settings.json").read_bytes()
    assert "cleanupPeriodDays" not in resumed["profile"]
    assert "profile_warnings" not in resumed["safe"]
    assert resumed["safe"]["collector_envelope"]["eligible"] is True


def test_resume_never_shadows_a_stored_deliberate_gate(tmp_path, manager_doctrine):
    old, new = tmp_path / "g000001", tmp_path / "g000002"
    old.mkdir(); new.mkdir()
    first = build(old, role="manager")
    (old / "launch.json").write_text(json.dumps(first["safe"]), encoding="utf-8")
    stored = json.loads((old / "settings.json").read_text(encoding="utf-8"))
    stored["env"]["DISABLE_CRON"] = "0"
    (old / "settings.json").write_text(json.dumps(stored, indent=2, sort_keys=True) + "\n",
                                       encoding="utf-8")
    resumed = build(new, role="manager", resume=True, snapshot_source=str(old))
    assert resumed["env"]["DISABLE_CRON"] == "0"   # never shadowed by an injected "1"
    assert (new / "settings.json").read_bytes() == (old / "settings.json").read_bytes()
    envelope = resumed["safe"]["collector_envelope"]
    assert envelope["eligible"] is False
    assert any("cron_gate_open" in reason for reason in envelope["reasons"])


def test_resume_refuses_a_snapshot_without_the_workflowy_url(tmp_path):
    old, new = tmp_path / "g000001", tmp_path / "g000002"
    old.mkdir(); new.mkdir()
    first = build(old)
    (old / "launch.json").write_text(json.dumps(first["safe"]), encoding="utf-8")
    (old / "mcp.json").write_bytes(b"{}")
    with pytest.raises(ValueError):
        build(new, resume=True, snapshot_source=str(old))


def test_the_launch_module_has_no_logging_surface_at_all():
    """The bearer token cannot leak into a log if the policy module never logs."""
    source = LAUNCH_SOURCE.read_text(encoding="utf-8")
    assert "import logging" not in source
    assert "print(" not in source
    assert "sys.stderr" not in source


def test_a_manager_pins_the_native_fork_subagent_off_and_records_it(tmp_path, manager_doctrine):
    """D3: CLAUDE_CODE_FORK_SUBAGENT=0 on every Manager generation, recorded as its request_env; a reviewed name, so the
    launch stays collectable. Other roles carry neither."""
    assert launch.MANAGER_REQUEST_ENV == {"CLAUDE_CODE_FORK_SUBAGENT": "0"}
    for role in ("manager", "manager_sub"):
        mgr_dir = tmp_path / role
        mgr_dir.mkdir()
        manager = build(mgr_dir, role=role)
        assert manager["env"]["CLAUDE_CODE_FORK_SUBAGENT"] == "0"
        assert manager["safe"]["request_env"] == {"CLAUDE_CODE_FORK_SUBAGENT": "0"}
        assert manager["safe"]["collector_envelope"]["eligible"] is True
    worker_dir = tmp_path / "worker"
    worker_dir.mkdir()
    worker = build(worker_dir, role="worker")
    assert "CLAUDE_CODE_FORK_SUBAGENT" not in worker["env"] and "request_env" not in worker["safe"]


def test_a_worker_fork_of_a_manager_carries_its_agents_and_request_env(tmp_path, manager_doctrine):
    """Fresh Manager launches emit no agents.json or --forward-subagent-text ([ap:U2PV19]); a carried pre-C7
    Manager base carrying agents.json forked into a worker still preserves stored agents.json byte-identical
    behind --agents and keeps its recorded request_env and role_policy without --forward-subagent-text."""
    base, fork, first = base_snapshot(tmp_path, role="manager")
    assert not (base / "agents.json").exists()
    assert "--agents" not in first["argv"] and "--forward-subagent-text" not in first["argv"]
    assert "agents_sha256" not in first["safe"]
    assert "Agent" not in first["safe"]["role_policy"]["tools"]
    assert "SendMessage" not in first["safe"]["role_policy"]["tools"]

    # Simulate a carried pre-C7 Manager snapshot that still carries agents.json and Agent/SendMessage tools.
    carried_agents = b'{"manager-quick":{"prompt":"carried"}}\n'
    (base / "agents.json").write_bytes(carried_agents)
    carried_safe = {
        **first["safe"],
        "agents_sha256": hashlib.sha256(carried_agents).hexdigest(),
        "agents_provenance": {"source_sha256": "carried-pre-c7"},
        "role_policy": {
            **first["safe"]["role_policy"],
            "tools": [*first["safe"]["role_policy"]["tools"], "Agent", "SendMessage"],
        },
    }
    (base / "launch.json").write_text(json.dumps(carried_safe), encoding="utf-8")

    result = build(fork, native_uuid=FORK_ID, fork_from=SESSION_ID, snapshot_source=str(base), role="worker")
    argv = result["argv"]
    assert (fork / "agents.json").read_bytes() == carried_agents
    assert pair(argv, "--agents") == str(fork / "agents.json") and "--forward-subagent-text" not in argv
    assert result["safe"]["agents_sha256"] == carried_safe["agents_sha256"]
    assert result["env"]["CLAUDE_CODE_FORK_SUBAGENT"] == "0"
    assert result["safe"]["request_env"] == first["safe"]["request_env"]
    assert result["safe"]["role_policy"] == carried_safe["role_policy"]      # Agent and SendMessage preserved on carried snapshot
    assert "Agent" in result["safe"]["role_policy"]["tools"]
    for name in ("prompt.md", "settings.json", "mcp.json"):
        assert (fork / name).read_bytes() == (base / name).read_bytes()
    assert result["safe"]["collector_envelope"]["eligible"] is True
    (fork / "launch.json").write_text(json.dumps(result["safe"]), encoding="utf-8")
    later = tmp_path / "fork-g000002"
    later.mkdir()
    resumed = build(later, native_uuid=FORK_ID, resume=True, snapshot_source=str(fork), role="worker")
    assert (later / "agents.json").read_bytes() == carried_agents
    assert "--agents" in resumed["argv"] and resumed["env"]["CLAUDE_CODE_FORK_SUBAGENT"] == "0"


def test_a_worker_fork_of_a_conductor_keeps_its_replace_mode_policy_and_carries_no_agents_or_request_env(tmp_path):
    """A Conductor base forked into a worker (its fork --self, contract [ap:CCKOJZ] §9.4): the stored prompt, settings
    and MCP bytes, the Conductor's own role policy (replace mode and its tools, never a worker's append mode), its
    recorded request env (none) and no agents file, since the snapshot has none; the fork's resume keeps all of it."""
    base, fork, first = base_snapshot(tmp_path, role="conductor")
    assert first["safe"]["role_policy"]["system_prompt_mode"] == "replace" and "request_env" not in first["safe"]
    result = build(fork, native_uuid=FORK_ID, fork_from=SESSION_ID, snapshot_source=str(base), role="worker")
    argv = result["argv"]
    for name in ("prompt.md", "settings.json", "mcp.json"):
        assert (fork / name).read_bytes() == (base / name).read_bytes()
    assert result["safe"]["role_policy"] == first["safe"]["role_policy"]
    assert result["safe"]["role_policy"] != launch.role_policy("worker")       # never a worker's append mode
    assert pair(argv, "--system-prompt-file") == str(fork / "prompt.md") and "--append-system-prompt-file" not in argv
    assert pair(argv, "--tools") == ",".join(first["safe"]["role_policy"]["tools"])
    assert "--agents" not in argv and not (fork / "agents.json").exists() and "agents_sha256" not in result["safe"]
    assert "--forward-subagent-text" not in argv and "CLAUDE_CODE_FORK_SUBAGENT" not in result["env"]
    assert result["safe"].get("request_env", {}) == {}
    assert argv[-5:] == ["--resume", SESSION_ID, "--fork-session", "--session-id", FORK_ID]
    (fork / "launch.json").write_text(json.dumps(result["safe"]), encoding="utf-8")
    later = tmp_path / "fork-g000002"
    later.mkdir()
    resumed = build(later, native_uuid=FORK_ID, resume=True, snapshot_source=str(fork), role="worker")
    assert resumed["safe"]["role_policy"] == first["safe"]["role_policy"] and "--agents" not in resumed["argv"]


def test_a_manager_fork_refuses_changed_agents_or_an_unreviewed_request_env(tmp_path, manager_doctrine):
    changed, tampered = tmp_path / "changed", tmp_path / "tampered"
    changed.mkdir(); tampered.mkdir()
    base, fork, first = base_snapshot(changed, role="manager")
    carried_agents = b'{"manager-quick":{"prompt":"carried"}}\n'
    (base / "agents.json").write_bytes(b"[]\n")
    (base / "launch.json").write_text(
        json.dumps({**first["safe"], "agents_sha256": hashlib.sha256(carried_agents).hexdigest()}),
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="agents.json differs"):
        build(fork, native_uuid=FORK_ID, fork_from=SESSION_ID, snapshot_source=str(base), role="worker")
    base, fork, first = base_snapshot(tampered, role="manager")
    (base / "launch.json").write_text(json.dumps({**first["safe"], "request_env": {"CLAUDE_CODE_EXTRA": "1"}}),
                                      encoding="utf-8")
    with pytest.raises(ValueError, match="unreviewed variable"):
        build(fork, native_uuid=FORK_ID, fork_from=SESSION_ID, snapshot_source=str(base), role="worker")


def test_fresh_launch_materializes_glob_honouring_gitignore(tmp_path):
    """A fresh launch's generated profile carries CLAUDE_CODE_GLOB_NO_IGNORE=false (from code, not the JSON)."""
    assert launch.FORCED_PROFILE_ENV == {"CLAUDE_CODE_GLOB_NO_IGNORE": "false"}
    assert "CLAUDE_CODE_GLOB_NO_IGNORE" in launch.ENVELOPE_REVIEWED_PROFILE_ENV


# ---------------------------------------------------------------------------------------------
# S11.3: Context-tool path rebinding on resume and fork
# ---------------------------------------------------------------------------------------------

STALE_CONTEXT_SCRIPT = (
    "/var/lib/opencode-companion/runtime/opencode-companion/"
    "0123456789abcdef0123456789abcdef01234567/scripts/claude_context_mcp.py"
)


def _rewrite_saved_context_script(mcp_bytes: bytes, script_path: str) -> bytes:
    """Replace only the saved context.args[0] token in *mcp_bytes*, keeping every other byte exact."""
    current = launch.context_mcp_script()
    old_token = json.dumps(current).encode("utf-8")
    new_token = json.dumps(script_path).encode("utf-8")
    assert mcp_bytes.count(old_token) == 1
    return mcp_bytes.replace(old_token, new_token, 1)


def test_migrate_mcp_endpoint_replaces_context_script_and_url_spans_preserving_other_bytes():
    odd_ctx_first = (
        b'{\n "mcpServers": {\n'
        b'  "context": {"type":"stdio", "args" : [ "' + STALE_CONTEXT_SCRIPT.encode() + b'" ] ,\n'
        b'   "env": {"X": "${CC_CONTEXT_BINDING}"}},\n'
        b'  "workflowy": {"type":"http", "url" : "http://old.example:8766/mcp" }\n },\n'
        b' "extra": "keep\\u00e9\\nbytes"\n}\n'
    )
    odd_url_first = (
        b'{\n "mcpServers": {\n'
        b'  "workflowy": {"type":"http", "url" : "http://old.example:8766/mcp" },\n'
        b'  "context": {"type":"stdio", "args" : [ "' + STALE_CONTEXT_SCRIPT.encode() + b'" ] }\n },\n'
        b' "extra": "keep\\u00e9\\nbytes"\n}\n'
    )
    new_script = "/var/lib/opencode-companion/runtime/opencode-companion/fedcba9876543210fedcba9876543210fedcba98/scripts/claude_context_mcp.py"

    # Context script only (URL unchanged): exact byte-for-byte preservation elsewhere.
    ctx_only = launch.migrate_mcp_endpoint(odd_ctx_first, "http://old.example:8766/mcp", context_script=new_script)
    assert ctx_only["changed"] is True
    assert ctx_only["context_script_changed"] is True
    assert ctx_only["previous_context_script"] == STALE_CONTEXT_SCRIPT
    assert ctx_only["context_script"] == new_script
    c_start, c_end = ctx_only["context_script_span"]
    assert ctx_only["bytes"] == odd_ctx_first[:c_start] + json.dumps(new_script).encode() + odd_ctx_first[c_end:]
    assert b'"keep\\u00e9\\nbytes"' in ctx_only["bytes"]

    # Both spans migrated, regardless of server key order in the saved JSON.
    for sample in (odd_ctx_first, odd_url_first):
        both = launch.migrate_mcp_endpoint(sample, "https://new.example/mcp", context_script=new_script)
        assert both["changed"] is True
        assert both["context_script_changed"] is True
        assert b'"keep\\u00e9\\nbytes"' in both["bytes"]
        parsed = json.loads(both["bytes"])
        assert parsed["mcpServers"]["workflowy"]["url"] == "https://new.example/mcp"
        assert parsed["mcpServers"]["context"]["args"] == [new_script]
        # Restoring both spans produces the exact original bytes.
        restored = launch.migrate_mcp_endpoint(
            both["bytes"], "http://old.example:8766/mcp", context_script=STALE_CONTEXT_SCRIPT
        )
        assert restored["bytes"] == sample

    # No-op when both URL and context script already match.
    same = launch.migrate_mcp_endpoint(odd_ctx_first, "http://old.example:8766/mcp", context_script=STALE_CONTEXT_SCRIPT)
    assert same["changed"] is False
    assert same["context_script_changed"] is False
    assert same["bytes"] == odd_ctx_first


def test_mcp_url_only_change_admits_context_script_rebind_and_refuses_other_edits(tmp_path):
    build(tmp_path)
    prior = _rewrite_saved_context_script((tmp_path / "mcp.json").read_bytes(), STALE_CONTEXT_SCRIPT)
    rebound = launch.migrate_mcp_endpoint(prior, ENDPOINT, context_script=launch.context_mcp_script())["bytes"]
    delta = launch.mcp_url_only_change(prior, rebound)
    assert delta == {
        "identical": False,
        "url_only": True,
        "previous_url": ENDPOINT,
        "current_url": ENDPOINT,
        "previous_context_script": STALE_CONTEXT_SCRIPT,
        "current_context_script": launch.context_mcp_script(),
        "context_script_changed": True,
    }
    both = launch.migrate_mcp_endpoint(
        prior, "http://10.8.8.8:8766/mcp", context_script=launch.context_mcp_script()
    )["bytes"]
    both_delta = launch.mcp_url_only_change(prior, both)
    assert both_delta["url_only"] is True
    assert both_delta["current_url"] == "http://10.8.8.8:8766/mcp"
    assert both_delta["current_context_script"] == launch.context_mcp_script()
    assert both_delta["context_script_changed"] is True

    # Unrelated change beside context-script migration is still refused.
    tampered = rebound.replace(b"3600000", b"3600001")
    assert launch.mcp_url_only_change(prior, tampered)["url_only"] is False


def test_resume_rebinds_context_tool_path_to_running_host_tree(tmp_path, monkeypatch):
    """P4 §11d S11.3 acceptance: a resume's mcp.json names the running host's tree and equals the saved bytes elsewhere."""
    old, new, fresh = tmp_path / "g000001", tmp_path / "g000002", tmp_path / "fresh"
    old.mkdir(); new.mkdir(); fresh.mkdir()
    cfg1, _ = stage_workflowy_config(tmp_path, url="http://172.18.176.1:8766/mcp")
    monkeypatch.setattr(workflowy_endpoint, "DEFAULT_OPENCODE_CONFIG", cfg1)
    env = {"PATH": "/usr/bin"}

    first = build(old, workflowy_url=None, environ=env)
    # Simulate a snapshot saved under an older runtime commit tree, with non-default whitespace & unicode escape.
    odd_saved = (
        b'{\n "mcpServers": {\n'
        b'  "context": {\n'
        b'   "args": [ "' + STALE_CONTEXT_SCRIPT.encode() + b'" ],\n'
        b'   "command": ' + json.dumps(sys.executable).encode() + b',\n'
        b'   "env": {"CC_CONTEXT_BINDING": "${CC_CONTEXT_BINDING}", "CC_CONTEXT_EXECUTION_ID": "${CC_CONTEXT_EXECUTION_ID}", "CC_CONTEXT_HOST_SOCKET": "${CC_CONTEXT_HOST_SOCKET}"},\n'
        b'   "timeout": 3600000, "type": "stdio"\n'
        b'  },\n'
        b'  "workflowy": {\n'
        b'   "headers": {"Authorization": "Bearer ${WORKFLOWY_MCP_BEARER}"},\n'
        b'   "timeout": 3600000, "type": "http", "url" : "http://172.18.176.1:8766/mcp"\n'
        b'  }\n },\n "note": "keep\\u00e9"\n}\n'
    )
    (old / "mcp.json").write_bytes(odd_saved)
    first["safe"]["mcp_sha256"] = hashlib.sha256(odd_saved).hexdigest()
    (old / "launch.json").write_text(json.dumps(first["safe"]), encoding="utf-8")

    # Fresh launch's context path is the authority.
    build(fresh, workflowy_url=None, environ=env)
    fresh_script = json.loads((fresh / "mcp.json").read_bytes())["mcpServers"]["context"]["args"][0]
    assert fresh_script == launch.context_mcp_script()

    # Case 1: URL unchanged, stale context path -> ONLY context path span is rewritten to running host's tree.
    resumed = build(new, resume=True, snapshot_source=str(old), workflowy_url=None, environ=env)
    new_mcp = (new / "mcp.json").read_bytes()
    assert json.loads(new_mcp)["mcpServers"]["context"]["args"] == [fresh_script]
    assert new_mcp != odd_saved
    assert b'"note": "keep\\u00e9"' in new_mcp
    assert new_mcp == odd_saved.replace(STALE_CONTEXT_SCRIPT.encode(), fresh_script.encode())
    assert (new / "prompt.md").read_bytes() == (old / "prompt.md").read_bytes()
    assert (new / "settings.json").read_bytes() == (old / "settings.json").read_bytes()
    assert resumed["safe"]["mcp_sha256"] == hashlib.sha256(new_mcp).hexdigest()
    delta = launch.mcp_url_only_change(odd_saved, new_mcp)
    assert delta["url_only"] is True and delta["context_script_changed"] is True
    assert delta["current_context_script"] == fresh_script

    # Case 2: Both config URL and stale context path migrate together; all other bytes stay identical.
    new_both = tmp_path / "g000003"
    new_both.mkdir()
    cfg2, _ = stage_workflowy_config(tmp_path, url="http://172.31.0.9:8766/mcp")
    monkeypatch.setattr(workflowy_endpoint, "DEFAULT_OPENCODE_CONFIG", cfg2)
    resumed_both = build(new_both, resume=True, snapshot_source=str(old), workflowy_url=None, environ=env)
    both_mcp = (new_both / "mcp.json").read_bytes()
    assert json.loads(both_mcp)["mcpServers"]["context"]["args"] == [fresh_script]
    assert json.loads(both_mcp)["mcpServers"]["workflowy"]["url"] == "http://172.31.0.9:8766/mcp"
    assert both_mcp == (
        odd_saved
        .replace(STALE_CONTEXT_SCRIPT.encode(), fresh_script.encode())
        .replace(b"http://172.18.176.1:8766/mcp", b"http://172.31.0.9:8766/mcp")
    )
    assert resumed_both["safe"]["workflowy_url_changed"] is True


def test_fork_rebinds_context_tool_path_to_running_host_tree(tmp_path, monkeypatch):
    """P4 §11d S11.3: a fork's mcp.json also migrates a stale context-tool path to the running host's tree."""
    cfg1, _ = stage_workflowy_config(tmp_path, url="http://172.18.176.1:8766/mcp")
    monkeypatch.setattr(workflowy_endpoint, "DEFAULT_OPENCODE_CONFIG", cfg1)
    env = {"PATH": "/usr/bin"}
    base, fork, first = base_snapshot(tmp_path, workflowy_url=None, environ=env)
    stale_mcp = _rewrite_saved_context_script((base / "mcp.json").read_bytes(), STALE_CONTEXT_SCRIPT)
    (base / "mcp.json").write_bytes(stale_mcp)
    first["safe"]["mcp_sha256"] = hashlib.sha256(stale_mcp).hexdigest()
    (base / "launch.json").write_text(json.dumps(first["safe"]), encoding="utf-8")

    # Fork with both moved config URL and stale context script.
    cfg2, _ = stage_workflowy_config(tmp_path, url="http://172.30.0.5:8766/mcp")
    monkeypatch.setattr(workflowy_endpoint, "DEFAULT_OPENCODE_CONFIG", cfg2)
    result = build(
        fork, native_uuid=FORK_ID, fork_from=SESSION_ID, snapshot_source=str(base),
        workflowy_url=None, environ=env,
    )
    fork_mcp = (fork / "mcp.json").read_bytes()
    expected_script = launch.context_mcp_script()
    assert json.loads(fork_mcp)["mcpServers"]["context"]["args"] == [expected_script]
    assert json.loads(fork_mcp)["mcpServers"]["workflowy"]["url"] == "http://172.30.0.5:8766/mcp"
    assert fork_mcp == (
        stale_mcp
        .replace(STALE_CONTEXT_SCRIPT.encode(), expected_script.encode())
        .replace(b"http://172.18.176.1:8766/mcp", b"http://172.30.0.5:8766/mcp")
    )
    assert (fork / "prompt.md").read_bytes() == (base / "prompt.md").read_bytes()
    assert (fork / "settings.json").read_bytes() == (base / "settings.json").read_bytes()
    assert result["safe"]["mcp_sha256"] == hashlib.sha256(fork_mcp).hexdigest()
    delta = launch.mcp_url_only_change(stale_mcp, fork_mcp)
    assert delta["url_only"] is True and delta["context_script_changed"] is True
    assert delta["current_context_script"] == expected_script


def test_claude_roles_json_canonical_keys_no_uppercase_manager_and_no_case_fallback():
    """config/claude-headless-roles.json keys manager/manager_sub directly; retired 'Manager' is gone with zero fallback."""
    import seat_roles

    roles_cfg = json.loads(launch.ROLE_POLICY_PATH.read_text(encoding="utf-8"))
    expected_tools = ["Bash", "Read", "Edit", "Write", "Grep", "Glob", "WebFetch", "WebSearch", "TaskStop"]
    manager_roles = seat_roles.manager_conversation_roles()
    assert manager_roles == ("manager", "manager_sub")
    for role in manager_roles:
        assert role in roles_cfg
        policy = roles_cfg[role]
        assert policy["system_prompt_mode"] == "replace"
        assert policy["disable_skills"] is True
        assert policy["tools"] == expected_tools
        assert launch.role_policy(role) == policy
    assert "Manager" not in roles_cfg
    with pytest.raises(ValueError, match="undeclared native role policy"):
        launch.role_policy("Manager")


def test_carried_pre_c7_manager_resume_keeps_forward_subagent_text_with_lowercase_role(tmp_path):
    """Carried pre-C7 Manager snapshot resumed with Host.resume's lowercase role='manager' keeps --forward-subagent-text."""
    old, new = tmp_path / "carried-g1", tmp_path / "carried-g2"
    old.mkdir()
    new.mkdir()
    first = build(old, role="manager")
    carried_agents = b'{"manager-quick":{"description":"carried","prompt":"carried"}}\n'
    (old / "agents.json").write_bytes(carried_agents)
    carried_safe = {
        **first["safe"],
        "agents_sha256": hashlib.sha256(carried_agents).hexdigest(),
    }
    (old / "launch.json").write_text(json.dumps(carried_safe), encoding="utf-8")

    resumed = build(new, resume=True, snapshot_source=str(old), role="manager")
    assert "--agents" in resumed["argv"]
    assert "--forward-subagent-text" in resumed["argv"]
    assert (new / "agents.json").read_bytes() == carried_agents


def _open_engine_store_for_role_policy_tests(tmp_path: Path):
    """Open an isolated engine.sqlite3 with all registered extension schemas ensured."""
    from engine import identity
    from engine.room import Room
    from engine.state import cutover, VALID_EXTENSION_INTERFACES
    from engine.store import Store

    store_path = tmp_path / "engine.sqlite3"
    store = Store.open(store_path, create=True)
    exts = identity.load_extension_fillers()
    required_schemas = {"state", "login", "operations", "alloc"}
    for iface in VALID_EXTENSION_INTERFACES:
        for piece, _hook in exts.hooks_for(iface):
            required_schemas.update(exts.store_modules_for(piece, iface))
    for schema_name, ensure_fn in cutover.KEPT_SCHEMA_ENSURERS:
        if schema_name in required_schemas:
            ensure_fn(store)
    return store, Room.over(store), store_path


def test_all_fresh_claude_roles_declared_and_collectable_without_default_fallback(tmp_path):
    """[ap:V4DB5M] rev 1: every fresh Claude launch role is explicitly declared, collectable, and default is gone."""
    import seat_roles

    roles_cfg = json.loads(launch.ROLE_POLICY_PATH.read_text(encoding="utf-8"))
    assert "default" not in roles_cfg
    expected_roles = (set(seat_roles.all_seat_roles()) - {"manager_fork"}) | {"seat"}
    assert set(roles_cfg.keys()) == expected_roles

    expected_tools = ["Bash", "Read", "Edit", "Write", "Grep", "Glob", "WebFetch", "WebSearch", "TaskStop"]
    replace_roles = {"manager", "manager_sub", "conductor"}
    for role in sorted(expected_roles):
        run_dir = tmp_path / f"role-{role}"
        run_dir.mkdir()
        result = build(run_dir, role=role)
        policy = result["safe"]["role_policy"]
        assert policy["system_prompt_mode"] == ("replace" if role in replace_roles else "append"), role
        assert policy["tools"] == expected_tools, role
        assert policy["disable_skills"] is True, role
        assert "--disable-slash-commands" in result["argv"], role
        envelope = result["safe"]["collector_envelope"]
        assert envelope["eligible"] is True and envelope["reasons"] == [], (role, envelope["reasons"])


def test_undeclared_role_refuses_in_role_policy_and_pre_effect_in_host_launch(tmp_path, monkeypatch):
    """[ap:V4DB5M] rev 1: undeclared roles fail closed in role_policy and pre-effect in Host.launch."""
    import asyncio
    import sqlite3
    from claude_headless import host as host_mod

    for bad_role in ("inbox", "desk", "allocator", "Manager", "default", "undeclared", ""):
        with pytest.raises(ValueError, match="undeclared native role policy"):
            launch.role_policy(bad_role)

    store, _room, store_path = _open_engine_store_for_role_policy_tests(tmp_path)
    try:
        oc_cfg = tmp_path / "oc_config.json"
        oc_cfg.write_text(json.dumps({"claude_max_seats": 50, "claude_quota_seven_day": 0.97}), encoding="utf-8")
        host_root = tmp_path / "host-root"
        host_root.mkdir()
        h = host_mod.Host(
            root=host_root,
            socket_path=tmp_path / "h.sock",
            engine_store=store,
            f1_config_path=oc_cfg,
        )
        assert h.launch_builder is None

        preflight_calls = {"n": 0}
        claude_cfg_dir = str(tmp_path / "claude-login-dir")

        async def _spy_preflight(**_kw):
            preflight_calls["n"] += 1
            return (
                {
                    "label": "max1",
                    "login": "acct-test",
                    "login_dir": claude_cfg_dir,
                    "login_scope": "acct-1/org-1",
                    "observed_scope": "acct-1/org-1",
                    "profile_ok": True,
                    "usage": {"seven_day": {"utilization": 10.0}, "five_hour": {"utilization": 5.0}},
                    "config_path": str(oc_cfg),
                },
                {"label": "max1", "config_dir": claude_cfg_dir, "identity": "acct-test", "epoch": 1},
                None,
            )

        monkeypatch.setattr(h, "_resolve_claude_preflight", _spy_preflight)
        cwd_dir = tmp_path / "cwd"
        cwd_dir.mkdir()
        entries_before = {p.name for p in host_root.iterdir()}

        with pytest.raises(ValueError, match="undeclared native role policy"):
            asyncio.run(
                h.launch(
                    cwd=str(cwd_dir),
                    model="anthropic/claude-haiku-5-5",
                    effort="low",
                    system_prompt=PROMPT,
                    native_uuid=SESSION_ID,
                    role="inbox",
                )
            )

        # All three assertions fail if Host.launch's pre-effect role_policy guard is removed.
        assert preflight_calls["n"] == 0
        with sqlite3.connect(str(store_path)) as conn:
            assert conn.execute("SELECT COUNT(*) FROM sessions").fetchone()[0] == 0
        assert {p.name for p in host_root.iterdir()} == entries_before
        assert not (host_root / SESSION_ID).exists()
    finally:
        store.close()


def test_cmd_quick_standing_role_emits_canonical_standing_role_and_normalized_seat(tmp_path, monkeypatch):
    """[ap:V4DB5M] rev 1: oc_seat.cmd_quick --standing-role emits role='standing' and normalized seat='role:<name>'."""
    import oc_client
    import oc_seat
    import oc_seat_posture

    store, room, _store_path = _open_engine_store_for_role_policy_tests(tmp_path)
    try:
        with store.write("state") as tx:
            tx.execute(
                """INSERT INTO sessions (
                    id, engine, role, model, program_kind, close_on_done, seat, holds_seat, covered_seq, started_at
                ) VALUES ('ses_mgr_stand', 'opencode', 'manager', 'openai/gpt-6.1-sol', 'freestanding', 0, 'role:primary', 1, 0, 100.0)"""
            )

        catalog = oc_seat.load_provider_catalog()
        env = {"OPENCODE_SESSION_ID": "ses_mgr_stand"}
        chosen_roles: list[str | None] = []
        seq = {"n": 0}
        host_calls: list[tuple[str, dict]] = []

        def _fake_choose_seat(role, program, agent, model, variant, neon_allowed, **kw):
            chosen_roles.append(role)
            if model and str(model).startswith("anthropic/"):
                return oc_seat_posture.SeatChoice(
                    agent=agent or "quick-opus55-high",
                    model=model,
                    variant=variant or "high",
                    pool=None,
                    pool_read=None,
                    passed_over=(),
                    ladder=None,
                    rung=None,
                )
            return oc_seat_posture.SeatChoice(
                agent=agent or "quick-sol61-high",
                model="openai/gpt-6.1-sol",
                variant=variant or "high",
                pool=None,
                pool_read=None,
                passed_over=(),
                ladder=None,
                rung=None,
            )

        monkeypatch.setattr(oc_seat_posture, "choose_seat", _fake_choose_seat)
        monkeypatch.setattr(
            oc_client,
            "oc_create_session",
            lambda **kw: {"id": f"ses_st_{(seq.__setitem__('n', seq['n'] + 1) or seq['n'])}"},
        )
        monkeypatch.setattr(oc_client, "oc_put_instruction_entry", lambda *a, **kw: (204, None))

        ap = oc_seat.build_parser()
        # 1. Bare --standing-role inbox
        a1 = ap.parse_args([
            "quick", "--model", "openai/gpt-6.1-sol", "--variant", "high",
            "--socket", "[ap:STK001]", "--standing-role", "inbox", "--no-wait",
        ])
        assert oc_seat.cmd_quick(a1, store=store, room=room, catalog=catalog, env=env) == 0
        s1 = room.session("ses_st_1", live=False)["data"]
        assert s1["role"] == "standing"
        assert s1["seat"] == "role:inbox"
        assert s1["close_on_done"] is False
        assert chosen_roles[-1] == "inbox"

        # 2. Prefixed --standing-role role:inbox (must never double-prefix role:role:inbox)
        a2 = ap.parse_args([
            "quick", "--model", "openai/gpt-6.1-sol", "--variant", "high",
            "--socket", "[ap:STK002]", "--standing-role", "role:inbox", "--no-wait",
        ])
        assert oc_seat.cmd_quick(a2, store=store, room=room, catalog=catalog, env=env) == 0
        s2 = room.session("ses_st_2", live=False)["data"]
        assert s2["role"] == "standing"
        assert s2["seat"] == "role:inbox"
        assert s2["close_on_done"] is False
        assert chosen_roles[-1] == "inbox"

        # 3. Claude-routed --standing-role allocator: host launch receives canonical role="standing"
        class _RecordingClaudeHost:
            def call(self, method: str, **params):
                host_calls.append((method, dict(params)))
                sid = "cc-11111111-2222-3333-4444-555555555555"
                with store.write("state") as tx:
                    tx.execute(
                        """INSERT INTO sessions (
                            id, engine, role, model, requested_model, generation, boot_id, binding_sha256,
                            run_dir, cwd, effort, program_kind, close_on_done, seat, holds_seat, covered_seq, started_at
                        ) VALUES (?, 'claude', ?, ?, ?, 1, 'boot-1', 'sha-1', '/tmp/r', '/tmp/cwd', 'high', 'freestanding', 0, ?, 0, 0, 100.0)""",
                        (sid, params["role"], params["model"], params["model"], params["seat"]),
                    )
                return {"session": sid, "execution_id": sid, "generation": 1}

        a3 = ap.parse_args([
            "quick", "--model", "anthropic/claude-opus-5-5", "--variant", "high",
            "--socket", "[ap:STK003]", "--standing-role", "allocator", "--no-wait",
        ])
        assert oc_seat.cmd_quick(a3, store=store, room=room, host=_RecordingClaudeHost(), catalog=catalog, env=env) == 0
        assert host_calls and host_calls[-1][0] == "launch"
        rpc = host_calls[-1][1]
        assert rpc["role"] == "standing"
        assert rpc["seat"] == "role:allocator"
        assert chosen_roles[-1] == "allocator"
        assert launch.role_policy(rpc["role"])["disable_skills"] is True
    finally:
        store.close()


def test_resume_of_pre_fix_default_tools_and_pre_policy_snapshots_still_succeeds(tmp_path):
    """[ap:V4DB5M] rev 1: resuming pre-fix (Allocator #231 shape) and pre-policy snapshots keeps stored policy."""
    old_prefix, new_prefix = tmp_path / "prefix-g1", tmp_path / "prefix-g2"
    old_prefix.mkdir()
    new_prefix.mkdir()
    first = build(old_prefix, role="worker")
    pre_fix_policy = {"system_prompt_mode": "append", "tools": "default", "disable_skills": False}
    (old_prefix / "launch.json").write_text(
        json.dumps({**first["safe"], "role_policy": pre_fix_policy}),
        encoding="utf-8",
    )
    resumed = build(new_prefix, resume=True, snapshot_source=str(old_prefix), role="standing")
    assert resumed["safe"]["role_policy"] == pre_fix_policy
    assert pair(resumed["argv"], "--tools") == "default"
    assert "--disable-slash-commands" not in resumed["argv"]

    old_legacy, new_legacy = tmp_path / "legacy-g1", tmp_path / "legacy-g2"
    old_legacy.mkdir()
    new_legacy.mkdir()
    first_legacy = build(old_legacy, role="worker")
    legacy_safe = dict(first_legacy["safe"])
    legacy_safe.pop("role_policy", None)
    (old_legacy / "launch.json").write_text(json.dumps(legacy_safe), encoding="utf-8")
    resumed_legacy = build(new_legacy, resume=True, snapshot_source=str(old_legacy), role="standing")
    assert resumed_legacy["safe"]["role_policy"] == pre_fix_policy
    assert pair(resumed_legacy["argv"], "--tools") == "default"
