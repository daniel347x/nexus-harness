#!/usr/bin/env python3
"""service_env: the OpenCode service and the payload proxy start without the caller's session identity, and with
everything else. Run: bash scripts/run_tests.sh scripts/test_service_env.py
"""
import json
import shutil
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import service_env  # noqa: E402
from claude_headless import launch  # noqa: E402

IDENTITY = {name: f'fake-{name.lower()}' for name in service_env.SESSION_IDENTITY_ENV}
KEPT = {
    'PATH': '/usr/bin:/bin', 'HOME': '/home/someone', 'XDG_STATE_HOME': '/scratch/state', 'XDG_CONFIG_HOME': '/scratch/c',
    'ANTHROPIC_API_KEY': 'sk-fake', 'OPENAI_API_KEY': 'sk-fake', 'OPENROUTER_API_KEY': 'or-fake',
    'WORKFLOWY_MCP_BEARER': 'bearer-fake', 'HTTPS_PROXY': 'http://proxy:1', 'NO_PROXY': 'localhost',
    'UV_PROJECT_ENVIRONMENT': '.venv-wsl', 'OPENCODE_PTY_HANDOFF': '{}', 'OPENCODE_SERVICE_PORT': '4111',
    # Claude Code's settings env and OpenCode's per-shell markers: configuration, not a session's identity.
    'CLAUDE_CODE_MAX_OUTPUT_TOKENS': '128000', 'MCP_TIMEOUT': '3600000', 'AGENT': '1', 'OPENCODE': '1',
}


def stage_host_launcher(scripts: Path):
    """Stage the real host exec with an inert cgroup boundary for shell lifecycle fixtures."""
    scripts.mkdir(exist_ok=True)
    shutil.copyfile(HERE / 'memory_cap_host.py', scripts / 'memory_cap_host.py')
    shutil.copyfile(HERE / 'memory_cap_exec.py', scripts / '_memory_cap_exec_impl.py')
    (scripts / 'memory_cap_exec.py').write_text(
        "from _memory_cap_exec_impl import Profile, TOOLS, warn\n\n"
        "def cgroup():\n    return '/init.scope'\n\n"
        "def move_to(*args):\n    raise AssertionError('a fixture must never move a cgroup')\n",
        encoding='utf-8')


def test_drops_exactly_the_session_identity_and_keeps_everything_else():
    environ = {**IDENTITY, **KEPT}
    env, dropped = service_env.clean_env(environ)
    assert env == KEPT
    assert dropped == list(service_env.SESSION_IDENTITY_ENV)
    assert environ == {**IDENTITY, **KEPT}  # the caller's mapping is not touched
    assert service_env.clean_env(KEPT) == (KEPT, [])


def test_covers_the_claude_hosts_own_list_of_a_sessions_context_and_no_credential():
    """The names the Claude host strips from each child it starts as a calling Claude session's context, and its
    binding of a session to its execution: a name the host adds there must be added here too. The host's other half,
    an OpenCode caller's context, is OpenCode's own to reset (its shells set AGENT, OPENCODE, OPENCODE_TERMINAL and
    their session's id; its client sets OPENCODE_PTY_HANDOFF on every start): only the session id is needed here."""
    host = set(launch._CLAUDE_PARENT_ENV_NAMES) | {n for n in launch._REMOVED_ENV_NAMES if n.startswith('CC_CONTEXT_')}
    assert host <= set(service_env.SESSION_IDENTITY_ENV)
    assert {'AI_AGENT', 'OPENCODE_SESSION_ID'} <= set(service_env.SESSION_IDENTITY_ENV)
    # Each direction drops the other runtime's session id: an OpenCode name here is one the host strips too.
    assert {n for n in service_env.SESSION_IDENTITY_ENV if n.startswith('OPENCODE')} <= set(
        launch._OPENCODE_PARENT_ENV_NAMES)
    assert launch._PARENT_SESSION_ENV_NAMES == launch._CLAUDE_PARENT_ENV_NAMES + launch._OPENCODE_PARENT_ENV_NAMES
    # Credentials and routing the host removes for its own reasons (a Max login) stay for OpenCode's providers.
    assert not [n for n in service_env.SESSION_IDENTITY_ENV
                if n.startswith(('ANTHROPIC_', 'OPENAI_', 'WORKFLOWY_', 'XDG_')) or n in ('PATH', 'HOME')]


def test_the_exec_form_runs_the_command_in_the_clean_environment():
    probe = [sys.executable, '-c', 'import json, os; print(json.dumps(dict(os.environ)))']
    out = subprocess.run([sys.executable, str(HERE / 'service_env.py'), *probe], env={**IDENTITY, **KEPT},
                         capture_output=True, text=True, timeout=30, check=True)
    seen = json.loads(out.stdout)
    assert not set(IDENTITY) & set(seen)
    assert {k: seen.get(k) for k in KEPT} == KEPT


def test_the_boot_and_upgrade_scripts_start_the_service_and_proxy_through_it():
    boot = (HERE / 'start_after_reboot.sh').read_text()
    # The cap places the new host first; service_env still strips identity before the original exec (1ccb798f).
    assert 'CLEAN=(python3 "$HERE/memory_cap_host.py" python3 "$HERE/service_env.py")' in boot
    assert '"${CLEAN[@]}" "$OPENCODE_BIN" service start' in boot
    assert '"${CLEAN[@]}" bash "$HERE/../proxy/oc_payload_proxy.sh" start' in boot
    upgrade = (HERE / 'oc_upgrade.sh').read_text().replace(' \\\n    ', ' ')
    assert ('python3 "$REPO/scripts/memory_cap_host.py" '
            'python3 "$REPO/scripts/service_env.py" "$BIN" api get /api/info') in upgrade
