"""The Claude host is never a descendant of the worker that launched it, and its census never ends it.

A host started from a Claude or Neon worker used to inherit ``CC_CONTEXT_BINDING`` / ``AGY_CONTEXT_BINDING`` in
``/proc/<pid>/environ``. When that worker was collected, its close census matched the host itself and every host
child, raised ``orphan_descendant`` and SIGTERMed the host. These tests pin both halves of the fix: the launcher's
cleaned environment, and the census's refusal to signal this process or its own service children.
"""
import hashlib
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import time
from types import SimpleNamespace

import pytest

from claude_headless import census, close_task
from claude_headless.client import Client
from claude_headless.host_start import clean_host_env
import oc_claude_restart as queue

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


def test_a_detached_host_started_from_a_polluted_shell_binds_no_session_and_survives_its_census(tmp_path):
    root = tmp_path / 'state'
    root.mkdir(mode=0o700)
    sock = tmp_path / 'host.sock'
    env = dict(os.environ,
               CC_CONTEXT_BINDING=CC_BINDING, CC_CONTEXT_EXECUTION_ID='polluted-cc-execution',
               AGY_CONTEXT_BINDING=AGY_BINDING, AGY_CONTEXT_EXECUTION_ID='polluted-agy-execution',
               AGY_SCRIPTS='/tmp/poison', AI_AGENT='claude-code_2_1_99_agent',
               OPENCODE_SESSION_ID='ses_polluted')
    launcher = subprocess.run(
        [sys.executable, str(HOST_SCRIPT), '--state-root', str(root), '--socket-path', str(sock), 'start'],
        env=env, capture_output=True, text=True, timeout=180)
    lines = [line for line in (launcher.stdout or '').splitlines() if line.strip()]
    assert launcher.returncode == 0 and lines, (launcher.returncode, launcher.stderr)
    host_pid = json.loads(lines[-1])['host_pid']
    assert isinstance(host_pid, int) and host_pid > 0
    try:
        # The launcher itself was polluted; the host it spawned must carry none of it.
        environ = Path(f'/proc/{host_pid}/environ').read_bytes().split(b'\0')
        for prefix in (b'CC_CONTEXT_BINDING=', b'CC_CONTEXT_EXECUTION_ID=', b'AGY_CONTEXT_BINDING=',
                       b'AGY_CONTEXT_EXECUTION_ID=', b'AGY_SCRIPTS=', b'AI_AGENT=',
                       b'OPENCODE_SESSION_ID='):
            assert not any(part.startswith(prefix) for part in environ), (prefix, environ[:5])
        health = _wait_health(sock)
        assert health.get('host_pid') == host_pid

        # The census a collected worker would run: the host is not a process of either binding.
        run_dir = root / 'collected-worker'
        for record in (
                {'backend': 'antigravity', 'host_uuid': 'scratch-neon', 'execution_id': 'agy-scratch',
                 'generation': 1, 'context_binding_hash': hashlib.sha256(AGY_BINDING.encode()).hexdigest(),
                 'run_dir': str(run_dir)},
                {'execution_id': 'cc-scratch', 'generation': 1,
                 'context_binding_sha256': hashlib.sha256(CC_BINDING.encode()).hexdigest(),
                 'run_dir': str(run_dir)}):
            found = census.snapshot(record)
            assert found['processes'] == [], found['processes'][:4]
            assert census.end_orphans(record) == []

        # ... and the host it would have ended is still alive and serving.
        assert Path(f'/proc/{host_pid}').exists()
        assert Client(sock).call('health').get('host_pid') == host_pid
    finally:
        _stop(host_pid)
        if not Path(f'/proc/{host_pid}').exists() and (root / 'service.log').exists():
            tail = (root / 'service.log').read_text(errors='replace')[-2000:]
            assert 'Traceback' not in tail, tail


# ---------------------------------------------------------------------------------------------------------
# The census's own refusal to signal this process or its service children
# ---------------------------------------------------------------------------------------------------------

def test_end_orphans_never_signals_this_process_or_an_excluded_pid_even_when_the_binding_matches(monkeypatch):
    host_pid, excluded, target = os.getpid(), 4242, 5252
    rows = {pid: {'pid': pid, 'start_ticks': str(pid), 'state': 'S'} for pid in (host_pid, excluded, target)}
    alive = set(rows)
    killed = []

    def stat(pid):
        pid = int(pid)
        return dict(rows[pid]) if pid in alive else None

    def kill(pid, sig):
        killed.append((int(pid), sig))
        if int(pid) == target:
            alive.discard(target)

    monkeypatch.setattr(census, '_stat', stat)
    monkeypatch.setattr(census, '_bound', lambda pid, binding_hash, env_name: True)
    monkeypatch.setattr(census, 'snapshot', lambda record: {
        'processes': [dict(row) for row in rows.values()], 'defunct_children': [], 'lock_holders': []})
    monkeypatch.setattr(census, 'frontend_alive', lambda record: False)
    monkeypatch.setattr(census.os, 'kill', kill)
    record = {'context_binding_sha256': 'f' * 64, 'run_dir': None}
    outcomes = census.end_orphans(record, exclude_pids=(excluded,))
    assert [pid for pid, _ in killed] == [target]
    assert {sig for _, sig in killed} == {signal.SIGTERM}
    assert outcomes == [{'pid': target, 'start_ticks': str(target), 'outcome': 'ended'}]


def test_end_orphans_excludes_this_host_even_with_no_caller_exclusions(monkeypatch):
    host_pid = os.getpid()
    killed = []
    rows = [{'pid': host_pid, 'start_ticks': '1', 'state': 'S'}]
    monkeypatch.setattr(census, '_stat', lambda pid: dict(rows[0]) if int(pid) == host_pid else None)
    monkeypatch.setattr(census, '_bound', lambda pid, binding_hash, env_name: True)
    monkeypatch.setattr(census, 'snapshot', lambda record: {
        'processes': list(rows), 'defunct_children': [], 'lock_holders': []})
    monkeypatch.setattr(census, 'frontend_alive', lambda record: False)
    monkeypatch.setattr(census.os, 'kill', lambda pid, sig: killed.append((pid, sig)))
    assert census.end_orphans({'context_binding_sha256': 'f' * 64}) == []
    assert killed == []


def test_host_infra_pids_names_this_host_and_every_live_service_child():
    running = SimpleNamespace(pid=5151, returncode=None)
    finished = SimpleNamespace(pid=6161, returncode=0)
    host = SimpleNamespace(
        reader=SimpleNamespace(pid=1111, fork=SimpleNamespace(pid=1110),
                                workers=[SimpleNamespace(pid=1112), SimpleNamespace(pid=1113)],
                                door=SimpleNamespace(pid=1116)),
        projector=SimpleNamespace(pid=2222),
        antigravity=SimpleNamespace(observer=SimpleNamespace(link=SimpleNamespace(process=running))),
    )
    pids = close_task._host_infra_pids(host)
    assert os.getpid() in pids
    assert {1110, 1111, 1112, 1113, 1116, 2222, 5151} <= pids
    assert 6161 not in pids
    assert 5151 in close_task._host_infra_pids(
        SimpleNamespace(antigravity=SimpleNamespace(observer=SimpleNamespace(link=SimpleNamespace(process=running)))))
    # A host with no service children at all (an in-process scratch host, an early start) is just this process.
    assert close_task._host_infra_pids(SimpleNamespace()) == {os.getpid()}
    assert close_task._host_infra_pids(None) == {os.getpid()}


# ---------------------------------------------------------------------------------------------------------
# The queued restart worker
# ---------------------------------------------------------------------------------------------------------

def test_queued_restart_worker_is_detached_with_a_cleaned_environment(tmp_path, monkeypatch, capsys):
    seen = {}
    monkeypatch.setattr(queue, 'LOG', tmp_path / 'queue.log')
    monkeypatch.setattr(queue.subprocess, 'Popen',
                        lambda cmd, **kw: seen.update(cmd=cmd, kw=kw) or SimpleNamespace(pid=123))
    monkeypatch.setenv('CC_CONTEXT_BINDING', CC_BINDING)
    monkeypatch.setenv('AGY_CONTEXT_BINDING', AGY_BINDING)
    monkeypatch.setenv('AI_AGENT', 'claude-code_2_1_99_agent')
    monkeypatch.setenv('OPENCODE_SESSION_ID', 'ses_polluted')
    monkeypatch.setenv('KEPT_SETTING', 'yes')
    monkeypatch.setattr(sys, 'argv', ['oc_claude_restart.py', '--warm',
                                      '--socket-path', str(tmp_path / 'host.sock'),
                                      '--state-root', str(tmp_path / 'state')])
    assert queue.main() == 0
    env = seen['kw']['env']
    assert '--_worker' in seen['cmd']
    assert env['KEPT_SETTING'] == 'yes'
    for name in ('CC_CONTEXT_BINDING', 'AGY_CONTEXT_BINDING', 'AI_AGENT', 'OPENCODE_SESSION_ID'):
        assert name not in env, name
    assert json.loads(capsys.readouterr().out.splitlines()[0])['status'] == 'QUEUED'
