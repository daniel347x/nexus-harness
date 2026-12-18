#!/usr/bin/env python3
"""native_surface: the one inventory of the native surface — its exact entries, its derived views, and every way a
file can be refused. Run: bash scripts/run_tests.sh scripts/test_native_surface.py
"""
import hashlib
import json
import sys
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent
REPO = HERE.parent
sys.path.insert(0, str(HERE))
import native_surface  # noqa: E402

VALID_PATH = '[path]\nbase_posix_path = ["/usr/bin"]\nwsl_system_tail = []\nwindows_user_tail = []\n'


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
    assert session <= native_surface.names('claude', 'env')
    # Status slices partition a surface cleanly without overlap.
    all_tools = native_surface.names('claude', 'tool')
    parts = [native_surface.names('claude', 'tool', status) for status in native_surface.STATUSES]
    assert frozenset().union(*parts) == all_tools
    assert sum(len(part) for part in parts) == len(all_tools)
    assert native_surface.names('claude', 'tool', 'consumed') and native_surface.names('claude', 'tool', 'ignored')
    assert native_surface.names('no-runtime', 'env') == frozenset()
    assert native_surface.names('claude', 'no-surface', 'session') == frozenset()


# Required consumed/set floors: a lost consumed or set name fails here; a reviewed addition never needs a test edit.
REQUIRED_FRAME_TYPES = {
    'assistant', 'auth_status', 'command_lifecycle', 'control_cancel_request', 'control_request',
    'control_response', 'rate_limit_event', 'result', 'stream_event', 'system', 'tool_progress',
    'tool_use_summary', 'user',
}
REQUIRED_SYSTEM_SUBTYPES = {
    'api_retry', 'background_tasks_changed', 'compact_boundary', 'init', 'local_command_output',
    'permission_denied', 'session_state_changed', 'status', 'task_notification', 'task_progress',
    'task_started', 'task_updated', 'thinking_tokens', 'turn_duration', 'vcs_state_changed',
}
REQUIRED_HOOK_EVENTS = {'PostInvocation', 'PostToolUse', 'PreInvocation', 'PreToolUse', 'SessionStart', 'Stop'}
REQUIRED_SESSION_UPDATES = {'usage_update', 'config_option_update', 'tool_call', 'tool_call_update',
                            'agent_message_chunk'}
REQUIRED_READBACK_KEYS = {'autoCompactEnabled', 'idleCompaction', 'autoMemoryEnabled', 'fastMode', 'hooks', 'env'}
REQUIRED_CONTROL_METHODS = {'apply_effort', 'apply_flag_settings', 'get_settings', 'interrupt', 'mcp_reconnect',
                            'mcp_status', 'stop_task'}
REQUIRED_CLAUDE_FLAGS = {
    '--append-system-prompt-file', '--effort', '--include-partial-messages', '--input-format', '--mcp-config',
    '--model', '--output-format', '--permission-mode', '--permission-prompt-tool', '--permission-prompts',
    '--replay-user-messages', '--resume', '--session-id', '--setting-sources', '--settings',
    '--strict-mcp-config', '--system-prompt-file', '--thinking-display', '--tools', '--verbose',
}
REQUIRED_HIDDEN_FLAGS = {'--thinking-display', '--system-prompt-file', '--append-system-prompt-file'}
REQUIRED_ANTIGRAVITY_FLAGS = {'--process-per-session', '--dangerously-skip-permissions', '--log-file', '--json', '--add-dir'}
REQUIRED_ACP_METHODS = {'initialize', 'session/new', 'session/load', 'session/fork', 'session/prompt',
                        'session/set_config_option', 'session/request_permission', 'session/update'}
REQUIRED_STEP_TYPES = {'PLANNER_RESPONSE', 'USER_INPUT', 'CHECKPOINT', 'GENERIC', 'SYSTEM_MESSAGE'}
REQUIRED_STEP_STATUSES = {'DONE', 'RUNNING', 'ERROR', 'INVALID', 'CANCELED'}


def test_module_views_come_from_the_inventory_and_keep_the_real_guard_matchers():
    """Each module constant is derived from config/native_surface.toml (one definition, never two), and the
    guards' actual matchers stay intact regardless of reviewed additions."""
    from claude_headless import antigravity, controls, host, launch

    assert set(antigravity.HOOK_EVENTS) == native_surface.names('antigravity', 'hook_event')
    assert launch.ENVELOPE_REVIEWED_PROFILE_KEYS == native_surface.names('claude', 'profile_key')
    assert launch.ENVELOPE_REVIEWED_PROFILE_ENV == native_surface.names('claude', 'profile_env')
    assert set(controls.CONTROL_METHODS) == native_surface.names('claude', 'control')
    assert set(antigravity.KNOWN_ACP_METHODS) == native_surface.names('antigravity', 'acp_method')
    assert host.INITIALIZE_HOOKS['PreToolUse'][0]['matcher'] == 'Bash|Grep|Glob'


def test_claude_initialize_hooks_register_user_prompt_submit_and_preserve_pre_tool_use(tmp_path: Path):
    """INITIALIZE_HOOKS and Host._initialize_session register UserPromptSubmit (no matcher) beside unchanged PreToolUse."""
    import asyncio
    from claude_headless import host

    assert getattr(host, 'USER_PROMPT_SUBMIT_HOOK', None) == 'transcript-path-guard'
    assert set(host.INITIALIZE_HOOKS) == {'PreToolUse', 'UserPromptSubmit'}
    assert host.INITIALIZE_HOOKS['PreToolUse'] == [
        {
            'matcher': 'Bash|Grep|Glob',
            'hookCallbackIds': [host.ROOT_SEARCH_HOOK],
            'timeout': 3600,
        }
    ]
    ups_entries = host.INITIALIZE_HOOKS['UserPromptSubmit']
    assert ups_entries == [
        {
            'hookCallbackIds': ['transcript-path-guard'],
            'timeout': 3600,
        }
    ]
    assert 'matcher' not in ups_entries[0]

    from types import SimpleNamespace

    sent: list[tuple[str, dict]] = []

    class _FakeInitSession:
        initialize_reply = None

        async def run_control(self, subtype: str, payload: dict):
            sent.append((subtype, payload))
            return {'status': 'success', 'response': {'response': {}}}

        async def verify_initial_settings(self):
            return None

    asyncio.run(host.Host._initialize_session(SimpleNamespace(engine_store=None), _FakeInitSession()))  # type: ignore[arg-type]

    assert len(sent) == 1
    subtype, payload = sent[0]
    assert subtype == 'initialize'
    hooks = payload['hooks']
    assert hooks['PreToolUse'] == [
        {
            'matcher': 'Bash|Grep|Glob',
            'hookCallbackIds': ['root-search-guard'],
            'timeout': 3600,
        }
    ]
    assert hooks['UserPromptSubmit'] == [
        {
            'hookCallbackIds': ['transcript-path-guard'],
            'timeout': 3600,
        }
    ]
    assert 'matcher' not in hooks['UserPromptSubmit'][0]


def test_every_required_consumed_and_set_name_is_declared():
    """A lost consumed/set name fails here; adding reviewed entries (ignored, session, set or consumed) never does."""
    profile = json.loads((REPO / 'config' / 'claude-headless-settings.json').read_text(encoding='utf-8'))
    assert set(profile) | {'cleanupPeriodDays'} <= native_surface.names('claude', 'profile_key', 'set')
    assert set(profile['env']) | {'CLAUDE_CODE_OAUTH_TOKEN', 'CLAUDE_CONFIG_DIR', 'CLAUDE_CODE_SHELL'} <= (
        native_surface.names('claude', 'profile_env', 'set'))
    assert REQUIRED_FRAME_TYPES <= native_surface.names('claude', 'frame_type', 'consumed')
    assert REQUIRED_SYSTEM_SUBTYPES <= native_surface.names('claude', 'system_subtype', 'consumed')
    assert REQUIRED_HOOK_EVENTS <= native_surface.names('antigravity', 'hook_event', 'consumed')
    assert REQUIRED_SESSION_UPDATES <= native_surface.names('antigravity', 'session_update', 'consumed')
    assert {'Bash', 'Grep', 'Glob'} <= native_surface.names('claude', 'tool', 'consumed')
    assert {'run_command', 'manage_task', 'schedule', 'call_mcp_tool'} <= native_surface.names('antigravity', 'tool',
                                                                                               'consumed')
    assert REQUIRED_READBACK_KEYS <= native_surface.names('claude', 'readback_key', 'consumed')
    assert REQUIRED_CONTROL_METHODS <= native_surface.names('claude', 'control', 'consumed')
    assert REQUIRED_CLAUDE_FLAGS <= native_surface.names('claude', 'cli_flag', 'consumed')
    hidden = {flag for flag in native_surface.names('claude', 'cli_flag')
              if (native_surface.entry('claude', 'cli_flag', flag) or {}).get('hidden')}
    assert REQUIRED_HIDDEN_FLAGS <= hidden
    assert REQUIRED_ANTIGRAVITY_FLAGS <= native_surface.names('antigravity', 'cli_flag', 'consumed')
    assert REQUIRED_ACP_METHODS <= native_surface.names('antigravity', 'acp_method', 'consumed')
    assert REQUIRED_STEP_TYPES <= native_surface.names('antigravity', 'step_type', 'consumed')
    assert REQUIRED_STEP_STATUSES <= native_surface.names('antigravity', 'step_status', 'consumed')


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


def test_reviewed_additions_to_any_surface_load_cleanly_without_breaking_consumed_names(tmp_path):
    """Adding new reviewed entries to a copy of the real inventory keeps every required consumed name intact."""
    text = (REPO / 'config' / 'native_surface.toml').read_text(encoding='utf-8')
    augmented = (
        text
        .replace('[surface.claude.readback_key]\n',
                 '[surface.claude.readback_key]\n'
                 'fixtureNewReadback = { status = "ignored", why = "fixture addition" }\n', 1)
        .replace('[surface.claude.tool]\n',
                 '[surface.claude.tool]\n'
                 'FixtureNewTool = { status = "ignored", why = "fixture addition" }\n', 1)
        .replace('[surface.antigravity.session_update]\n',
                 '[surface.antigravity.session_update]\n'
                 'fixture_new_update = { status = "ignored", why = "fixture addition" }\n', 1)
    )
    document = load(tmp_path, augmented)
    assert document['surfaces']['claude']['readback_key']['fixtureNewReadback']['status'] == 'ignored'
    assert document['surfaces']['claude']['tool']['FixtureNewTool']['status'] == 'ignored'
    assert document['surfaces']['antigravity']['session_update']['fixture_new_update']['status'] == 'ignored'
    consumed_readback = {k for k, v in document['surfaces']['claude']['readback_key'].items()
                         if v.get('status') == 'consumed'}
    assert REQUIRED_READBACK_KEYS <= consumed_readback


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
    assert {'TERM', 'DISPLAY', 'WSL_DISTRO_NAME', 'WSL_INTEROP'} <= set(declaration['starter'])
    assert declaration['own'] == ()
    # D2 banned the caller's socket: a host start never inherits OC_CLAUDE_HOST_SOCKET from its starter.
    assert 'OC_CLAUDE_HOST_SOCKET' not in declaration['starter']
    assert 'OC_CLAUDE_HOST_SOCKET' not in declaration['own']
    with pytest.raises(KeyError):
        native_surface.service('no-such-service')


def test_path_config_is_the_declared_tails_as_tuples():
    config = native_surface.path_config()
    assert set(config) == {'base_posix_path', 'wsl_system_tail', 'windows_user_tail'}
    assert isinstance(config['base_posix_path'], tuple) and '/usr/bin' in config['base_posix_path']
    assert all(entry.startswith('/') for entry in config['base_posix_path'])
    assert isinstance(config['wsl_system_tail'], tuple) and '/usr/lib/wsl/lib' in config['wsl_system_tail']
    assert config['windows_user_tail'] == ('AppData/Local/Microsoft/WindowsApps',)


@pytest.mark.parametrize('text,message', [
    ('this is not toml\n', 'native_surface.toml'),
    ('schema = 2\n' + VALID_PATH, 'schema'),
    ('schema = "1"\n' + VALID_PATH, 'schema'),
    ('schema = true\n' + VALID_PATH, 'schema'),
    ('schema = 1\n[unknown]\nx = 1\n' + VALID_PATH, 'unknown top-level'),
    ('schema = 1\n', 'missing the [path] table'),
    ('schema = 1\n[path]\nwsl_system_tail = []\nwindows_user_tail = []\n', 'missing [path] base_posix_path'),
    ('schema = 1\n[path]\nbase_posix_path = []\n', 'non-empty list of absolute POSIX paths'),
    ('schema = 1\n[path]\nbase_posix_path = ["usr/bin"]\n', 'invalid absolute POSIX path'),
    ('schema = 1\n[path]\nbase_posix_path = ["/usr/bin"]\nwsl_system_tail = "x"\n', 'list of strings'),
    ('schema = 1\n[path]\nbase_posix_path = ["/usr/bin"]\nwindows_user_tail = [1]\n', 'list of strings'),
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
    text = ('schema = 1\n[path]\nbase_posix_path = ["/usr/bin"]\nwsl_system_tail = ["/opt/x"]\n'
            'windows_user_tail = []\n'
            '[service.s]\nstarter = ["A"]\nown = ["B"]\n[surface.claude.env]\nX = { status = "session" }\n')
    document = load(tmp_path, text)
    assert document['revision'] == hashlib.sha256(text.encode('utf-8')).hexdigest()[:12]
    assert document['path']['base_posix_path'] == ('/usr/bin',)
    assert document['path']['wsl_system_tail'] == ('/opt/x',)
    assert document['services']['s'] == {'starter': ('A',), 'own': ('B',), 'why': {}}
    assert document['surfaces']['claude']['env'] == {'X': {'status': 'session'}}


def test_a_missing_file_is_an_inventory_error(tmp_path):
    with pytest.raises(native_surface.InventoryError):
        native_surface._load(tmp_path / 'absent.toml')
