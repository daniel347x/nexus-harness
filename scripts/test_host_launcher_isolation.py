"""The Claude host is never a descendant of the worker that launched it, and no binding census can claim it.

A host started from a Claude or Neon worker used to inherit ``CC_CONTEXT_BINDING`` / ``AGY_CONTEXT_BINDING`` in
``/proc/<pid>/environ``. When that worker was collected, its close census matched the host itself and every host
child, raised ``orphan_descendant`` and SIGTERMed the host. These tests pin the fix: the launcher's cleaned
environment, and the kept ``census.by_binding`` scan finding no process of a collected binding.
"""
import os
from pathlib import Path
import signal
import subprocess
import sys
import time

import pytest

from claude_headless import census
from claude_headless.client import Client
from claude_headless.host_start import clean_host_env
import _test_u3_host_fixture
import service_env

SCRIPTS = Path(__file__).resolve().parent
HOST_SCRIPT = SCRIPTS / 'claude_host.py'
CC_BINDING = 'polluted-caller-binding'
AGY_BINDING = 'polluted-agy-binding'


# ---------------------------------------------------------------------------------------------------------
# clean_host_env: the launcher's one environment rule
# ---------------------------------------------------------------------------------------------------------

def test_clean_host_env_strips_every_runtime_name_and_keeps_the_rest():
    # Since V1a the rule is one: every name a runtime's namespace claims goes, and ordinary context stays. An
    # ANTHROPIC_* credential is the Claude runtime's to set at a launch, never the host's to inherit.
    environ = {
        'PATH': '/usr/bin:/bin', 'HOME': '/home/tester', 'ANTHROPIC_API_KEY': 'secret',
        'XDG_RUNTIME_DIR': '/run/user/1000', 'CUSTOM_SETTING': 'kept',
        'CC_CONTEXT_EXECUTION_ID': 'cc-exec', 'CC_CONTEXT_BINDING': 'cc-binding',
        'CC_CONTEXT_HOST_SOCKET': '/tmp/x.sock',
        'AGY_CONTEXT_EXECUTION_ID': 'agy-exec', 'AGY_CONTEXT_GENERATION': '3',
        'AGY_CONTEXT_BINDING': 'agy-binding', 'ANTIGRAVITY_HOME': '/tmp/agy',
        'AGY_SCRIPTS': '/tmp/poison', 'AGY_CLI_AUTO_COMPACT_OVERRIDE': '100%',
        'CLAUDECODE': '1', 'CLAUDE_CODE_SESSION_ID': 'cs-1', 'CLAUDE_CODE_ENTRYPOINT': 'cli',
        'AI_AGENT': 'claude-code_2_1_99_agent', 'OPENCODE_SESSION_ID': 'ses_x',
    }
    cleaned = clean_host_env(environ)
    assert cleaned == {'PATH': '/usr/bin:/bin', 'HOME': '/home/tester',
                       'XDG_RUNTIME_DIR': '/run/user/1000', 'CUSTOM_SETTING': 'kept'}


def test_clean_host_env_does_not_mutate_the_caller_environment(monkeypatch):
    monkeypatch.setenv('CC_CONTEXT_BINDING', 'present')
    assert 'CC_CONTEXT_BINDING' not in clean_host_env()
    assert os.environ['CC_CONTEXT_BINDING'] == 'present'


# ---------------------------------------------------------------------------------------------------------
# The real thing: a detached scratch host started from a polluted shell
# ---------------------------------------------------------------------------------------------------------

def _wait_health(sock, deadline_s=60.0):
    """Poll ``health`` until the scratch host answers; a new Client each time so a refused connect is retried."""
    deadline = time.monotonic() + deadline_s
    last = None
    while time.monotonic() < deadline:
        try:
            return Client(sock).call('health')
        except Exception as error:  # not bound yet, or the child died: the caller's assertion carries the log
            last = error
        time.sleep(0.05)
    raise AssertionError(f'the scratch host never answered health: {last!r}')


def _wait_gone(pid, deadline_s=30.0):
    deadline = time.monotonic() + deadline_s
    while time.monotonic() < deadline:
        if not Path(f'/proc/{pid}').exists():
            return True
        time.sleep(0.05)
    return False


def _stop(pid):
    """SIGTERM the scratch host and wait; SIGKILL only if it does not leave in time."""
    try:
        os.kill(pid, signal.SIGTERM)
    except ProcessLookupError:
        return
    if not _wait_gone(pid):
        try:
            os.kill(pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        _wait_gone(pid, 10.0)


def test_a_detached_host_started_from_a_polluted_shell_binds_no_session_and_survives_its_census(tmp_path, monkeypatch):
    """The built service environment drops every runtime name, and the kept binding census finds no such process.

    ``claude_host.py start`` spawns ``serve`` with ``service_env.service_environment('claude-host')``, which carries
    no ``OC_ENGINE_DIR``: on a git worktree the host correctly refuses the live store and exits before its ready line
    (``live_store_refused_from_checkout``). This test builds that same declared environment and hands it the one extra
    production seam (``extra=``, what a start site writes) for a private, schema-complete engine store, then runs the
    same detached ``serve`` the driver would, from an equally polluted shell.
    """
    monkeypatch.setattr(service_env, '_read_manager_env',
                        lambda: {'HOME': '/home/someone', 'PATH': '/usr/bin:/bin', 'LANG': 'C.UTF-8'})
    root = tmp_path / 'state'
    root.mkdir(mode=0o700)
    sock = tmp_path / 'host.sock'
    engine_dir = tmp_path / 'engine'
    engine_dir.mkdir(mode=0o700)
    # A private engine store with the union schemas a host adopts from (never the live one).
    _test_u3_host_fixture.open_union_engine_store(engine_dir / 'engine.sqlite3').close()
    polluted = dict(os.environ,
                    CC_CONTEXT_BINDING=CC_BINDING, CC_CONTEXT_EXECUTION_ID='polluted-cc-execution',
                    CC_CONTEXT_GENERATION='1',
                    AGY_CONTEXT_BINDING=AGY_BINDING, AGY_CONTEXT_EXECUTION_ID='polluted-agy-execution',
                    AGY_CONTEXT_GENERATION='1',
                    AGY_SCRIPTS='/tmp/poison', AI_AGENT='claude-code_2_1_99_agent',
                    OPENCODE_SESSION_ID='ses_polluted')
    polluted_names = ('CC_CONTEXT_BINDING', 'CC_CONTEXT_EXECUTION_ID', 'CC_CONTEXT_GENERATION',
                      'AGY_CONTEXT_BINDING', 'AGY_CONTEXT_EXECUTION_ID', 'AGY_CONTEXT_GENERATION',
                      'AGY_SCRIPTS', 'AI_AGENT', 'OPENCODE_SESSION_ID')
    built = service_env.service_environment('claude-host', starter=polluted,
                                            extra={'OC_ENGINE_DIR': str(engine_dir)})
    for name in polluted_names:
        assert name not in built.env, name  # the launcher's one rule, before any process exists

    log_path = root / 'service.log'
    with log_path.open('ab') as log:
        log.write(f"{service_env.summary_line(built.record)}\n".encode('utf-8'))
        log.flush()
        process = subprocess.Popen(
            [sys.executable, str(HOST_SCRIPT), '--state-root', str(root), '--socket-path', str(sock),
             '--env-built', 'serve'],
            env=built.env, stdin=subprocess.DEVNULL, stdout=log, stderr=log, start_new_session=True)
    host_pid = int(process.pid)
    try:
        # The launcher itself was polluted; the host it spawned must carry none of it.
        environ = Path(f'/proc/{host_pid}/environ').read_bytes().split(b'\0')
        for prefix in (b'CC_CONTEXT_BINDING=', b'CC_CONTEXT_EXECUTION_ID=', b'CC_CONTEXT_GENERATION=',
                       b'AGY_CONTEXT_BINDING=', b'AGY_CONTEXT_EXECUTION_ID=', b'AGY_CONTEXT_GENERATION=',
                       b'AGY_SCRIPTS=', b'AI_AGENT=', b'OPENCODE_SESSION_ID='):
            assert not any(part.startswith(prefix) for part in environ), (prefix, environ[:5])
        health = _wait_health(sock)
        assert health.get('host_pid') == host_pid

        # The census a collected worker runs: the host is not a process of either polluted binding.
        found = census.by_binding('polluted-cc-execution', 1)
        assert found['processes'] == [], found['processes'][:4]
        assert census.by_binding('polluted-agy-execution', 1)['processes'] == []

        # ... and the host it would have ended is still alive and serving.
        assert Path(f'/proc/{host_pid}').exists()
        assert Client(sock).call('health').get('host_pid') == host_pid
    finally:
        if process.poll() is None:
            process.terminate()
            try:
                process.wait(timeout=30)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(timeout=10)
    # The kept SIGTERM drain exits cleanly: no crash in the service log.
    assert 'Traceback' not in log_path.read_text(errors='replace')[-2000:]

