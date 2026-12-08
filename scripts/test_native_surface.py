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
