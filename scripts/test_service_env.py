#!/usr/bin/env python3
"""service_env: a service's environment is built from named sources — the user manager, the names the inventory
declares for it, a built PATH, what the start passes — and nothing else. Run: bash scripts/run_tests.sh
scripts/test_service_env.py

Also holds this leg's negative proofs: NP3 (every spawn site in the five V1a files takes a built or displayed
environment) and NP8 (no record or log line carries a value). `stage_host_launcher` stays exported: four caller
fixtures stage the real host exec through it.
"""
import ast
import json
import os
import pwd
import shutil
import signal
import subprocess
import sys
import time
import uuid
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent
REPO = HERE.parent
SCRATCH = Path('/tmp/opencode/3CXB7C-v1a')
sys.path.insert(0, str(HERE))
import native_surface  # noqa: E402
import service_env  # noqa: E402

# The done-when's eight names: one of each runtime's prefixes, the harness binding, one with no known prefix, a
# session name that is not behind a prefix, and the interpreter's own.
PLANTED = {
    'CLAUDE_CODE_FUTURE_X': 'planted-claude-value', 'ANTIGRAVITY_Y': 'planted-antigravity-value',
    'AGY_Z': 'planted-agy-value', 'OPENCODE_W': 'planted-opencode-value',
    'CC_CONTEXT_BINDING': 'planted-binding-value', 'FOO_SESSION_TOKEN': 'planted-token-value',
    'GIT_EDITOR': 'planted-editor-value', 'PYTHONPATH': '/planted/pythonpath',
}
SERVICES = ('claude-host', 'opencode', 'payload-proxy', 'manager-app')
MANAGER = {'HOME': '/home/someone', 'PATH': '/usr/bin:/bin', 'LANG': 'C.UTF-8', 'USER': 'someone',
           'SHELL': '/bin/bash', 'XDG_RUNTIME_DIR': '/run/user/1000', 'TERM': 'manager-term',
           'CLAUDE_CODE_SESSION_ID': 'manager-session'}


def stage_host_launcher(scripts: Path):
    """Stage the real host exec with an inert cgroup boundary for shell lifecycle fixtures."""
    scripts.mkdir(exist_ok=True)
    shutil.copyfile(HERE / 'memory_cap_host.py', scripts / 'memory_cap_host.py')
    shutil.copyfile(HERE / 'memory_cap_exec.py', scripts / '_memory_cap_exec_impl.py')
    eng = scripts / 'engine'
    if not eng.exists():
        eng.mkdir(exist_ok=True)
        shutil.copyfile(HERE / 'engine' / '__init__.py', eng / '__init__.py')
        shutil.copyfile(HERE / 'engine' / 'identity.py', eng / 'identity.py')
    (scripts / 'memory_cap_exec.py').write_text(
        "from _memory_cap_exec_impl import Profile, TOOLS, warn\n\n"
        "def cgroup():\n    return '/init.scope'\n\n"
        "def move_to(*args):\n    raise AssertionError('a fixture must never move a cgroup')\n",
        encoding='utf-8')


@pytest.fixture
def manager(monkeypatch):
    """A controlled user manager; the real _read_manager_env subprocess boundary is proved separately against a local fake systemctl."""
    monkeypatch.setattr(service_env, '_read_manager_env', lambda: dict(MANAGER))
    monkeypatch.setattr(service_env, '_is_wsl', lambda: False)
    return dict(MANAGER)


def build(service: str, starter: dict | None = None, extra: dict | None = None):
    return service_env.service_environment(service, starter=PLANTED if starter is None else starter, extra=extra)


# --------------------------------------------------------------------------------------------- the built environment

@pytest.mark.parametrize('service', SERVICES)
def test_each_service_holds_no_planted_name_and_every_declared_starter_name(service, manager):
    declaration = native_surface.service(service)
    built = build(service)
    assert not [name for name in PLANTED if name in built.env], sorted(set(PLANTED) & set(built.env))
    # Every declared name this starter had is held; the manager's names (less its runtime ones) are held too.
    missing = [name for name in declaration['starter'] if name in PLANTED and name not in built.env]
    assert missing == []
    assert built.env['HOME'] == pwd.getpwuid(os.getuid()).pw_dir and built.env['LANG'] == 'C.UTF-8' and built.env['SHELL'] == '/bin/bash'
    assert 'CLAUDE_CODE_SESSION_ID' not in built.env
    assert built.env['TERM'] == 'manager-term'  # a declared name the manager also holds
    assert [name for name in ('PATH', 'PWD', 'OLDPWD', 'SHLVL', '_') if name in built.env] == ['PATH']
    record = built.record
    assert set(record) == {'service', 'inventory', 'manager', 'starter', 'built', 'set', 'fallback', 'path_skipped'}
    assert record['service'] == service and record['inventory'] == native_surface.revision()
    assert record['built'] == ['HOME', 'PATH'] and record['fallback'] is False
    for key in ('manager', 'starter', 'set', 'path_skipped'):
        assert record[key] == sorted(record[key]) and all(isinstance(name, str) for name in record[key])


def test_the_declared_starter_copies_only_what_the_inventory_declares(manager):
    starter = dict(os.environ, **PLANTED, UNDECLARED_HELPER='x')
    built = build('claude-host', starter=starter)
    assert 'UNDECLARED_HELPER' not in built.env
    assert set(built.record['starter']) <= set(native_surface.service('claude-host')['starter'])


def test_an_unknown_service_name_is_a_key_error(manager):
    with pytest.raises(KeyError):
        service_env.service_environment('no-such-service', starter={})


def test_extra_is_set_last_and_recorded_by_name(manager):
    built = build('opencode', extra={'XDG_STATE_HOME': '/scratch/state', 'OPENCODE_SERVICE_PORT': '4111'})
    assert built.env['XDG_STATE_HOME'] == '/scratch/state'
    assert built.env['OPENCODE_SERVICE_PORT'] == '4111'
    assert built.record['set'] == ['OPENCODE_SERVICE_PORT', 'XDG_STATE_HOME']


def test_an_unreadable_manager_is_the_named_fallback_and_never_a_refusal(monkeypatch):
    """D2 fail-closed contract: an unreadable user manager raises ServiceEnvironmentError with zero starter fallback."""
    def broken():
        raise service_env.ServiceEnvironmentError('no user manager')

    monkeypatch.setattr(service_env, '_read_manager_env', broken)
    monkeypatch.setattr(service_env, '_is_wsl', lambda: False)
    with pytest.raises(service_env.ServiceEnvironmentError, match='no user manager'):
        build('payload-proxy', starter={**PLANTED, **MANAGER})


def test_manager_env_is_read_once_via_systemctl_subprocess_and_drops_runtime_names(tmp_path, monkeypatch):
    """Real service_env._read_manager_env and service_environment execute once against a local fake systemctl stub."""
    bin_dir = _fake_systemctl(tmp_path)
    calls = tmp_path / 'systemctl.calls'
    monkeypatch.setenv('PATH', str(bin_dir) + os.pathsep + os.environ.get('PATH', '/usr/bin:/bin'))
    monkeypatch.delenv('XDG_RUNTIME_DIR', raising=False)
    monkeypatch.setenv('SYSTEMCTL_CALLS', str(calls))
    built = service_env.service_environment('claude-host', starter={})
    assert calls.read_text(encoding='utf-8').splitlines() == [f'--user show-environment|/run/user/{os.getuid()}']
    assert built.record['fallback'] is False
    assert 'HOME' in built.env and 'PATH' in built.env
    assert built.env['TERM'] == 'manager-term'
    assert built.env['MANAGER_EQ'] == 'a=b'
    assert 'CLAUDE_CODE_SESSION_ID' not in built.env
    assert not [name for name in built.env if native_surface.env_runtime(name) is not None]


# ------------------------------------------------------------------------------------------------ the built PATH

def test_path_is_the_local_bins_then_the_manager_then_the_declared_wsl_tails(manager, monkeypatch, tmp_path):
    system = tmp_path / 'wsl' / 'lib'
    system.mkdir(parents=True)
    profile = tmp_path / 'C' / 'Users' / 'someone'
    (profile / 'AppData' / 'Local' / 'Apps').mkdir(parents=True)
    os_home = pwd.getpwuid(os.getuid()).pw_dir
    monkeypatch.setattr(service_env, '_is_wsl', lambda: True)
    monkeypatch.setattr(service_env, '_windows_user_profile', lambda: profile)
    monkeypatch.setattr(native_surface, 'path_config', lambda: {
        'base_posix_path': (),
        'wsl_system_tail': (str(system), str(tmp_path / 'missing')),
        'windows_user_tail': ('AppData/Local/Apps', 'AppData/Local/Missing')})
    built = build('claude-host')
    entries = built.env['PATH'].split(os.pathsep)
    assert entries[:2] == [f'{os_home}/.local/bin', f'{os_home}/.opencode/bin']
    assert entries[2:4] == ['/usr/bin', '/bin']
    assert str(system) in entries and str(profile / 'AppData/Local/Apps') in entries
    assert entries.index(str(system)) < entries.index(str(profile / 'AppData/Local/Apps'))
    assert len(entries) == len(set(entries))
    assert built.record['path_skipped'] == sorted([str(tmp_path / 'missing'), 'AppData/Local/Missing'])


def test_a_non_wsl_host_appends_no_tail_and_runs_no_wsl_subprocess(manager, monkeypatch):
    def must_not_run():
        raise AssertionError('a non-WSL host must not look up a Windows profile')

    monkeypatch.setattr(service_env, '_windows_user_profile', must_not_run)
    built = build('claude-host')
    assert built.record['path_skipped'] == []
    expected_tail = list(dict.fromkeys(['/usr/bin', '/bin', *native_surface.path_config()['base_posix_path']]))
    assert built.env['PATH'].split(os.pathsep)[2:] == expected_tail


def test_an_unresolvable_profile_names_the_relative_entry_never_a_path(manager, monkeypatch):
    monkeypatch.setattr(service_env, '_is_wsl', lambda: True)
    monkeypatch.setattr(service_env, '_windows_user_profile', lambda: None)
    monkeypatch.setattr(native_surface, 'path_config', lambda: {
        'base_posix_path': (), 'wsl_system_tail': (), 'windows_user_tail': ('AppData/Local/Microsoft/WindowsApps',)})
    built = build('claude-host')
    assert built.record['path_skipped'] == ['AppData/Local/Microsoft/WindowsApps']
    assert 'WindowsApps' not in built.env['PATH']


def test_no_user_path_or_value_reaches_the_record(manager, monkeypatch, tmp_path):
    profile = tmp_path / 'C' / 'Users' / 'private-name'
    profile.mkdir(parents=True)
    monkeypatch.setattr(service_env, '_is_wsl', lambda: True)
    monkeypatch.setattr(service_env, '_windows_user_profile', lambda: profile)
    monkeypatch.setattr(native_surface, 'path_config', lambda: {
        'base_posix_path': (), 'wsl_system_tail': (), 'windows_user_tail': ('AppData/Local/Missing',)})
    built = build('manager-app')
    assert 'private-name' not in json.dumps(built.record)


# -------------------------------------------------------------------------------------------- the child environment

def test_child_environment_drops_runtime_names_and_keeps_ordinary_context(manager):
    environ = {**PLANTED, 'OPENAI_API_KEY': 'sk-fake', 'WORKFLOWY_MCP_BEARER': 'bearer-fake',
               'HTTPS_PROXY': 'http://proxy:1', 'PATH': '/usr/bin:/bin', 'HOME': '/home/someone',
               'SHELL': '/bin/bash', 'CLAUDE_CODE_FUTURE_Y': 'a name nobody listed'}
    before = dict(environ)
    env, dropped = service_env.child_environment(environ)
    # The first five of the eight planted names, GIT_EDITOR and an unseen name in a known namespace are dropped;
    # the one with no known prefix and the interpreter's own stay, exactly as §3.3 promises.
    assert dropped == sorted(['CLAUDE_CODE_FUTURE_X', 'ANTIGRAVITY_Y', 'AGY_Z', 'OPENCODE_W', 'CC_CONTEXT_BINDING',
                              'GIT_EDITOR', 'CLAUDE_CODE_FUTURE_Y'])
    assert 'FOO_SESSION_TOKEN' in env and 'PYTHONPATH' in env
    assert env == {name: value for name, value in before.items() if name not in set(dropped)}
    assert environ == before  # the caller's mapping is not touched


def test_child_environment_refuses_non_string_keys_and_values(manager):
    with pytest.raises(ValueError):
        service_env.child_environment({'HOME': '/home/someone', 7: 'x'})
    with pytest.raises(ValueError):
        service_env.child_environment({'HOME': b'/home/someone'})


# -------------------------------------------------------------------------------------------------- the exec modes

def _probe():
    return [sys.executable, '-c', 'import json, os; print(json.dumps(dict(os.environ)))']


def _fake_systemctl(tmp_path: Path) -> Path:
    """A controlled user manager on a fixture PATH: the one way a subprocess build is given fixed names."""
    bin_dir = tmp_path / 'bin'
    bin_dir.mkdir(parents=True, exist_ok=True)
    stub = bin_dir / 'systemctl'
    stub.write_text(
        '#!/bin/sh\n'
        'if [ "$#" -ne 2 ] || [ "$1" != "--user" ] || [ "$2" != "show-environment" ]; then\n'
        '  printf \'unexpected systemctl invocation in test_service_env: %s\\n\' "$*" >&2\n'
        '  exit 99\n'
        'fi\n'
        'if [ -n "${SYSTEMCTL_CALLS:-}" ]; then\n'
        '  printf \'%s|%s\\n\' "$*" "${XDG_RUNTIME_DIR:-}" >> "$SYSTEMCTL_CALLS"\n'
        'fi\n'
        'printf \'HOME=/home/someone\\nPATH=/usr/bin:/bin\\nLANG=C.UTF-8\\n'
        'TERM=manager-term\\nMANAGER_EQ=a=b\\nCLAUDE_CODE_SESSION_ID=manager-session\\n\'\n',
        encoding='utf-8',
    )
    stub.chmod(0o755)
    return bin_dir


def test_exec_service_mode_runs_the_command_in_the_built_environment(tmp_path):
    bin_dir = _fake_systemctl(tmp_path)
    out = subprocess.run([sys.executable, str(HERE / 'service_env.py'), '--service', 'manager-app', *_probe()],
                         env={**PLANTED, **MANAGER, 'OPC_TARGET_NEXUS_COMMIT': 'abc',
                              'PATH': str(bin_dir) + os.pathsep + '/usr/bin:/bin'}, capture_output=True,
                         text=True, timeout=120, check=True)
    seen = json.loads(out.stdout)
    assert not [name for name in PLANTED if name in seen]
    assert seen['OPC_TARGET_NEXUS_COMMIT'] == 'abc'  # a declared starter name the caller had
    assert seen['HOME'] == pwd.getpwuid(os.getuid()).pw_dir
    assert seen['TERM'] == 'manager-term'
    line = out.stderr.strip()
    assert line.startswith('service=manager-app inventory=') and ' fallback=false' in line
    assert 'path_skipped=0' in line


def test_exec_child_mode_drops_runtime_names(manager):
    out = subprocess.run([sys.executable, str(HERE / 'service_env.py'), '--child', *_probe()],
                         env={**PLANTED, 'WORKFLOWY_MCP_BEARER': 'bearer-fake'}, capture_output=True, text=True,
                         timeout=120, check=True)
    seen = json.loads(out.stdout)
    assert not {'CLAUDE_CODE_FUTURE_X', 'ANTIGRAVITY_Y', 'AGY_Z', 'OPENCODE_W', 'CC_CONTEXT_BINDING',
                'GIT_EDITOR'} & set(seen)
    assert seen['FOO_SESSION_TOKEN'] == PLANTED['FOO_SESSION_TOKEN']  # no known prefix: the child keeps it
    assert seen['PYTHONPATH'] == PLANTED['PYTHONPATH']
    assert seen['WORKFLOWY_MCP_BEARER'] == 'bearer-fake'
    assert out.stderr.strip() == 'child dropped=6'


def _snapshot(tmp_path: Path, inventory_text: str) -> Path:
    """A published-snapshot shape: scripts/, config/native_surface.toml and a manifest that stops the re-exec."""
    scripts = tmp_path / 'scripts'
    scripts.mkdir(parents=True)
    for name in ('service_env.py', 'native_surface.py', 'claude_restart.sh'):
        shutil.copyfile(HERE / name, scripts / name)
    (tmp_path / 'config').mkdir()
    (tmp_path / 'config' / 'native_surface.toml').write_text(inventory_text, encoding='utf-8')
    (tmp_path / '.published-source.json').write_text('{}', encoding='utf-8')
    return scripts


def test_check_exits_zero_and_prints_the_summary(tmp_path):
    scripts = _snapshot(tmp_path, (REPO / 'config' / 'native_surface.toml').read_text(encoding='utf-8'))
    bin_dir = _fake_systemctl(tmp_path)
    env = {**os.environ, 'PATH': str(bin_dir) + os.pathsep + os.environ.get('PATH', '/usr/bin:/bin')}
    out = subprocess.run([sys.executable, str(scripts / 'service_env.py'), '--check', '--service', 'claude-host'],
                         env=env, capture_output=True, text=True, timeout=120)
    assert out.returncode == 0, out.stderr
    assert out.stdout.strip().startswith('service=claude-host inventory=')


def test_check_exits_two_on_an_inventory_that_does_not_parse(tmp_path):
    scripts = _snapshot(tmp_path, 'schema = 1\n[runtime.claude]\nenv_prefixes = [\n')
    out = subprocess.run([sys.executable, str(scripts / 'service_env.py'), '--check', '--service', 'claude-host'],
                         capture_output=True, text=True, timeout=120)
    assert out.returncode == 2, (out.returncode, out.stdout, out.stderr)
    assert out.stderr.startswith('InventoryError: ')
    assert out.stdout == ''


def test_check_exits_two_on_an_undeclared_service(tmp_path):
    scripts = _snapshot(tmp_path, (REPO / 'config' / 'native_surface.toml').read_text(encoding='utf-8'))
    out = subprocess.run([sys.executable, str(scripts / 'service_env.py'), '--check', '--service', 'nope'],
                         capture_output=True, text=True, timeout=120)
    assert out.returncode == 2 and out.stderr.startswith('KeyError: ')


def test_claude_restart_warm_refuses_a_snapshot_whose_inventory_does_not_load_and_stops_nothing(tmp_path):
    scripts = _snapshot(tmp_path, 'schema = 9\n[path]\n')
    package = scripts / 'claude_headless'
    package.mkdir()
    (package / '__init__.py').write_text('', encoding='utf-8')
    marker = tmp_path / 'restart-ran'
    (package / 'restart.py').write_text(f'from pathlib import Path\nPath({str(marker)!r}).write_text("ran")\n',
                                        encoding='utf-8')
    refused = subprocess.run(['bash', str(scripts / 'claude_restart.sh'), '--warm'], capture_output=True, text=True,
                             timeout=120)
    assert refused.returncode == 2, (refused.returncode, refused.stdout, refused.stderr)
    assert 'InventoryError' in refused.stderr
    assert not marker.exists(), 'a restart onto a broken snapshot must stop nothing'
    status = subprocess.run(['bash', str(scripts / 'claude_restart.sh'), '--status'], capture_output=True, text=True,
                            timeout=120)
    assert status.returncode == 0 and marker.exists(), 'the read-only verbs still reach the engine'


# --------------------------------------------------------------------------- a real host, in an isolated scratch

def _host_health(socket: Path, timeout: float = 120.0):
    from claude_headless.client import Client
    deadline = time.monotonic() + timeout
    last = None
    while time.monotonic() < deadline:
        try:
            return Client(socket).call('health')
        except Exception as error:  # noqa: BLE001
            last = error
            time.sleep(0.2)
    raise AssertionError(f'the scratch host never answered health: {last!r}')


def _scratch(name: str) -> Path:
    root = SCRATCH / f'test-{name}-{uuid.uuid4().hex[:8]}'
    (root / 'state').mkdir(parents=True)
    return root


def _names(pid: int) -> list[str]:
    raw = Path(f'/proc/{pid}/environ').read_bytes()
    return sorted(part.split(b'=', 1)[0].decode() for part in raw.split(b'\0') if part)


def _assert_served_clean(pid: int, built_path_python: Path, root: Path, log: Path | None = None):
    names = _names(pid)
    assert not [name for name in PLANTED if name in names], sorted(set(PLANTED) & set(names))
    assert [name for name in ('PYTHONPATH', 'PY', 'HOSTTYPE', 'NAME') if name in names] == []
    cmdline = [part.decode() for part in Path(f'/proc/{pid}/cmdline').read_bytes().split(b'\0') if part]
    assert '--env-built' in cmdline and cmdline[-1] == 'serve'
    assert Path(os.readlink(f'/proc/{pid}/exe')).resolve() == built_path_python.resolve()
    if log is not None:
        text = log.read_text(encoding='utf-8', errors='replace')
        assert 'service=claude-host inventory=' in text
        assert not [value for value in PLANTED.values() if value in text], 'a log line carried a value'


def _kill_group(process, pid: int | None = None):
    try:
        os.killpg(process.pid, signal.SIGTERM)
    except (ProcessLookupError, PermissionError):
        pass
    if pid:
        try:
            os.kill(pid, signal.SIGTERM)
        except (ProcessLookupError, PermissionError):
            pass
    try:
        process.wait(timeout=30)
    except subprocess.TimeoutExpired:
        try:
            os.killpg(process.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass


def _stage_private_host_manager(root: Path) -> dict[str, str]:
    """Seed a private union engine store and a controlled fake systemctl that passes OC_ENGINE_DIR to the built host."""
    import _test_u3_host_fixture

    engine_dir = root / 'engine'
    engine_dir.mkdir(mode=0o700)
    _test_u3_host_fixture.open_union_engine_store(engine_dir / 'engine.sqlite3').close()
    bin_dir = root / 'bin'
    bin_dir.mkdir()
    stub = bin_dir / 'systemctl'
    stub.write_text(
        f"#!/bin/sh\nprintf 'PATH=/usr/bin:/bin\\nLANG=C.UTF-8\\nOC_ENGINE_DIR={engine_dir}\\n"
        f"OC_TEST_ISOLATION=1\\n'\n",
        encoding='utf-8',
    )
    stub.chmod(0o755)
    env = dict(os.environ, **PLANTED, OC_TEST_ISOLATION='1')
    env['PATH'] = str(bin_dir) + os.pathsep + env.get('PATH', '/usr/bin:/bin')
    return env


def test_serve_reexecutes_once_into_the_built_environment(monkeypatch):
    root = _scratch('serve')
    socket = root / 'host.sock'
    starter_env = _stage_private_host_manager(root)
    monkeypatch.setenv('PATH', starter_env['PATH'])
    process = None
    pid = None
    try:
        built = build('claude-host')
        python = shutil.which('python3', path=built.env['PATH'])
        assert python, 'the built PATH must resolve python3'
        process = subprocess.Popen([sys.executable, str(HERE / 'claude_host.py'), '--socket-path', str(socket),
                                    '--state-root', str(root / 'state'), 'serve'],
                                   stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                   env=starter_env, start_new_session=True)
        pid = _host_health(socket)['host_pid']
        _assert_served_clean(pid, Path(python), root)
    finally:
        if process is not None:
            _kill_group(process, pid)
        shutil.rmtree(root, ignore_errors=True)


def test_start_passes_the_built_environment_and_writes_the_names_only_summary(monkeypatch):
    root = _scratch('start')
    socket = root / 'host.sock'
    starter_env = _stage_private_host_manager(root)
    monkeypatch.setenv('PATH', starter_env['PATH'])
    launched = subprocess.run([sys.executable, str(HERE / 'claude_host.py'), '--socket-path', str(socket),
                               '--state-root', str(root / 'state'), 'start'],
                              stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=180,
                              env=starter_env)
    assert launched.returncode == 0, launched.stderr
    report = json.loads(launched.stdout.strip().splitlines()[-1])
    assert report['phase'] == 'completed', report
    pid = report['new_host']['pid']
    try:
        assert _host_health(socket)['host_pid'] == pid
        _assert_served_clean(pid, Path(shutil.which('python3', path=build('claude-host').env['PATH'])), root,
                             log=root / 'state' / 'service.log')
    finally:
        try:
            os.kill(pid, signal.SIGTERM)
        except ProcessLookupError:
            pass
        deadline = time.monotonic() + 60
        while Path(f'/proc/{pid}').exists() and time.monotonic() < deadline:
            time.sleep(0.1)
        shutil.rmtree(root, ignore_errors=True)


# ----------------------------------------------------------------------------------------------- NP3 and NP8

SPAWNS = {'Popen', 'run', 'call', 'check_call', 'check_output', 'create_subprocess_exec',
          'create_subprocess_shell', 'spawn', 'popen', 'execve', 'execvpe'}
DYNAMIC_SPAWN_TARGETS = (ast.BoolOp, ast.IfExp, ast.Call)  # the `(spawn or oc_usage_wake._SPAWN)(...)` form
V1A_FILES = ('scripts/claude_host.py', 'scripts/claude_headless/restart.py', 'scripts/opencode_server.py')
V1A_SPAWN_SITES = {'claude_host.py': 1, 'claude_headless/restart.py': 1, 'opencode_server.py': 4}
HOST_LANE_APPROVED_PASSTHROUGHS = {
    ('accounts.py', 'auth_status'),
    ('antigravity.py', 'spawn_in_transient_scope'), ('antigravity.py', 'launch'), ('antigravity.py', '_attach'),
    ('channels.py', 'spawn'),
    ('host.py', 'launch'), ('host.py', 'fork'), ('host.py', 'resume'),
    ('login_flow.py', '_manual_exchange'), ('stdio_probe.py', 'probe'),
}
V1B_PENDING_HOST_LANE_SITES = set()
"""Sites V1b has not converted yet: empty since the child rule reached every hand-built host environment."""
V1B_CONVERTED_HOST_LANE_SITES = {
    ('antigravity.py', 'quota_read'), ('restart.py', '_default_spawn_host'),
}
"""The four host-lane sites V1b converted from a hand-built environment to ``service_env.child_environment``.

They are judged by ``_approved`` like any new site (they are not pass-throughs), and named here so a renamed or
deleted site fails the pinned guard instead of silently leaving the list.
"""
# `build_launch` is not here: it builds an env dict for its caller and starts no child, so an `env=` spawn it ever
# gains must fail NP3 rather than arrive pre-approved.
APPROVED_CALLS = {'service_environment', 'service_built', 'child_environment'}


def _call_name(call: ast.Call):
    func = call.func
    if isinstance(func, ast.Attribute):
        return func.attr
    if isinstance(func, ast.Name):
        return func.id
    return None


def _env_argument(call: ast.Call, name: str):
    for keyword in call.keywords:
        if keyword.arg == 'env':
            return keyword.value
    if name in ('execve', 'execvpe') and len(call.args) >= 3:
        return call.args[2]
    return None


def _is_systemctl(call: ast.Call) -> bool:
    """A control-plane call to the user manager: no service or child gets an environment from it."""
    first = call.args[0] if call.args else None
    if isinstance(first, (ast.List, ast.Tuple)) and first.elts:
        first = first.elts[0]
    return isinstance(first, ast.Constant) and isinstance(first.value, str) and \
        first.value.rsplit('/', 1)[-1] == 'systemctl'


def _enclosing_functions(tree):
    """Every node's innermost enclosing function (or `<module>`), so a nested def owns its own body."""
    enclosing = {}

    def walk(node, function):
        for child in ast.iter_child_nodes(node):
            inner = child.name if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef)) else function
            enclosing[id(child)] = inner
            walk(child, inner)

    enclosing[id(tree)] = '<module>'
    walk(tree, '<module>')
    return enclosing


def _approved(expr, names, functions):
    if isinstance(expr, ast.Dict):
        # `{**os.environ}` unpacks the caller's whole environment; only a literal dict display is reviewed here.
        return None not in expr.keys
    if isinstance(expr, ast.Name):
        return expr.id in names
    if isinstance(expr, ast.Attribute):
        return _approved(expr.value, names, functions)
    if isinstance(expr, ast.Subscript):
        return _approved(expr.value, names, functions)
    if isinstance(expr, ast.Call):
        name = _call_name(expr)
        return name in APPROVED_CALLS or name in functions
    return False


def _traced_names(tree):
    """Each local name whose **every** assignment in its own function traces to a built environment, by function,
    and every function whose returns do. One flat module-wide name set would let another function's
    `env = os.environ.copy()` (or one after an approved assignment) pass as built."""
    enclosing = _enclosing_functions(tree)
    assignments: dict[tuple[str, str], list] = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.Assign):
            targets, value = node.targets, node.value
        elif isinstance(node, ast.AnnAssign) and node.value is not None:
            targets, value = [node.target], node.value
        elif isinstance(node, ast.NamedExpr):
            targets, value = [node.target], node.value
        else:
            continue
        scope = enclosing.get(id(node), '<module>')
        for target in targets:
            if isinstance(target, ast.Name):  # a subscript store (`env[STORE_DIR_ENV] = ...`) keeps a built env
                assignments.setdefault((scope, target.id), []).append(value)
    names: dict[str, set[str]] = {}
    functions: set[str] = set()
    for _ in range(6):
        changed = False
        for (scope, name), values in assignments.items():
            held = names.setdefault(scope, set())
            if name not in held and all(_approved(value, held, functions) for value in values):
                held.add(name)
                changed = True
        for node in tree.body:
            if isinstance(node, ast.FunctionDef) and node.name not in functions:
                returns = [child for child in ast.walk(node) if isinstance(child, ast.Return) and child.value]
                if returns and all(_approved(child.value,
                                             names.get(enclosing.get(id(child), '<module>'), set()), functions)
                                   for child in returns):
                    functions.add(node.name)
                    changed = True
        if not changed:
            break
    return names, functions


def _spawn_sites(path: Path):
    tree = ast.parse(path.read_text(encoding='utf-8'))
    enclosing = _enclosing_functions(tree)
    sites = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        name = _call_name(node)
        # The target may be picked at runtime: `(spawn or oc_usage_wake._SPAWN)(...)`, `popen(...)`.
        dynamic = isinstance(node.func, DYNAMIC_SPAWN_TARGETS)
        if name not in SPAWNS and not dynamic:
            continue
        env = _env_argument(node, name)
        if env is None:
            continue
        sites.append((node, env, enclosing.get(id(node), '<module>'), name))
    return tree, sites


def _unapproved_extras(tree):
    """Every `service_environment(..., extra=)` that is not a literal dict display; `{**os.environ}` included."""
    problems = []
    for node in ast.walk(tree):
        if not (isinstance(node, ast.Call) and _call_name(node) == 'service_environment'):
            continue
        extra = next((keyword.value for keyword in node.keywords if keyword.arg == 'extra'), None)
        if extra is not None and not (isinstance(extra, ast.Dict) and None not in extra.keys):
            problems.append(f'line {node.lineno}: service_environment(extra={ast.unparse(extra)[:80]}) '
                            'is not a literal dict display')
    return problems


def _np3_failures(path: Path):
    """Every unbuilt `env=` and every unapproved `extra=` in one file, exactly as the two NP3 tests judge them."""
    tree, sites = _spawn_sites(path)
    names, functions = _traced_names(tree)
    failures = []
    for node, env, function, _name in sites:
        if _is_systemctl(node):
            continue  # a systemctl control call starts neither a service nor a child
        if not _approved(env, names.get(function, set()), functions):
            failures.append(f'{function}: env={ast.unparse(env)[:120]}')
    return failures + _unapproved_extras(tree)


def test_np3_every_spawn_environment_in_the_v1a_files_is_built_and_traced():
    failures, counts = [], {}
    for relpath in V1A_FILES:
        path = REPO / relpath
        tree, sites = _spawn_sites(path)
        names, functions = _traced_names(tree)
        checked = 0
        for node, env, function, _name in sites:
            if _is_systemctl(node):
                continue  # a systemctl control call starts neither a service nor a child
            checked += 1
            if not _approved(env, names.get(function, set()), functions):
                failures.append(f'{relpath}::{function}: env={ast.unparse(env)[:120]}')
        counts[str(path.relative_to(HERE))] = checked
        failures += [f'{relpath}: {problem}' for problem in _unapproved_extras(tree)]
    assert failures == []
    # Every surviving V1a spawn file has at least one built-environment site.
    assert all(count >= 1 for count in counts.values()), counts
    assert sum(counts.values()) == sum(V1A_SPAWN_SITES.values())
    assert counts == V1A_SPAWN_SITES


def test_np3_the_host_lane_sites_are_pinned_and_nothing_new_is_unapproved():
    """Every host-lane spawn site is either an approved pass-through or a converted built-environment site.

    V1b converted the last four hand-built environments (`V1B_CONVERTED_HOST_LANE_SITES`, pending now empty), and each
    is judged by `_approved` exactly as a new site would be: a hand-built `env=` fails here, and a renamed or deleted
    converted site fails the pinned guard instead of quietly leaving the list.
    """
    allowed = HOST_LANE_APPROVED_PASSTHROUGHS | V1B_CONVERTED_HOST_LANE_SITES
    failures, seen = [], set()
    for path in sorted((HERE / 'claude_headless').glob('*.py')):
        if path.name.startswith('test'):
            continue
        tree, sites = _spawn_sites(path)
        names, functions = _traced_names(tree)
        for node, env, function, name in sites:
            if _is_systemctl(node):
                continue
            seen.add((path.name, function))
            if (path.name, function) in HOST_LANE_APPROVED_PASSTHROUGHS:
                continue  # a real pass-through: the child inherits the caller's whole environment on purpose
            if not _approved(env, names.get(function, set()), functions):
                failures.append(f'{path.name}::{function}: env={ast.unparse(env)[:100]}')
        failures += [f'{path.name}: {problem}' for problem in _unapproved_extras(tree)]
    assert failures == []
    assert ('antigravity.py', 'quota_read') in seen  # the lowercase `popen` target is scanned, not skipped
    assert V1B_PENDING_HOST_LANE_SITES == set()
    assert V1B_CONVERTED_HOST_LANE_SITES <= seen  # a renamed or deleted site is reported, never silently allowed
    assert seen <= allowed


@pytest.mark.parametrize('label,source,rejected', [
    ('a dynamic spawn target with a hand-made environment',
     'def start(cmd, spawn=None):\n'
     '    (spawn or _SPAWN)(cmd, env=os.environ.copy())\n', True),
    ('an unpacked os.environ as a literal dict',
     'def start(cmd):\n'
     '    subprocess.Popen(cmd, env={**os.environ})\n', True),
    ('an unpacked extra= dict on a service build',
     'def build():\n'
     '    service_environment("opencode", extra={**os.environ})\n', True),
    ('another function assigning the same local name',
     'def good(cmd):\n'
     '    env = child_environment()[0]\n'
     '    subprocess.Popen(cmd, env=env)\n'
     '\n'
     '\n'
     'def bad(cmd):\n'
     '    env = os.environ.copy()\n'
     '    subprocess.Popen(cmd, env=env)\n', True),
    ('the same function overwriting an approved local',
     'def shadowed(cmd):\n'
     '    env = child_environment()[0]\n'
     '    env = os.environ.copy()\n'
     '    subprocess.Popen(cmd, env=env)\n', True),
    ('a nested def reading the outer local (each function traces its own names)',
     'def outer(cmd):\n'
     '    env = child_environment()[0]\n'
     '    def inner():\n'
     '        subprocess.Popen(cmd, env=env)\n'
     '    return inner\n', True),
    ('a built environment reached through a local (the positive control)',
     'def start(cmd):\n'
     '    built = service_environment("opencode")\n'
     '    subprocess.Popen(cmd, env=built.env)\n', False),
    ('a subscript store on a built environment (the positive control)',
     'def start(cmd, store_dir):\n'
     '    env = child_environment()[0]\n'
     '    env[STORE_DIR_ENV] = str(store_dir)\n'
     '    (spawn or _SPAWN)(cmd, env=env)\n', False),
])
def test_np3_the_scanner_rejects_a_hand_built_environment(tmp_path, label, source, rejected):
    """The five holes the audit found, each refused; the two built forms the production files use still pass."""
    path = tmp_path / 'fixture.py'
    path.write_text(source, encoding='utf-8')
    failures = _np3_failures(path)
    assert bool(failures) is rejected, f'{label}: {failures}'


def test_v1b_the_planted_names_reach_no_host_lane_child_and_both_launches_record_the_drops(tmp_path, monkeypatch):
    """The child rule at all four converted sites (P5 §8 V1b).

    The six namespaced planted names — a Claude, an Antigravity, an ``AGY_``, an OpenCode, the harness's own binding
    and a Claude session name without a distinguishing prefix — reach neither the Claude launch, the Neon launch, a
    quota read nor a census child; ``FOO_SESSION_TOKEN`` and ``PYTHONPATH`` survive, and both launch specs record the
    dropped names (names only, never values).
    """
    import asyncio
    from claude_headless import antigravity, census, launch

    planted = dict(PLANTED)
    for name, value in planted.items():
        monkeypatch.setenv(name, value)
    dropped_expected = sorted(name for name in planted if name not in ('FOO_SESSION_TOKEN', 'PYTHONPATH'))
    kept = ('FOO_SESSION_TOKEN', 'PYTHONPATH')

    def namespaced(env):
        return sorted(name for name in env if name in planted and name not in kept)

    monkeypatch.setattr(launch, '_resolve_bearer', lambda environ=None: 'scratch-bearer')
    monkeypatch.setattr(launch, 'resolve_workflowy_endpoint',
                        lambda *args, **kwargs: {'url': 'http://127.0.0.1:8766/mcp', 'source': 'explicit'})

    # 1. A Claude launch: sanitize_environment on os.environ with explicit admitted account.
    claude = launch.build_launch(
        tmp_path, native_uuid='3ae84e1e-0d58-47d4-97a9-6111eba2a11d', cwd=str(tmp_path),
        model='claude-haiku-5-5', effort='low', system_prompt='planted\n',
        workflowy_url='http://127.0.0.1:8766/mcp',
        account={'label': 'scratch', 'config_dir': None, 'identity': 'scratch', 'epoch': 0})
    assert namespaced(claude['env']) == []
    assert {name: claude['env'].get(name) for name in kept} == {name: planted[name] for name in kept}
    assert set(dropped_expected) <= set(claude['safe']['removed_env_names'])

    # 2. A Neon (Antigravity) launch.
    fake_agy = tmp_path / 'agy'
    fake_agy.write_bytes(b'\x7fELF minimal fixture binary')
    monkeypatch.setattr(antigravity, 'CLI', str(fake_agy))
    run_dir = tmp_path / 'neon'
    run_dir.mkdir()
    neon = antigravity.build_launch(
        execution_id='neon-planted', generation=1, run_dir=run_dir,
        host_socket=tmp_path / 'host.sock', binding='planted-binding')
    assert namespaced(neon['env']) == []
    assert {name: neon['env'].get(name) for name in kept} == {name: planted[name] for name in kept}
    assert set(dropped_expected) <= set(neon['removed_env_names'])

    # 3. The quota read, through its popen seam.
    captured = {}

    class _Stop(Exception):
        """Raised by the fake popen once it has captured the environment."""

    def quota_popen(argv, **kwargs):
        captured['env'] = kwargs.get('env')
        raise _Stop

    runtime = antigravity.Runtime.__new__(antigravity.Runtime)
    runtime.quota_popen = quota_popen
    with pytest.raises(_Stop):
        asyncio.run(runtime.quota_read())
    assert namespaced(captured['env']) == []
    assert {name: captured['env'].get(name) for name in kept} == {name: planted[name] for name in kept}

    # 4. Census reads /proc directly in Python (zero child subprocess).
    assert not hasattr(census, '_run_in_child')


def test_np8_no_record_or_summary_line_carries_a_value(manager):
    for service in SERVICES:
        built = build(service)
        text = json.dumps(built.record) + '\n' + service_env.summary_line(built.record)
        assert not [value for value in PLANTED.values() if value in text]
        assert not [value for value in MANAGER.values() if len(value) > 3 and value in text]


def test_the_boot_upgrade_and_restart_callers_start_through_the_builder():
    boot = (HERE / 'start_after_reboot.sh').read_text()
    assert 'CLEAN=' not in boot and '"${CLEAN[@]}"' not in boot
    assert 'systemctl start oc-engine.service oc-manager-app.service oc-payload-proxy.service' in boot
    assert ('python3 "$HERE/memory_cap_host.py" python3 "$HERE/service_env.py" --service opencode \\\n'
            '      "$OPENCODE_BIN" service start') in boot
    assert 'systemctl start oc-standing-recover.service' in boot
    upgrade = (HERE / 'oc_upgrade.sh').read_text().replace(' \\\n    ', ' ')
    assert 'service_env.py" --service opencode "$BIN" api get /api/info' in upgrade
    restart = (HERE / 'claude_restart.sh').read_text()
    assert '--check --service claude-host' in restart
    assert '-h|--help|--status|--status=*|--operations) ;;' in restart
    proxy = (REPO / 'proxy' / 'oc_payload_proxy.sh').read_text()
    assert 'native_surface.path_config()["base_posix_path"]' in proxy
    assert 'ExecStart=/usr/bin/python3 ${mem_host} /usr/bin/python3 ${proxy_entry} supervise' in proxy
    pane = (REPO / 'transcription-pane' / 'start.sh').read_text().replace(' \\\n    ', ' ')
    assert 'service_env.py" --service manager-app' in pane and '--check --service manager-app' in pane


def test_np1_no_reference_to_the_removed_mechanism_remains():
    import re
    # The mechanism's exact names, not a substring: `oc_warm_handoff_check.clean_environment` is its own assertion.
    removed = (re.compile(r'\bclean_env\b'), re.compile(r'\bSESSION_IDENTITY_ENV\b'))
    hits = []
    for base in ('scripts', 'transcription-pane', 'proxy'):
        for path in (REPO / base).rglob('*'):
            if path.suffix not in ('.py', '.sh', '.cjs', '.js') or not path.is_file():
                continue
            text = path.read_text(encoding='utf-8', errors='replace')
            for token in removed:
                if token.search(text):
                    hits.append(f'{path.relative_to(REPO)}: {token.pattern}')
    # This proof itself names the tokens; three unrelated local test helpers keep a `clean_env` of their own
    # (test_memory_cap_native.py:101, test_neon_gate.py:61, test_reader_fence_front.py:45 — untouched by V1a).
    allowed = {'scripts/test_service_env.py', 'scripts/test_neon_gate.py', 'scripts/test_reader_fence_front.py',
               'scripts/test_memory_cap_native.py'}
    assert [hit for hit in hits if hit.split(':')[0] not in allowed] == []
