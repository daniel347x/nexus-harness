#!/usr/bin/env python3
"""native_surface: the one inventory of the native surface — its exact entries, its derived views, and every way a
file can be refused. Run: bash scripts/run_tests.sh scripts/test_native_surface.py
"""
import hashlib
import sys
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent
REPO = HERE.parent
sys.path.insert(0, str(HERE))
import native_surface  # noqa: E402

VALID_PATH = '[path]\nwsl_system_tail = []\nwindows_user_tail = []\n'


def load(tmp_path: Path, text: str):
    path = tmp_path / 'native_surface.toml'
    path.write_text(text, encoding='utf-8')
    return native_surface._load(path)


def test_the_real_file_parses_and_its_revision_is_its_own_bytes():
    raw = (REPO / 'config' / 'native_surface.toml').read_bytes()
    assert native_surface.revision() == hashlib.sha256(raw).hexdigest()[:12]
    assert len(native_surface.revision()) == 12 and all(c in '0123456789abcdef' for c in native_surface.revision())


def test_known_is_an_exact_entry_and_case_sensitive():
    assert native_surface.known('claude', 'env', 'CLAUDE_CODE_SESSION_ID') is True
    assert native_surface.known('claude', 'env', 'claude_code_session_id') is False
    assert native_surface.known('claude', 'env', 'CLAUDE_CODE_UNLISTED') is False
    assert native_surface.known('no-runtime', 'env', 'CLAUDE_CODE_SESSION_ID') is False
    assert native_surface.known('claude', 'no-surface', 'CLAUDE_CODE_SESSION_ID') is False


def test_names_are_a_frozenset_per_surface_and_status():
    session = native_surface.names('claude', 'env', 'session')
    assert isinstance(session, frozenset) and 'AI_AGENT' in session and 'GIT_EDITOR' in session
    assert native_surface.names('claude', 'env') == session
    assert native_surface.names('claude', 'env', 'ignored') == frozenset()
    assert native_surface.names('no-runtime', 'env') == frozenset()
    assert native_surface.names('claude', 'no-surface', 'session') == frozenset()


PROFILE_KEYS = {
    "autoCompactEnabled", "autoMemoryEnabled", "idleCompaction", "fastMode", "attribution",
    "includeGitInstructions", "bashOutputMaxChars", "env", "cleanupPeriodDays",
}
PROFILE_ENV = {
    "API_FORCE_IDLE_TIMEOUT", "API_TIMEOUT_MS", "BASH_DEFAULT_TIMEOUT_MS", "BASH_MAX_TIMEOUT_MS",
    "CLAUDE_ASYNC_AGENT_STALL_TIMEOUT_MS", "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC",
    "CLAUDE_CODE_EMIT_SESSION_STATE_EVENTS", "CLAUDE_CODE_FILE_READ_MAX_OUTPUT_TOKENS",
    "CLAUDE_CODE_FORK_SUBAGENT", "CLAUDE_CODE_GLOB_NO_IGNORE", "CLAUDE_CODE_GLOB_TIMEOUT_SECONDS",
    "CLAUDE_CODE_MAX_CONTEXT_TOKENS", "CLAUDE_CODE_MAX_MCP_DESCRIPTION_LENGTH",
    "CLAUDE_CODE_MAX_OUTPUT_TOKENS", "CLAUDE_CODE_MAX_RETRIES", "CLAUDE_CODE_MCP_ALLOWLIST_ENV",
    "CLAUDE_CODE_MCP_AUTO_BACKGROUND_MS", "CLAUDE_CODE_MCP_STARTUP_WAIT_MS",
    "CLAUDE_CODE_MCP_TOOL_IDLE_TIMEOUT", "CLAUDE_CODE_OAUTH_TOKEN", "CLAUDE_CODE_PRINT_BG_WAIT_CEILING_MS",
    "CLAUDE_CODE_RETRY_WATCHDOG", "CLAUDE_CODE_SDK_READS_SESSION_STATE",
    "CLAUDE_CODE_SESSIONEND_HOOKS_TIMEOUT_MS", "CLAUDE_CODE_SHELL", "CLAUDE_CODE_USER_DIALOG_TIMEOUT_MS",
    "CLAUDE_CODE_WEBFETCH_DEADLINE_MS", "CLAUDE_CONFIG_DIR", "CLAUDE_ENABLE_BYTE_WATCHDOG",
    "CLAUDE_ENABLE_STREAM_WATCHDOG", "CLAUDE_STREAM_IDLE_TIMEOUT_MS", "DISABLE_AUTOUPDATER",
    "DISABLE_AUTO_COMPACT", "DISABLE_COMPACT", "DISABLE_CRON", "DISABLE_ERROR_REPORTING",
    "DISABLE_TELEMETRY", "ENABLE_TOOL_SEARCH", "MAX_MCP_OUTPUT_TOKENS", "MCP_CONNECT_TIMEOUT_MS",
    "MCP_TIMEOUT", "MCP_TOOL_TIMEOUT",
}
FRAME_TYPES = {
    "assistant", "auth_status", "command_lifecycle", "control_cancel_request", "control_request",
    "control_response", "rate_limit_event", "result", "stream_event", "system", "tool_progress",
    "tool_use_summary", "user",
}
SYSTEM_SUBTYPES = {
    "api_retry", "background_tasks_changed", "compact_boundary", "init", "local_command_output",
    "permission_denied", "session_state_changed", "status", "task_notification", "task_progress",
    "task_started", "task_updated", "thinking_tokens", "turn_duration", "vcs_state_changed",
}
HOOK_EVENTS = {"PostInvocation", "PostToolUse", "PreInvocation", "PreToolUse", "SessionStart", "Stop"}
SESSION_UPDATES_CONSUMED = {"usage_update", "config_option_update", "tool_call", "tool_call_update",
                            "agent_message_chunk"}
SESSION_UPDATES_IGNORED = {"agent_thought_chunk", "plan", "available_commands_update",
                           "current_mode_update", "user_message_chunk", "session_info_update"}


def test_the_v2a_surfaces_are_the_literals_their_module_views_replace():
    """Each view equals the hand list it replaced, and that list is deleted (NP4, P5 §4.4)."""
    from claude_headless import antigravity, host, launch

    assert native_surface.names('claude', 'profile_key') == PROFILE_KEYS
    assert native_surface.names('claude', 'profile_env') == PROFILE_ENV
    assert native_surface.names('claude', 'frame_type') == FRAME_TYPES
    assert native_surface.names('claude', 'system_subtype') == SYSTEM_SUBTYPES
    assert set(native_surface.names('antigravity', 'hook_event')) == HOOK_EVENTS
    assert native_surface.names('antigravity', 'session_update', 'consumed') == SESSION_UPDATES_CONSUMED
    assert native_surface.names('antigravity', 'session_update', 'ignored') == SESSION_UPDATES_IGNORED
    # The module constants are those views: one definition, never two.
    assert set(host.KNOWN_TYPES) == FRAME_TYPES
    assert set(host.SYSTEM_SUBTYPES) == SYSTEM_SUBTYPES
    assert set(antigravity.HOOK_EVENTS) == HOOK_EVENTS
    assert launch.ENVELOPE_REVIEWED_PROFILE_KEYS == PROFILE_KEYS
    assert launch.ENVELOPE_REVIEWED_PROFILE_ENV == PROFILE_ENV


def test_entry_returns_the_declared_fields_or_none():
    assert native_surface.entry('claude', 'cli_flag', '--thinking-display') == {'status': 'consumed', 'hidden': True}
    assert native_surface.entry('claude', 'cli_flag', '--tools') == {'status': 'consumed'}
    assert native_surface.entry('claude', 'cli_flag', '--not-a-flag') is None
    assert native_surface.entry('no-runtime', 'cli_flag', '--tools') is None
    assert native_surface.entry('claude', 'no-surface', '--tools') is None
    # A caller can mutate its copy without touching the inventory.
    copy = native_surface.entry('claude', 'tool', 'Bash')
    copy['status'] = 'ignored'
    assert native_surface.entry('claude', 'tool', 'Bash') == {'status': 'consumed'}


CLAUDE_TOOLS_CONSUMED = {
    'Bash', 'Grep', 'Glob',
    'mcp__workflowy__anchor', 'mcp__workflowy__beacon', 'mcp__workflowy__glimpse',
    'mcp__workflowy__lightning_rod', 'mcp__workflowy__node', 'mcp__workflowy__slice_group',
    'mcp__workflowy__system', 'mcp__workflowy__tag',
}
CLAUDE_TOOLS_IGNORED = {
    'Read', 'Edit', 'Write', 'WebFetch', 'WebSearch', 'TaskStop', 'Agent', 'SendMessage',
    'Task', 'mcp__context__context_status',
}
ANTIGRAVITY_TOOLS_IGNORED = {
    'read_file', 'write_file', 'edit_file', 'search_web', 'invoke_subagent', 'define_subagent',
    'manage_subagents', 'send_message', 'update_steps', 'ask_question', 'run_workflow', 'swarm',
    'list_resources', 'read_resource'}
READBACK_KEYS = {'autoCompactEnabled', 'idleCompaction', 'autoMemoryEnabled', 'fastMode', 'hooks', 'env'}
CONTROL_METHODS = {'apply_effort', 'apply_flag_settings', 'get_settings', 'interrupt', 'mcp_reconnect',
                   'mcp_status', 'set_model', 'stop_task'}
CLI_FLAGS = {
    '--append-system-prompt-file', '--effort', '--include-partial-messages', '--input-format', '--mcp-config',
    '--model', '--output-format', '--permission-mode', '--permission-prompt-tool', '--permission-prompts',
    '--replay-user-messages', '--resume', '--session-id', '--setting-sources', '--settings',
    '--strict-mcp-config', '--system-prompt-file', '--thinking-display', '--tools', '--verbose'}
HIDDEN_FLAGS = {'--thinking-display', '--system-prompt-file', '--append-system-prompt-file'}
ACP_METHODS = {'initialize', 'session/new', 'session/load', 'session/fork', 'session/prompt',
               'session/set_config_option', 'session/request_permission', 'session/update'}
STEP_TYPES = {'PLANNER_RESPONSE', 'USER_INPUT', 'CHECKPOINT', 'GENERIC', 'SYSTEM_MESSAGE'}
STEP_STATUSES = {'DONE', 'RUNNING', 'ERROR', 'INVALID', 'CANCELED'}


def test_the_v4_surfaces_are_the_literals_their_module_views_replace():
    from claude_headless import agy_context, antigravity, controls, host
    from claude_headless.catalog import rules

    assert native_surface.names('claude', 'tool', 'consumed') == CLAUDE_TOOLS_CONSUMED
    assert native_surface.names('claude', 'tool', 'ignored') == CLAUDE_TOOLS_IGNORED
    assert native_surface.names('antigravity', 'tool', 'consumed') == {'run_command', 'manage_task', 'schedule',
                                                                     'call_mcp_tool'}
    assert native_surface.names('antigravity', 'tool', 'ignored') == ANTIGRAVITY_TOOLS_IGNORED
    assert native_surface.names('claude', 'readback_key') == READBACK_KEYS
    assert native_surface.names('claude', 'control') == CONTROL_METHODS
    assert native_surface.names('claude', 'cli_flag') == CLI_FLAGS
    assert {flag for flag in CLI_FLAGS if native_surface.entry('claude', 'cli_flag', flag).get('hidden')} == HIDDEN_FLAGS
    assert native_surface.names('antigravity', 'cli_flag') == {'--process-per-session',
                                                               '--dangerously-skip-permissions', '--log-file', '--json'}
    assert native_surface.names('antigravity', 'acp_method') == ACP_METHODS
    assert native_surface.names('antigravity', 'step_type') == STEP_TYPES
    assert native_surface.names('antigravity', 'step_status') == STEP_STATUSES
    # The module constants are those views: one definition, never two.
    assert set(controls.CONTROL_METHODS) == CONTROL_METHODS
    assert set(agy_context.KNOWN_STEP_TYPES) == STEP_TYPES
    assert set(agy_context.KNOWN_STEP_STATUSES) == STEP_STATUSES
    assert set(agy_context.GENERIC_ENDS) == STEP_STATUSES - {'DONE', 'RUNNING'}
    assert set(antigravity.KNOWN_ACP_METHODS) == ACP_METHODS
    assert antigravity.CONSUMED_TOOLS == {'run_command', 'manage_task', 'schedule', 'call_mcp_tool'}
    assert rules.FALSE_REQUIRED_READBACK_KEYS == ('autoCompactEnabled', 'idleCompaction', 'autoMemoryEnabled',
                                                  'fastMode')
    assert host.INITIALIZE_HOOKS['PreToolUse'][0]['matcher'] == 'Bash|Grep|Glob'


def test_env_runtime_answers_by_the_most_specific_prefix_then_a_session_name():
    assert native_surface.env_runtime('CLAUDE_CODE_ANYTHING') == 'claude'
    assert native_surface.env_runtime('ANTHROPIC_API_KEY') == 'claude'
    assert native_surface.env_runtime('ENABLE_TOOL_SEARCH') == 'claude'
    assert native_surface.env_runtime('ANTIGRAVITY_CSRF_TOKEN') == 'antigravity'
    assert native_surface.env_runtime('AGY_SCRIPTS') == 'antigravity'
    assert native_surface.env_runtime('OPENCODE_SESSION_ID') == 'opencode'
    assert native_surface.env_runtime('AGY_CONTEXT_BINDING') == 'harness'  # the longer harness prefix wins
    assert native_surface.env_runtime('CC_CONTEXT_EXECUTION_ID') == 'harness'
    assert native_surface.env_runtime('AI_AGENT') == 'claude'  # a session name, behind no prefix
    assert native_surface.env_runtime('GIT_EDITOR') == 'claude'
    assert native_surface.env_runtime('PATH') is None
    assert native_surface.env_runtime('FOO_SESSION_TOKEN') is None


def test_service_returns_only_starter_and_own_and_refuses_an_undeclared_name():
    declaration = native_surface.service('claude-host')
    assert set(declaration) == {'starter', 'own'}
    assert 'OC_CLAUDE_HOST_SOCKET' in declaration['starter']
    assert declaration['own'] == ()
    with pytest.raises(KeyError):
        native_surface.service('no-such-service')


def test_path_config_is_the_declared_tails_as_tuples():
    config = native_surface.path_config()
    assert set(config) == {'wsl_system_tail', 'windows_user_tail'}
    assert isinstance(config['wsl_system_tail'], tuple) and '/usr/lib/wsl/lib' in config['wsl_system_tail']
    assert config['windows_user_tail'] == ('AppData/Local/Microsoft/WindowsApps',)


@pytest.mark.parametrize('text,message', [
    ('this is not toml\n', 'native_surface.toml'),
    ('schema = 2\n' + VALID_PATH, 'schema'),
    ('schema = "1"\n' + VALID_PATH, 'schema'),
    ('schema = true\n' + VALID_PATH, 'schema'),
    ('schema = 1\n[unknown]\nx = 1\n' + VALID_PATH, 'unknown top-level'),
    ('schema = 1\n', 'missing the [path] table'),
    ('schema = 1\n[path]\nwsl_system_tail = "x"\n', 'list of strings'),
    ('schema = 1\n[path]\nwindows_user_tail = [1]\n', 'list of strings'),
    ('schema = 1\n' + VALID_PATH + '[runtime.claude]\nenv_prefixes = "CLAUDE"\n', 'list of strings'),
    ('schema = 1\n' + VALID_PATH + '[service.a]\nstarter = 3\n', 'list of strings'),
    ('schema = 1\n' + VALID_PATH + '[service.a]\nown = [true]\n', 'list of strings'),
    ('schema = 1\n' + VALID_PATH + '[surface.claude.env]\nX = { status = "maybe" }\n', 'status'),
    ('schema = 1\n' + VALID_PATH + '[surface.claude.env]\nX = { status = "ignored" }\n', 'non-empty why'),
    ('schema = 1\n' + VALID_PATH + '[surface.claude.env]\nX = { status = "ignored", why = "  " }\n', 'non-empty why'),
    ('schema = 1\n' + VALID_PATH + '[surface.claude.env]\nX = { status = "consumed", why = 3 }\n', 'must be a string'),
])
def test_every_way_a_file_is_refused(tmp_path, text, message):
    with pytest.raises(native_surface.InventoryError) as raised:
        load(tmp_path, text)
    assert message in str(raised.value)


def test_a_valid_fixture_loads_with_its_own_revision(tmp_path):
    text = ('schema = 1\n[path]\nwsl_system_tail = ["/opt/x"]\nwindows_user_tail = []\n'
            '[service.s]\nstarter = ["A"]\nown = ["B"]\n[surface.claude.env]\nX = { status = "session" }\n')
    document = load(tmp_path, text)
    assert document['revision'] == hashlib.sha256(text.encode('utf-8')).hexdigest()[:12]
    assert document['path']['wsl_system_tail'] == ('/opt/x',)
    assert document['services']['s'] == {'starter': ('A',), 'own': ('B',), 'why': {}}
    assert document['surfaces']['claude']['env'] == {'X': {'status': 'session'}}


def test_a_missing_file_is_an_inventory_error(tmp_path):
    with pytest.raises(native_surface.InventoryError):
        native_surface._load(tmp_path / 'absent.toml')
