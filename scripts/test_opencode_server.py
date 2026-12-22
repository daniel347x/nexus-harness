#!/usr/bin/env python3
"""The restart script's own logic, with no server, no service and no network: what it installs (rendered files, the
previous opencode.json kept), which probe log lines fail the config check, and which providers need the proxy.
Linux only (the script locks with fcntl). Run: bash scripts/run_tests.sh scripts/test_opencode_server.py
"""
import io
import json
import os
import socket
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import pytest
from urllib.parse import urlparse
from contextlib import ExitStack, redirect_stderr, redirect_stdout
from functools import wraps
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
import opencode_server as s  # noqa: E402
import agent_catalog  # noqa: E402
import memory_cap_host  # noqa: E402
from oc_client import OpenCodeError  # noqa: E402
import prompt_composer  # noqa: E402
import service_env as service_env_module  # noqa: E402

EMPTY_BUILD = service_env_module.Built(env={}, record={
    'service': 'opencode', 'inventory': 'fixture', 'manager': [], 'starter': [], 'built': ['PATH'], 'set': [],
    'fallback': False, 'path_skipped': []})
BUILT_RECORD = {'service': 'opencode', 'inventory': '3f9a1c0b7e21', 'manager': ['HOME', 'PATH'],
                'starter': ['TERM'], 'built': ['PATH'], 'set': [], 'fallback': False, 'path_skipped': []}

UNIT_START = ['sudo', '-n', 'systemctl', 'start', 'oc-opencode.service']


@pytest.fixture(autouse=True)
def contained_start_boundary(monkeypatch):
    """These legacy lifecycle tests isolate installation; the unit proof tests the real installer and reader."""
    monkeypatch.setattr(s, '_install_opencode_unit', lambda: None)
    monkeypatch.setattr(s.oc_engine, 'unit_state', lambda *a, **kw: {
        'ok': True, 'active_state': 'active', 'main_pid': 456, 'result': 'success',
        'control_group': '/fixture/opencode', 'exec_main_status': None})
    monkeypatch.setattr(s.memory_cap_exec, 'cgroup', lambda pid: '/fixture/opencode')


def fixture_agent(name, body='fixture body'):
    """One catalog-rendered agent's bytes, in the managed header shape OpenCode installs."""
    return (agent_catalog.MANAGED_AGENT_HEADER
            + f"description: '{name} fixture'\nmode: subagent\n---\n{body}\n").encode('utf-8')


def test_stopped_store_maintenance_removes_snapshots_and_compacts_without_changing_session_rows(tmp_path, monkeypatch):
    monkeypatch.setattr(s, 'HOME', tmp_path)
    data = tmp_path / '.local/share/opencode'
    snapshots = data / 'snapshot/project/worktree'
    snapshots.mkdir(parents=True)
    (snapshots / 'old-tree').write_text('A snapshot of an earlier file edit.')
    database = data / 'opencode.db'
    with sqlite3.connect(database) as connection:
        connection.execute('CREATE TABLE session_v2 (id TEXT PRIMARY KEY, title TEXT)')
        connection.execute('INSERT INTO session_v2 VALUES (?, ?)', ('ses_open_fixture', 'An open fixture session'))
        connection.execute('CREATE TABLE payload (body BLOB)')
        connection.executemany('INSERT INTO payload VALUES (?)', [(b'x' * 4096,)] * 300)
        connection.execute('DELETE FROM payload')
    before = database.stat().st_size
    s.maintain_stopped_store({'snapshots': False}, compact_store=True)
    assert not (data / 'snapshot').exists()
    assert database.stat().st_size < before
    with sqlite3.connect(database) as connection:
        assert connection.execute('SELECT * FROM session_v2').fetchall() == [
            ('ses_open_fixture', 'An open fixture session')]
        assert connection.execute('PRAGMA quick_check').fetchone()[0] == 'ok'


def test_stopped_store_maintenance_never_turns_a_normal_restart_into_another_compaction(tmp_path, monkeypatch):
    monkeypatch.setattr(s, 'HOME', tmp_path)
    snapshots = tmp_path / '.local/share/opencode/snapshot'
    snapshots.mkdir(parents=True)
    (snapshots / 'keep').write_text('Snapshots remain enabled in this fixture.')
    with patch.object(sqlite3, 'connect', side_effect=AssertionError('No requested compaction')):
        s.maintain_stopped_store({'snapshots': True})
    assert (snapshots / 'keep').is_file()


def test_restart_maintenance_runs_after_exact_stop_and_before_ticket_publication_and_start(tmp_path, monkeypatch):
    monkeypatch.setattr(s, 'HOME', tmp_path)
    for warm, ticket in ((False, None), (False, {'ticket': 'fixture'}), (True, {'ticket': 'fixture'})):
        events = []
        monkeypatch.setattr(s, 'service_built', lambda: EMPTY_BUILD)
        monkeypatch.setattr(s, 'restart_proxy', lambda cfg: events.append('proxy'))
        monkeypatch.setattr(s, 'request_pty_handoff', lambda pid: (ticket, 'fixture'))
        monkeypatch.setattr(s, 'running_shell_jobs', lambda: set())
        monkeypatch.setattr(s, 'stop_service_warm', lambda pid, label: events.append('stop'))
        monkeypatch.setattr(s, 'ensure_service_settings', lambda: events.append('settings'))
        monkeypatch.setattr(s, 'maintain_stopped_store', lambda cfg, **kw: events.append('maintenance'), raising=False)
        monkeypatch.setattr(s, 'publish_pty_handoff', lambda value: events.append('publish'))
        monkeypatch.setattr(s, 'service_pid', lambda: 456)

        def run(argv, **kwargs):
            assert argv == UNIT_START, 'Maintenance needs the unit start after its explicit stopped interval.'
            events.append('start')
            return Mock(returncode=0, stdout='ok', stderr='')

        monkeypatch.setattr(s.subprocess, 'run', run)
        assert s.replace_service(123, warm=warm, cfg={}, compact_store=True)[0] == 456
        expected = ([] if warm else ['proxy']) + ['stop', 'settings', 'maintenance']
        if ticket:
            expected.append('publish')
        assert events == expected + ['start']


def test_a_maintenance_failure_still_starts_the_service(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(s, 'HOME', tmp_path)
    monkeypatch.setattr(s, 'service_built', lambda: EMPTY_BUILD)
    monkeypatch.setattr(s, 'request_pty_handoff', lambda pid: (None, 'fixture'))
    monkeypatch.setattr(s, 'stop_service_warm', lambda *args: None)
    monkeypatch.setattr(s, 'ensure_service_settings', lambda: None)
    monkeypatch.setattr(s, 'service_pid', lambda: 456)
    def failed(*args, **kwargs):
        raise OSError('The fixture disk is full')
    monkeypatch.setattr(s, 'maintain_stopped_store', failed, raising=False)
    run = Mock(return_value=Mock(returncode=0, stdout='ok', stderr=''))
    monkeypatch.setattr(s.subprocess, 'run', run)
    assert s.replace_service(123, warm=True, cfg={}, compact_store=True)[0] == 456
    assert run.call_args.args[0] == UNIT_START
    assert 'maintenance failed' in capsys.readouterr().out


def test_snapshot_capture_probe_keeps_its_open_session_and_detects_an_unwanted_store(tmp_path, monkeypatch):
    calls = []
    writes_snapshot = False
    def post(base, path, password, payload=None, **kwargs):
        calls.append(path)
        if path == '/api/session':
            return {'id': 'ses_snapshot_fixture'}
        assert path == '/api/session/ses_snapshot_fixture/revert/stage'
        if writes_snapshot:
            snapshot = tmp_path / 'data/opencode/snapshot/project'
            snapshot.mkdir(parents=True)
            (snapshot / 'tree').write_text('An unwanted snapshot.')
        try:
            raise urllib.error.HTTPError(path, 404, 'A fixture message is absent', {}, None)
        except urllib.error.HTTPError as error:
            raise RuntimeError('MessageNotFoundError') from error
    monkeypatch.setattr(s, 'http_post', post)
    monkeypatch.setattr(s, 'http_get', lambda *a, **kw: {'id': 'ses_snapshot_fixture'})
    assert s.probe_snapshot_capture('http://fixture', 'fixture password', tmp_path) is None
    assert calls.count('/api/session/ses_snapshot_fixture/revert/stage') == 2
    writes_snapshot = True
    assert 'snapshot' in s.probe_snapshot_capture('http://fixture', 'fixture password', tmp_path)


CALLER_CGROUPS = {
    False: '/init.scope',
    True: ('/engine.slice/engine-room.slice/engine-room-tools.slice/'
           'engine-room-tools-opencode_ses_fixture.slice/oc-mem-00000000000000000000000000000000.scope'),
}
def expected_service_argv(verb, *args, capped):
    """Exact worktree command, independent of the implementation's argv builder."""
    return UNIT_START if verb == 'start' else [str(s.BINARY), 'service', verb, *args]


class InstallTests(unittest.TestCase):
    def test_usage_tap_candidate_probe_uses_directory_package_and_removes_legacy_companion_copy(self):
        """T19 staging proof: removes legacy companion copies, keeps foreign plugins, points opencode.json at REPO/plugins."""
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            repo, installed, staged = root / 'repo', root / 'installed', root / 'probe'
            for folder in (repo / 'plugins', repo / 'config', installed / 'plugins'):
                folder.mkdir(parents=True)
            candidate = (Path(__file__).resolve().parents[1] / 'plugins/openai-usage-tap.ts').read_bytes()
            (repo / 'plugins/openai-usage-tap.ts').write_bytes(candidate)
            (repo / 'config/opencode.json').write_text('{}')
            (installed / 'plugins/openai-usage-tap.ts').write_text('old body-hook implementation')
            (installed / 'plugins/foreign-keep.ts').write_text('foreign plugin')

            def inspect(*args, **kwargs):
                staged_cfg = json.loads((staged / 'config/opencode/opencode.json').read_text(encoding='utf-8'))
                self.assertIn(str((repo / 'plugins').resolve()), staged_cfg.get('plugins', []))
                self.assertEqual([p.name for p in (staged / 'config/opencode/plugins').iterdir()], ['foreign-keep.ts'])
                return Mock(stdout='inert-test-stops-before-process-start')

            with patch.object(s, 'REPO', repo), patch.object(s, 'CONFIG_HOME', installed), \
                 patch.object(s.tempfile, 'mkdtemp', return_value=str(staged)), \
                 patch.object(s, 'rendered_agent_bytes', return_value={}), \
                 patch.object(s.subprocess, 'run', side_effect=inspect), patch.object(s.subprocess, 'Popen') as popen:
                self.assertIn('port', s.probe_candidate_config())
                popen.assert_not_called()

    def test_installs_directory_package_deletes_legacy_plugins_keeps_foreign_and_writes_no_sidecar(self):
        with tempfile.TemporaryDirectory() as temp:
            repo, home, user, quick_dir = Path(temp, 'repo'), Path(temp, 'home'), Path(temp, 'user'), Path(temp, 'quick-worker')
            user.mkdir()
            quick_dir.mkdir()
            (quick_dir / 'AGENTS.md').write_text('retired quick carrier')
            for d in ('config', 'plugins'):
                (repo / d).mkdir(parents=True)
            (repo / 'config/opencode.json').write_text('{"new": true}')
            (repo / 'plugins/index.ts').write_text('export default {}')
            (home / 'plugins').mkdir(parents=True)
            (home / 'opencode.json').write_text('{"old": true}')
            (home / 'plugins/kept.ts').write_text('installed by hand')
            (home / 'plugins/openai-usage-tap.ts').write_text('legacy companion copy')
            (home / 'AGENTS.md').write_text('old global prompt')
            worker_doctrine = prompt_composer.compose('opencode_worker_doctrine', strict=True)['text']
            with patch.object(s, 'REPO', repo), patch.object(s, 'CONFIG_HOME', home), patch.object(s, 'HOME', user), \
                 patch.object(agent_catalog, 'QUICK_WORKER_DIR', quick_dir), \
                 patch.object(s, 'rendered_agent_bytes', return_value={'a1.md': fixture_agent('a1')}):
                self.assertTrue(s.install_files())          # the opencode.json changed
                self.assertFalse(s.install_files())         # a second run changes nothing
                (home / 'agents/a1.md').unlink()
                self.assertFalse(s.install_files())         # agents are written, but the return is config_changed only
            installed_cfg = json.loads((home / 'opencode.json').read_text(encoding='utf-8'))
            self.assertTrue(installed_cfg['new'])
            self.assertEqual(installed_cfg['plugins'], [str((repo / 'plugins').resolve())])
            self.assertEqual((home / 'opencode.json.bak-prev-sync').read_text(), '{"old": true}')
            staged_quick = quick_dir / 'AGENTS.md'
            managed = user / '.local/share/opencode-companion/quick-worker/AGENTS.md'
            self.assertEqual((user / 'AGENTS.md').read_text(encoding='utf-8'), worker_doctrine)   # the home folder, not the config
            self.assertTrue(quick_dir.is_dir(), 'the shared worker Location directory must remain')
            self.assertFalse(staged_quick.exists(), 'the known managed quick carrier must be retired')
            self.assertFalse(managed.exists())
            self.assertNotIn('<!-- @slot:', worker_doctrine)
            self.assertNotIn('<!-- @end:', worker_doctrine)
            self.assertNotIn('<!-- opencode-only', worker_doctrine)
            self.assertNotIn('<!-- worker-only', worker_doctrine)
            self.assertFalse((home / 'AGENTS.md').exists())                     # the global copy is removed
            self.assertTrue((home / 'agents/a1.md').is_file())
            self.assertFalse((home / 'agent').exists())
            self.assertEqual((home / 'plugins/kept.ts').read_text(), 'installed by hand')   # foreign kept
            self.assertFalse((home / 'plugins/openai-usage-tap.ts').exists())               # legacy companion removed
            self.assertFalse((home / 'plugins/index.ts').exists())                          # never copied
            self.assertFalse((home / 'companion-install.json').exists())                    # zero sidecar manifest
            self.assertEqual([p.name for p in (home / 'agents').iterdir() if p.name.startswith('.')], [],
                             'atomic writes must leave no temporary file behind')
            self.assertEqual([p.name for p in staged_quick.parent.iterdir() if p.name.startswith('.')], [],
                             'atomic writes must leave no temporary file behind')
            self.assertFalse(managed.parent.exists())

    def test_d6_excluded_agents_are_never_installed_and_a_stale_copy_is_removed(self):
        """D6: an agent registered for Claude Code or Antigravity exists only in its native runtime, so OpenCode can
        never bill the Anthropic API or launch a foreign host for it. The projections are catalog names, and an
        installed copy is removed by name even without the managed header."""
        claude_name = agent_catalog.claude_only_agents()[0].name
        agy_name = agent_catalog.antigravity_agents()[0].name
        with tempfile.TemporaryDirectory() as temp:
            repo, home, user, quick_dir = Path(temp, 'repo'), Path(temp, 'home'), Path(temp, 'user'), Path(temp, 'quick-worker')
            user.mkdir()
            quick_dir.mkdir()
            for d in ('config', 'plugins'):
                (repo / d).mkdir(parents=True)
            (repo / 'config/opencode.json').write_text('{}')
            (home / 'agents').mkdir(parents=True)
            (home / 'agents' / f'{claude_name}.md').write_text('installed before it was marked')
            (home / 'agents' / f'{agy_name}.md').write_text('stale native agent')
            removed_managed = home / 'agents/removed-companion-agent.md'
            removed_managed.write_text(
                agent_catalog.MANAGED_AGENT_HEADER + "description: 'removed'\nmode: subagent\n---\nbody\n",
                encoding='utf-8')
            foreign_bytes = b"---\ndescription: 'User custom agent'\nmode: subagent\n---\nDo not delete me.\n"
            (home / 'agents/my-personal-agent.md').write_bytes(foreign_bytes)
            with patch.object(s, 'REPO', repo), patch.object(s, 'CONFIG_HOME', home), patch.object(s, 'HOME', user), \
                 patch.object(agent_catalog, 'QUICK_WORKER_DIR', quick_dir), \
                 patch.object(s, 'rendered_agent_bytes', return_value={'a1.md': fixture_agent('a1')}):
                self.assertTrue(s.install_files())
                self.assertFalse(s.install_files())
            self.assertTrue((home / 'agents/a1.md').is_file())
            self.assertFalse((home / 'agents' / f'{claude_name}.md').exists())
            self.assertFalse((home / 'agents' / f'{agy_name}.md').exists())
            self.assertFalse(removed_managed.exists())
            self.assertEqual((home / 'agents/my-personal-agent.md').read_bytes(), foreign_bytes)
            self.assertFalse((home / 'companion-install.json').exists())
            self.assertEqual(s.repo_agents(), [spec.name for spec in agent_catalog.opencode_agents()])
            self.assertEqual(s.opencode_agent_files(),
                             [Path(f'{spec.name}.md') for spec in agent_catalog.opencode_agents()])
            self.assertEqual(s.claude_only_agent_files(),
                             [Path(f'{spec.name}.md') for spec in agent_catalog.claude_only_agents()])
            self.assertTrue(all(not p.is_absolute() and p.parent == Path('.') for p in s.claude_only_agent_files()))


class ProbeLogTests(unittest.TestCase):
    def test_config_diagnostics_and_failed_plugins_fail_the_check_but_mcp_trouble_does_not(self):
        staged = Path('/tmp/oc-config-probe-x/config/opencode')
        log = '\n'.join([
            f'timestamp=1 level=WARN run=r message="configuration normalization diagnostic" source={staged}/opencode.json '
            'path=$.permissions kind=invalid action="skipped malformed recognized value" http.span=38 role=server',
            f'timestamp=2 level=WARN run=r message="configuration normalization diagnostic" source={staged}/opencode.json '
            'path=$.permissions kind=invalid action="skipped malformed recognized value" http.span=403 role=server',
            f'timestamp=3 level=WARN run=r message="failed to load plugin" target={staged}/plugins/broken.ts ref=err_1 '
            'cause="Cause([Die(AggregateError)])" http.span=68 role=server',
            'timestamp=4 level=WARN run=r message="mcp connect failed" server=ssh-gpu1 status.status=failed',
            'timestamp=5 level=INFO run=r message="server listening"',
        ])
        self.assertEqual(s.probe_failures(log, staged), [
            'message="configuration normalization diagnostic" source=~/.config/opencode/opencode.json '
            'path=$.permissions kind=invalid action="skipped malformed recognized value"',
            'message="failed to load plugin" target=~/.config/opencode/plugins/broken.ts cause="Cause([Die(AggregateError)])"',
        ])
        self.assertEqual(s.probe_failures('timestamp=1 level=WARN run=r message="mcp transport error"', staged), [])


class ForeignPluginTests(unittest.TestCase):
    def setUp(self):
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        temp = Path(self.stack.enter_context(tempfile.TemporaryDirectory()))
        self.home = temp / 'home'
        self.config = self.home / '.config' / 'opencode'
        (self.config / 'plugins').mkdir(parents=True)
        self.foreign = self.config / 'plugins' / 'codenomad-session-pruning.ts'
        self.foreign.write_text('stub')
        (self.config / 'plugins' / 'context-status.ts').write_text('ours')
        self.stack.enter_context(patch.object(s, 'CONFIG_HOME', self.config))
        self.stack.enter_context(patch.object(s, 'HOME', self.home))

    def test_plugin_id_and_target_failures_name_the_foreign_file_only(self):
        self.assertEqual(
            s.foreign_plugin_files('message="failed to load plugin" plugin.id=codenomad-session-pruning cause="TypeError"'),
            [self.foreign])
        self.assertEqual(
            s.foreign_plugin_files(
                'message="failed to load plugin" target=~/.config/opencode/plugins/codenomad-session-pruning.ts cause="x"'),
            [self.foreign])

    def test_our_plugin_a_diagnostic_or_an_unknown_id_is_not_a_move(self):
        self.assertIsNone(s.foreign_plugin_files('message="failed to load plugin" plugin.id=context-status cause="x"'))
        self.assertIsNone(s.foreign_plugin_files(
            'message="failed to load plugin" target=~/.config/opencode/plugins/context-status.ts'))
        self.assertIsNone(s.foreign_plugin_files(
            'message="configuration normalization diagnostic" source=~/.config/opencode/opencode.json\n'
            '  message="failed to load plugin" plugin.id=codenomad-session-pruning'))
        self.assertIsNone(s.foreign_plugin_files(
            'agent file(s) not loaded by OpenCode: missing\n'
            '  message="failed to load plugin" plugin.id=codenomad-session-pruning'))
        self.assertIsNone(s.foreign_plugin_files('message="failed to load plugin" plugin.id=not-installed'))

    def test_move_aside_lands_in_a_dated_backup_and_does_not_touch_ours(self):
        moved = s.move_aside_foreign_plugins(
            'message="failed to load plugin" plugin.id=codenomad-session-pruning cause="TypeError"')
        self.assertEqual(len(moved), 1)
        self.assertFalse(self.foreign.exists())
        self.assertTrue((self.config / 'plugins' / 'context-status.ts').is_file())
        self.assertTrue(moved[0].is_file())
        self.assertIn('opencode-foreign-plugins-', str(moved[0].parent))
        self.assertEqual(moved[0].read_text(), 'stub')
        self.foreign.write_text('again')
        moved_again = s.move_aside_foreign_plugins(
            'message="failed to load plugin" plugin.id=codenomad-session-pruning')
        self.assertNotEqual(moved_again[0], moved[0])
        self.assertEqual(moved[0].read_text(), 'stub')
        self.assertEqual(moved_again[0].read_text(), 'again')

    def _call_check(self, probe):
        self.stack.enter_context(patch.object(s, 'probe_candidate_config', side_effect=probe))
        self.stack.enter_context(patch.object(s.fcntl, 'flock'))
        with patch.object(sys, 'argv', ['opencode_server.py', '--check']):
            return s.main()

    def test_check_moves_the_foreign_plugin_and_does_not_refuse_when_the_reprobe_is_clean(self):
        seen = []

        def probe(**_kwargs):
            seen.append(self.foreign.exists())
            return 'message="failed to load plugin" plugin.id=codenomad-session-pruning' if self.foreign.exists() else None

        self.assertEqual(self._call_check(probe), 0)
        self.assertEqual(seen, [True, False])
        self.assertFalse(self.foreign.exists())
        self.assertTrue((self.config / 'plugins' / 'context-status.ts').is_file())

    def test_a_mixed_failure_refuses_and_leaves_the_foreign_plugin(self):
        def probe(**_kwargs):
            return ('message="configuration normalization diagnostic" source=~/.config/opencode/opencode.json\n'
                    '  message="failed to load plugin" plugin.id=codenomad-session-pruning')

        with self.assertRaisesRegex(RuntimeError, 'REJECT'):
            self._call_check(probe)
        self.assertTrue(self.foreign.is_file())
        self.assertFalse((self.home / 'backups').exists())

    def test_our_plugin_failing_refuses_without_moving_the_foreign_file(self):
        def probe(**_kwargs):
            return 'message="failed to load plugin" plugin.id=context-status'

        with self.assertRaisesRegex(RuntimeError, 'REJECT'):
            self._call_check(probe)
        self.assertTrue(self.foreign.is_file())
        self.assertEqual((self.foreign).read_text(), 'stub')


class ProxyTests(unittest.TestCase):
    def test_the_proxy_reloads_only_when_a_provider_routes_through_it(self):
        routed = {'providers': {'anthropic': {'settings': {'baseURL': 'http://127.0.0.1:4097/v1'}},
                                'openai': {'settings': {}}}}
        direct = {'providers': {'openai': {'settings': {}}}}
        with patch.object(s.subprocess, 'run') as run:
            run.return_value.returncode, run.return_value.stdout, run.return_value.stderr = 0, 'reloaded', ''
            s.restart_proxy(direct)
            run.assert_not_called()
            s.restart_proxy(routed)
            self.assertEqual(run.call_args.args[0], ['systemctl', 'reload', 'oc-payload-proxy.service'])

    def test_warm_proxy_handoff_failure_is_propagated_without_a_native_service_action(self):
        routed = {'providers': {'openai': {'settings': {'baseURL': 'http://127.0.0.1:29991/openai/v1'}}}}
        with patch.object(s.subprocess, 'run') as run:
            run.return_value.returncode, run.return_value.stdout, run.return_value.stderr = 75, 'FAILED handoff; existing proxy unchanged', ''
            with self.assertRaisesRegex(RuntimeError, 'payload proxy reload failed') as error:
                s.restart_proxy(routed)
            self.assertNotIn('every proxied provider would fail', str(error.exception))
            self.assertEqual(run.call_count, 1)
            self.assertEqual(run.call_args.args[0], ['systemctl', 'reload', 'oc-payload-proxy.service'])


class CleanEnvironmentTests(unittest.TestCase):
    """Every command that starts, restarts or reconfigures the service, and the proxy restart, runs without the caller's
    session identity and with everything else; one line names what was dropped, only when something was."""
    IDENTITY = {'CLAUDECODE': '1', 'CLAUDE_CODE_SESSION_ID': 'fake-claude-session', 'CC_CONTEXT_EXECUTION_ID': 'cc-fake',
                'CC_CONTEXT_BINDING': 'fake-binding', 'CLAUDE_CODE_MESSAGING_TOKEN': 'fake-token', 'CLAUDE_PID': '999999',
                'AI_AGENT': 'claude-code_fake_agent', 'OPENCODE_SESSION_ID': 'ses_fake'}
    KEPT = {'ANTHROPIC_API_KEY': 'sk-fake', 'OPENAI_API_KEY': 'sk-fake', 'HTTPS_PROXY': 'http://proxy:1',
            'CLAUDE_CODE_MAX_OUTPUT_TOKENS': '128000', 'UV_PROJECT_ENVIRONMENT': '.venv-caller',
            'PATH': '/fixture/bin:/usr/bin:/bin'}
    ROUTED = {'providers': {'anthropic': {'settings': {'baseURL': 'http://127.0.0.1:4097/v1'}}}}

    def setUp(self):
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        fake_home = Path(self.stack.enter_context(tempfile.TemporaryDirectory()))
        self.stack.enter_context(patch.object(s, 'HOME', fake_home))
        self.stack.enter_context(patch.dict(os.environ, {**self.IDENTITY, **self.KEPT}, clear=True))
        # The one builder, stubbed: every service command runs on exactly this environment, and the start reports it.
        self.stack.enter_context(patch.object(s, 'service_built', return_value=service_env_module.Built(
            env=dict(self.KEPT), record=BUILT_RECORD)))
        self.stack.enter_context(patch.object(s, 'BINARY', Path('/fixture/bin/opencode')))
        self.stack.enter_context(patch.object(memory_cap_host, 'cgroup', return_value=CALLER_CGROUPS[False]))
        self.calls = []

        def run(cmd, **kwargs):
            self.calls.append((cmd, kwargs.get('env')))
            return Mock(returncode=0, stdout='{}' if cmd[-1] == 'get' else 'ok', stderr='')
        self.stack.enter_context(patch.object(s.subprocess, 'run', side_effect=run))
        self.stack.enter_context(patch.object(s, 'service_pid', return_value=456))
        self.stack.enter_context(patch.object(s, 'stop_service_warm'))
        self.stack.enter_context(patch.object(s, 'running_shell_jobs', return_value=set()))
        self.stack.enter_context(patch.object(s, 'publish_pty_handoff', return_value=None))
        self.handoff = self.stack.enter_context(patch.object(s, 'request_pty_handoff'))

    def replace(self, *, warm, ticket):
        self.calls.clear()
        self.handoff.return_value = ({'expiresAt': 1}, 'prepared') if ticket else (None, 'scratch: no handoff route')
        out = io.StringIO()
        with redirect_stdout(out):
            self.assertEqual(s.replace_service(123, warm=warm, cfg=self.ROUTED), (456, set() if ticket else None))
        return out.getvalue()

    def test_every_service_and_proxy_command_runs_without_the_callers_session_identity(self):
        for warm, ticket, last in ((False, False, 'start'), (False, True, 'start'), (True, True, 'start'),
                                   (True, False, 'start')):
            for capped, group in CALLER_CGROUPS.items():
                with self.subTest(warm=warm, ticket=ticket, capped=capped), \
                     patch.object(memory_cap_host, 'cgroup', return_value=group):
                    out = self.replace(warm=warm, ticket=ticket)
                    proxy_cmd = ['systemctl', 'reload', 'oc-payload-proxy.service']
                    origin = urlparse(s.transport_routes.opencode_base())
                    port = origin.port if origin.port is not None else {'http': 80, 'https': 443}[origin.scheme]
                    expected = ([] if warm else [proxy_cmd]) + (
                        [expected_service_argv('stop', capped=False)] if not warm and not ticket else []) + [
                        expected_service_argv('get', capped=False),
                        expected_service_argv('set', 'hostname', origin.hostname, capped=capped),
                        expected_service_argv('set', 'port', str(port), capped=capped),
                        expected_service_argv('set', 'env', 'UV_PROJECT_ENVIRONMENT',
                                              s.SERVICE_ENV['UV_PROJECT_ENVIRONMENT'], capped=capped),
                        expected_service_argv(last, capped=capped),
                    ]
                    self.assertEqual([cmd for cmd, _ in self.calls], expected)
                    for cmd, env in self.calls:
                        if cmd[:1] in (['systemctl'], ['sudo']):
                            self.assertIsNone(env, cmd)
                        else:
                            self.assertEqual(env, self.KEPT, cmd)
                    lines = [line for line in out.splitlines() if line.startswith('Environment:')]
                    self.assertEqual(lines, ['Environment: ' + service_env_module.summary_line(BUILT_RECORD)])

    def test_the_environment_line_is_names_only_and_every_command_uses_the_built_environment(self):
        out = self.replace(warm=False, ticket=False)
        lines = [line for line in out.splitlines() if line.startswith('Environment:')]
        self.assertEqual(lines, ['Environment: ' + service_env_module.summary_line(BUILT_RECORD)])
        self.assertNotIn('sk-fake', out)  # a record line carries counts, never a value
        self.assertTrue(all(env is None or env == dict(self.KEPT) for _, env in self.calls))
        self.assertTrue(any(env == dict(self.KEPT) for cmd, env in self.calls if cmd[:1] != ['systemctl']))


def both_caller_placements(test):
    @wraps(test)
    def check(self):
        with self.subTest(capped=False):
            test(self)
        # The first run can install files and consume mock observations. Rebuild,
        # rather than reuse, its temporary checkout, recordings, and fake service.
        self.stack.close()
        with self.subTest(capped=True):
            self._setup_fixture(capped=True)
            test(self)

    return check


class LifecycleTests(unittest.TestCase):
    def setUp(self):
        self._setup_fixture(capped=False)

    def _setup_fixture(self, *, capped):
        self.capped = capped
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        self.stack.enter_context(patch.object(memory_cap_host, 'cgroup', return_value=CALLER_CGROUPS[capped]))
        # The build reads the user manager and, on WSL, a Windows profile: both are fixture sources here, so the
        # recorded service commands are the ones under test.
        self.stack.enter_context(patch.object(service_env_module, '_read_manager_env',
                                              lambda: {'HOME': '/fixture/home', 'PATH': '/fixture/bin:/usr/bin:/bin',
                                                       'LANG': 'C.UTF-8'}))
        self.stack.enter_context(patch.object(service_env_module, '_is_wsl', lambda: False))
        temp = Path(self.stack.enter_context(tempfile.TemporaryDirectory()))
        self.repo, self.config, self.home = temp / 'repo', temp / 'config', temp / 'home'
        self.quick_worker = temp / 'quick-worker'
        for directory in ('config', 'plugins', 'agents'):
            (self.repo / directory).mkdir(parents=True)
        self.config.mkdir()
        self.home.mkdir()
        self.quick_worker.mkdir()
        self.old_config = json.dumps(
            {'model': 'p/old', 'plugins': [str((self.repo / 'plugins').resolve())]},
            indent=2,
        ).encode('utf-8') + b'\n'
        (self.config / 'opencode.json').write_bytes(self.old_config)
        (self.repo / 'config/opencode.json').write_text('{"model":"p/old"}')
        (self.repo / 'plugins/index.ts').write_text('export default {}')
        binary = temp / 'opencode'
        binary.touch()
        for name, value in [('REPO', self.repo), ('CONFIG_HOME', self.config), ('HOME', self.home), ('BINARY', binary)]:
            self.stack.enter_context(patch.object(s, name, value))
        self.stack.enter_context(patch.object(agent_catalog, 'QUICK_WORKER_DIR', self.quick_worker))
        self.stack.enter_context(patch.object(s, 'rendered_agent_bytes',
                                              return_value={'test.md': fixture_agent('test', 'new agent')}))
        self.stack.enter_context(patch.object(s.fcntl, 'flock'))  # unit logic never takes the real lifecycle lock
        self.probe = self.stack.enter_context(patch.object(s, 'probe_candidate_config', return_value=None))
        self.reload = self.stack.enter_context(patch.object(s, 'oc_call', return_value=None, create=True))
        self.verify_rpc = self.stack.enter_context(patch.object(s, 'verify_active_plugin_source', return_value={
            'schema': 1, 'companion_source': None, 'plugin_dir': str((self.repo / 'plugins').resolve()),
            'plugins': sorted(s.COMPANION_EXPECTED_PLUGIN_IDS), 'mcp_fetch_wrapper_source': None,
        }))
        # Activation must never enter any of these restart-only owners.
        self.restart_only = {}
        for name in ('service_pid', 'workflowy_gate', 'ensure_service_settings', 'restart_proxy'):
            self.restart_only[name] = self.stack.enter_context(
                patch.object(s, name, side_effect=AssertionError(f'activation called {name}')))
        self.run = self.stack.enter_context(patch.object(s.subprocess, 'run', side_effect=AssertionError('service command')))

    def invoke(self, *args):
        with patch.object(sys, 'argv', ['opencode_server.py', *args]):
            return s.main()

    def test_agent_and_plugin_activation_installs_after_probe_without_reload_or_session_check(self):
        def probe():
            self.assertFalse((self.config / 'agents/test.md').exists())
            self.assertFalse((self.home / 'AGENTS.md').exists())
        self.probe.side_effect = probe
        self.assertEqual(self.invoke('--activate'), 0)
        self.probe.assert_called_once_with()
        self.reload.assert_not_called()
        self.verify_rpc.assert_called_once()
        for owner in self.restart_only.values():
            owner.assert_not_called()
        self.run.assert_not_called()
        self.assertFalse((self.config / 'plugins/index.ts').exists())
        self.assertIn('new agent', (self.config / 'agents/test.md').read_text())
        worker_doctrine = prompt_composer.compose('opencode_worker_doctrine', strict=True)['text']
        self.assertEqual((self.home / 'AGENTS.md').read_text(encoding='utf-8'), worker_doctrine)
        self.assertTrue(self.quick_worker.is_dir(), 'the shared worker Location directory must remain')
        self.assertFalse((self.quick_worker / 'AGENTS.md').exists())
        self.assertFalse((self.home / '.local/share/opencode-companion/quick-worker/AGENTS.md').exists())
        self.assertNotIn('<!-- @slot:', worker_doctrine)
        self.assertNotIn('<!-- @end:', worker_doctrine)
        self.assertNotIn('<!-- opencode-only', worker_doctrine)
        self.assertNotIn('<!-- worker-only', worker_doctrine)

    def test_legacy_usage_tap_copy_is_deleted_on_activation_while_foreign_plugin_stays(self):
        (self.config / 'plugins').mkdir()
        target = self.config / 'plugins/openai-usage-tap.ts'
        target.write_text('old response-owning tap')
        foreign = self.config / 'plugins/foreign-keep.ts'
        foreign.write_text('foreign')
        self.assertEqual(self.invoke('--activate'), 0)
        self.assertFalse(target.exists())
        self.assertEqual(foreign.read_text(), 'foreign')
        self.assertEqual((self.config / 'opencode.json').read_bytes(), self.old_config)
        self.reload.assert_not_called()
        self.run.assert_not_called()
        self.verify_rpc.assert_called_once()

    def test_changed_config_reloads_exactly_once_after_probe_and_install(self):
        (self.repo / 'config/opencode.json').write_text('{"model":"p/new"}')
        expected = s.rendered_opencode_config(self.repo / 'plugins')
        def probe():
            self.assertEqual((self.config / 'opencode.json').read_bytes(), self.old_config)
        def reload(method, path):
            self.probe.assert_called_once_with()
            self.assertEqual((self.config / 'opencode.json').read_bytes(), expected)
            self.assertFalse((self.config / 'plugins/index.ts').exists())
        self.probe.side_effect, self.reload.side_effect = probe, reload
        self.assertEqual(self.invoke('--activate'), 0)
        self.reload.assert_called_once_with('POST', '/api/location/reload')
        self.verify_rpc.assert_called_once()
        self.assertEqual((self.config / 'opencode.json.bak-prev-sync').read_bytes(), self.old_config)

    def test_unchanged_config_never_reloads_even_on_repeated_activation(self):
        self.assertEqual(self.invoke('--activate'), 0)
        self.assertEqual(self.invoke('--activate'), 0)
        self.reload.assert_not_called()
        self.assertFalse((self.config / 'opencode.json.bak-prev-sync').exists())

    def test_malformed_config_is_diagnosed_by_probe_and_installs_nothing(self):
        (self.repo / 'config/opencode.json').write_text('{broken JSON')
        self.probe.return_value = 'configuration normalization diagnostic: malformed JSON'
        with self.assertRaisesRegex(RuntimeError, 'nothing was installed.*\n  configuration normalization diagnostic'):
            self.invoke('--activate')
        self.probe.assert_called_once_with()
        self.reload.assert_not_called()
        self.assertEqual((self.config / 'opencode.json').read_bytes(), self.old_config)
        self.assertEqual(sorted(p.name for p in self.config.iterdir()), ['opencode.json'])
        self.assertEqual(list(self.home.iterdir()), [])

    def test_reload_error_reports_installed_files_without_retrying_or_restarting(self):
        (self.repo / 'config/opencode.json').write_text('{}')
        self.reload.side_effect = RuntimeError('HTTP 503 scratch failure')
        with self.assertRaisesRegex(RuntimeError, 'Files were installed, but config reload completion was not confirmed'):
            self.invoke('--activate')
        self.reload.assert_called_once_with('POST', '/api/location/reload')
        self.assertEqual((self.config / 'opencode.json').read_bytes(), s.rendered_opencode_config(self.repo / 'plugins'))

    def test_check_still_probes_but_never_installs_or_reloads(self):
        self.assertEqual(self.invoke('--check'), 0)
        self.probe.assert_called_once_with(checkout_local=True)
        self.reload.assert_not_called()
        self.assertFalse((self.config / 'plugins').exists())

    def handoff_setup(self):
        """Unit logic never asks the live service for a handoff: today's path unless a test says otherwise."""
        self.handoff = self.stack.enter_context(
            patch.object(s, 'request_pty_handoff', return_value=(None, 'scratch: no handoff route')))
        self.publish = self.stack.enter_context(patch.object(s, 'publish_pty_handoff', return_value=None))
        self.jobs = self.stack.enter_context(patch.object(s, 'running_shell_jobs', return_value={'sh_a'}))
        self.report = self.stack.enter_context(patch.object(s, 'report_handoff'))
        return self.stack.enter_context(patch.object(s, 'stop_service_warm', create=True))

    def guarded_setup(self, order):
        """The planned (no-flag) restart, every step appended to `order`."""
        stop = self.handoff_setup()
        self.probe.side_effect = lambda: order.append('probe')
        self.restart_only['workflowy_gate'].side_effect = lambda cfg: order.append('daemon')
        self.restart_only['service_pid'].side_effect = [123, 456]
        self.restart_only['ensure_service_settings'].side_effect = lambda: order.append('settings')
        self.restart_only['restart_proxy'].side_effect = lambda cfg: order.append('proxy')
        self.handoff.side_effect = lambda pid: order.append(('handoff', pid)) or (None, 'scratch: no handoff route')
        self.jobs.side_effect = lambda: order.append('jobs') or {'sh_a', 'sh_b'}
        stop.side_effect = lambda pid, label: order.append(('stop', label))
        self.publish.side_effect = lambda rec: order.append(('publish', rec)) and None
        self.report.side_effect = lambda before: order.append(('report', before))
        self.run.side_effect = lambda *a, **k: order.append('start' if a[0] == UNIT_START else a[0][-1]) or Mock(returncode=0, stdout='ok', stderr='')
        installed = s.install_files
        self.stack.enter_context(patch.object(s, 'install_files', side_effect=lambda: order.append('install') or installed()))
        self.stack.enter_context(patch.object(s, 'oc_info', return_value={'pid': 456, 'version': 'scratch'}))
        self.stack.enter_context(patch.object(s, 'oc_get', return_value=[{'name': 'workflowy', 'status': {'status': 'connected'}}]))
        return stop

    def invoke_out(self, *args):
        out = io.StringIO()
        with redirect_stdout(out):
            self.assertEqual(self.invoke(*args), 0)
        return out.getvalue()

    def assert_service_argv(self, verb):
        self.assertEqual(self.run.call_args.args[0], UNIT_START)
        self.assertEqual(sum(call.args[0] == UNIT_START for call in self.run.call_args_list), 1)
        self.assertTrue(all(call.args[0] in (UNIT_START, [str(s.BINARY), 'service', 'stop'])
                            for call in self.run.call_args_list))

    @both_caller_placements
    def test_default_restart_without_a_handoff_keeps_todays_service_proxy_and_readiness_sequence(self):
        order = []
        stop = self.guarded_setup(order)
        out = self.invoke_out()
        self.assertEqual(order, ['daemon', 'probe', 'install', 'proxy', ('handoff', 123), 'stop', 'settings', 'start'])
        self.assert_service_argv('start')
        self.assertEqual(self.run.call_args_list[0].args[0], [str(s.BINARY), 'service', 'stop'])
        stop.assert_not_called()
        self.assertIn('Restart path: no PTY handoff (scratch: no handoff route). Shell continuity was not established', out)
        self.assertNotIn('Warm', out)
        self.reload.assert_not_called()

    @both_caller_placements
    def test_default_restart_hands_idle_sessions_shells_over_proxy_first_ticket_last(self):
        order = []
        self.guarded_setup(order)
        record = {'source': {'pid': 123, 'url': 'http://scratch'}, 'handoff': {}, 'expiresAt': 1}
        self.handoff.side_effect = lambda pid: order.append(('handoff', pid)) or (record, 'PTY handoff prepared')
        out = self.invoke_out()
        self.assertEqual(order, ['daemon', 'probe', 'install', 'proxy', ('handoff', 123), 'jobs',
                                 ('stop', 'Restart'), 'settings', ('publish', record), 'start',
                                 ('report', {'sh_a', 'sh_b'})])
        self.assert_service_argv('start')
        self.assertIn('Restart path: PTY handoff prepared (2 prior background job(s)); '
                      'new-server job visibility is checked after startup.', out)
        self.assertNotIn('Warm', out)

    @both_caller_placements
    def test_default_restart_whose_ticket_cannot_be_published_starts_the_stopped_service_without_it(self):
        order = []
        stop = self.guarded_setup(order)
        self.handoff.side_effect = lambda pid: (({'expiresAt': 1}, 'PTY handoff prepared'))
        self.publish.side_effect = None
        self.publish.return_value = 'the PTY handoff ticket expired before the start'
        out = self.invoke_out()
        stop.assert_called_once_with(123, 'Restart')
        self.assert_service_argv('start')
        self.assertIn('Restart path: no PTY handoff (the PTY handoff ticket expired before the start)', out)
        self.report.assert_not_called()

    def test_default_restart_whose_proxy_restart_fails_never_asks_for_a_handoff_or_stops(self):
        order = []
        stop = self.guarded_setup(order)
        self.restart_only['restart_proxy'].side_effect = RuntimeError('payload proxy reload failed')
        with self.assertRaisesRegex(RuntimeError, 'payload proxy reload failed'):
            self.invoke()
        self.handoff.assert_not_called()
        stop.assert_not_called()
        self.run.assert_not_called()

    def test_default_restart_with_no_service_running_just_starts_it(self):
        order = []
        stop = self.guarded_setup(order)
        self.restart_only['service_pid'].side_effect = [None, 456]
        out = self.invoke_out()
        self.assertEqual(order, ['daemon', 'probe', 'install', 'proxy', 'settings', 'start'])
        stop.assert_not_called()
        self.assertIn('Restart path: no service was running, so no shell to hand over.', out)

    def warm_setup(self):
        self.restart_only['workflowy_gate'].side_effect = lambda cfg: None
        self.restart_only['service_pid'].side_effect = [123, 456]
        self.restart_only['ensure_service_settings'].side_effect = lambda: None
        self.run.side_effect = lambda *args, **kwargs: Mock(returncode=0, stdout='ok', stderr='')
        self.stack.enter_context(patch.object(s, 'oc_get', return_value=[{'name': 'workflowy', 'status': {'status': 'connected'}}]))
        self.stack.enter_context(patch.object(s, 'oc_info', return_value={'pid': 456, 'version': 'scratch'}))
        return self.handoff_setup()

    @both_caller_placements
    def test_warm_proceeds_and_keeps_proxy_untouched(self):
        stop = self.warm_setup()
        self.assertEqual(self.invoke('--warm'), 0)
        stop.assert_called_once_with(123, 'Warm')
        self.assert_service_argv('start')
        self.restart_only['restart_proxy'].assert_not_called()
        self.reload.assert_not_called()

    def test_warm_handoff_is_asked_before_the_stop_and_published_after_the_service_settings(self):
        stop = self.warm_setup()
        order = []
        record = {'source': {'pid': 123, 'url': 'http://scratch'}, 'handoff': {}, 'expiresAt': 1}
        self.handoff.side_effect = lambda pid: order.append(('handoff', pid)) or (record, 'PTY handoff prepared')
        self.jobs.side_effect = lambda: order.append('jobs') or {'sh_a', 'sh_b'}
        stop.side_effect = lambda pid, label: order.append(('stop', label))
        self.restart_only['ensure_service_settings'].side_effect = lambda: order.append('settings')
        self.publish.side_effect = lambda rec: order.append(('publish', rec)) and None
        self.run.side_effect = lambda *a, **k: order.append('start') or Mock(returncode=0, stdout='ok', stderr='')
        self.report.side_effect = lambda before: order.append(('report', before))
        out = io.StringIO()
        with redirect_stdout(out):
            self.assertEqual(self.invoke('--warm'), 0)
        self.assertEqual(order, [('handoff', 123), 'jobs', ('stop', 'Warm'), 'settings', ('publish', record), 'start',
                                 ('report', {'sh_a', 'sh_b'})])
        self.assertIn('Warm path: PTY handoff prepared (2 prior background job(s))', out.getvalue())
        self.assertIn('native turn recovery is not verified by this wrapper', out.getvalue())

    @both_caller_placements
    def test_warm_without_a_handoff_takes_todays_path_and_says_why(self):
        self.warm_setup()
        out = io.StringIO()
        with redirect_stdout(out):
            self.assertEqual(self.invoke('--warm'), 0)
        self.publish.assert_not_called()
        self.jobs.assert_not_called()
        self.report.assert_not_called()
        self.assert_service_argv('start')
        self.assertIn('Warm path: no PTY handoff (scratch: no handoff route). Shell continuity was not established',
                      out.getvalue())

    @both_caller_placements
    def test_warm_handoff_whose_ticket_cannot_be_published_falls_back(self):
        self.warm_setup()
        self.handoff.return_value = ({'expiresAt': 1}, 'PTY handoff prepared')
        self.publish.return_value = 'the PTY handoff ticket expired before the start'
        out = io.StringIO()
        with redirect_stdout(out):
            self.assertEqual(self.invoke('--warm'), 0)
        self.assertIn('Warm path: no PTY handoff (the PTY handoff ticket expired before the start)', out.getvalue())
        self.report.assert_not_called()
        self.assert_service_argv('start')


class ArgumentTests(unittest.TestCase):
    """restart_oc_server.sh's flags: --help prints the usage; an unknown, abbreviated or second mode refuses (exit 2).
    Each happens before the lock, the probe or any service call."""

    def invoke(self, *args):
        out, err = io.StringIO(), io.StringIO()
        with ExitStack() as stack:
            for name in ('open', 'service_pid', 'probe_candidate_config', 'repo_config'):
                stack.enter_context(patch.object(s, name, side_effect=AssertionError(name), create=name == 'open'))
            stack.enter_context(patch.object(s.fcntl, 'flock', side_effect=AssertionError('lock')))
            stack.enter_context(patch.object(sys, 'argv', ['opencode_server.py', *args]))
            stack.enter_context(redirect_stdout(out))
            stack.enter_context(redirect_stderr(err))
            with self.assertRaises(SystemExit) as code:
                s.main()
        return code.exception.code, out.getvalue(), err.getvalue()

    def test_help_prints_the_usage_and_runs_nothing(self):
        code, out, _ = self.invoke('--help')
        self.assertEqual(code, 0)
        for text in ('restart_oc_server.sh', '--activate', '--warm', '--receipt-file', '(no flag)'):
            self.assertIn(text, out)

    def test_unknown_abbreviated_or_conflicting_flags_refuse_before_anything_runs(self):
        for args in (['--bogus'], ['--warm', '--check'], ['--activate', '--warm'], ['--check-managers'], ['--chec'], ['extra']):
            code, _, err = self.invoke(*args)
            self.assertEqual(code, 2, args)
            self.assertIn('usage: restart_oc_server.sh', err)


class PtyHandoffTests(unittest.TestCase):
    """HTTP-only PTY handoff ticket acquisition and fixed-path atomic sidecar publication."""

    def setUp(self):
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        self.home = Path(self.stack.enter_context(tempfile.TemporaryDirectory()))
        self.stack.enter_context(patch.object(s, 'HOME', self.home))

    def ticket(self, **fields):
        return {'directory': '/state/pty/abc', 'instanceID': 'inst', 'ticket': 't0k',
                'expiresAt': time.time() * 1000 + 120_000} | fields

    def test_a_valid_ticket_becomes_the_clients_sidecar_record(self):
        ticket = self.ticket()
        with patch.object(s, 'oc_info', return_value={'pid': 123, 'id': 'svc-1'}), \
             patch.object(s, 'oc_call', return_value={'handoff': ticket}) as call:
            record, why = s.request_pty_handoff(123)
        self.assertEqual(why, 'PTY handoff prepared')
        self.assertEqual(record, {'source': {'pid': 123, 'url': s.transport_routes.opencode_base(), 'id': 'svc-1'},
                                  'handoff': ticket, 'expiresAt': ticket['expiresAt']})
        call.assert_called_once_with('POST', s.PTY_HANDOFF_ROUTE, {}, timeout=15)

    def test_every_failure_of_the_route_is_todays_path_with_a_reason(self):
        cases = [
            (OpenCodeError(404, 'NotFound', 'not found'), 'offers no PTY handoff (HTTP 404)'),
            (OpenCodeError(405, 'MethodNotAllowed', ''), 'offers no PTY handoff (HTTP 405)'),
            (OpenCodeError(503, 'Unavailable', 'daemon unavailable'), 'refused the PTY handoff (HTTP 503'),
            ({'handoff': None}, 'runs no process daemon'),
            ({'data': {}}, 'has no handoff field'),
            (OSError('connection reset'), 'request failed'),
            ({'handoff': self.ticket(expiresAt=1000)}, 'malformed or already expired'),
            ({'handoff': self.ticket(ticket=None)}, 'malformed or already expired'),
            ({'handoff': self.ticket(expiresAt=True)}, 'malformed or already expired'),
        ]
        for reply, reason in cases:
            with self.subTest(reply=reply):
                kwargs = {'side_effect': reply} if isinstance(reply, Exception) else {'return_value': reply}
                with patch.object(s, 'oc_info', return_value={'pid': 123}), \
                     patch.object(s, 'oc_call', **kwargs):
                    record, why = s.request_pty_handoff(123)
                self.assertIsNone(record)
                self.assertIn(reason, why)

    def test_http_info_naming_another_process_never_asks_for_handoff(self):
        with patch.object(s, 'oc_info', return_value={'pid': 999}), \
             patch.object(s, 'oc_call') as call:
            self.assertEqual(s.request_pty_handoff(123), (None, 'HTTP /api/info does not name pid 123'))
        call.assert_not_called()

    def test_publish_writes_the_owner_only_sidecar_at_fixed_state_path(self):
        record = {'source': {'pid': 123, 'url': 'http://127.0.0.1:4096'}, 'handoff': self.ticket(),
                  'expiresAt': time.time() * 1000 + 60_000}
        self.assertIsNone(s.publish_pty_handoff(record))
        sidecar = self.home / '.local/state/opencode/service.json.pty-handoff'
        self.assertEqual(json.loads(sidecar.read_text()), record)
        self.assertEqual(sidecar.stat().st_mode & 0o777, 0o600)

    def test_an_expired_ticket_is_not_published(self):
        why = s.publish_pty_handoff({'source': {}, 'handoff': self.ticket(), 'expiresAt': time.time() * 1000 - 1})
        self.assertEqual(why, 'the PTY handoff ticket expired before the start')
        self.assertFalse((self.home / '.local/state/opencode/service.json.pty-handoff').exists())


class HandoffReportTests(unittest.TestCase):
    def report(self, before, listed):
        out = io.StringIO()
        with patch.object(s, 'oc_get', return_value=[{'id': i, 'status': 'running'} for i in listed]), \
                redirect_stdout(out):
            s.report_handoff(before)
        return out.getvalue()

    def test_every_prior_shell_listed_again_reports_visibility_only(self):
        out = self.report({'sh_a', 'sh_b'}, ['sh_a', 'sh_b', 'sh_c'])
        self.assertIn('lists all 2 prior background shell job(s)', out)
        self.assertIn('visibility, not completion or continuity proof', out)

    def test_a_shell_not_listed_again_is_named(self):
        out = self.report({'sh_a', 'sh_b'}, ['sh_a'])
        self.assertIn('lists 1 of the 2 background shell job(s)', out)
        self.assertIn('not seen again: sh_b', out)

    def test_empty_prior_job_list_does_not_certify_foreground_handoff(self):
        out = self.report(set(), [])
        self.assertIn('no prior background shell job was listed', out)
        self.assertIn('foreground shell-call continuity is not measured here', out)

    def test_running_shell_jobs_reads_only_running_shell_jobs_and_raises_on_error(self):
        jobs = [{'id': 'sh_a', 'status': 'running'}, {'id': 'sh_b', 'status': 'completed'}, 'junk', {'status': 'running'}]
        with patch.object(s, 'oc_get', return_value=jobs) as get:
            self.assertEqual(s.running_shell_jobs(), {'sh_a'})
        get.assert_called_once_with('/api/experimental/job?kind=shell', timeout=15)
        with patch.object(s, 'oc_get', side_effect=OSError('down')):
            with self.assertRaises(OSError):
                s.running_shell_jobs()


class WarmStopTests(unittest.TestCase):
    def test_sigterm_only_waits_for_exact_verified_exit_without_a_timeout(self):
        witness = {'pid': 123, 'pid_start': 9876, 'boot_id': 'boot-1'}
        with patch.object(s, 'capture_witness', return_value=witness), \
                patch.object(s.close_task, 'open_verified_pidfd', return_value=('alive', 42)) as verified, \
                patch.object(s.signal, 'pidfd_send_signal') as sig, \
                patch.object(s.select, 'select') as wait, patch.object(s.os, 'close') as close:
            s.stop_service_warm(123)
        verified.assert_called_once_with(123, 9876, 'boot-1')
        sig.assert_called_once_with(42, s.signal.SIGTERM)
        wait.assert_called_once_with([42], [], [])
        close.assert_called_once_with(42)


class CheckoutLocalCheckContractTests(unittest.TestCase):
    def test_verify_active_plugin_source_enforces_mode_and_deletes_require_unbound(self):
        import inspect
        params = inspect.signature(s.verify_active_plugin_source).parameters
        self.assertIn('expected_mode', params)
        self.assertNotIn('require_unbound', params)

        plugin_dir = Path('/tmp/fixture/plugins').resolve()
        base_rpc = {
            'schema': 1,
            'plugin_dir': str(plugin_dir),
            'plugins': sorted(s.COMPANION_EXPECTED_PLUGIN_IDS),
        }
        with patch.object(s, 'fetch_plugin_source_rpc', return_value={**base_rpc, 'companion_source': None}):
            with self.assertRaisesRegex(RuntimeError, 'missing companion_source object'):
                s.verify_active_plugin_source(expected_plugin_dir=plugin_dir)

        local_source = {'schema': 1, 'mode': 'checkout_local', 'commit': None, 'tree': None}
        with patch.object(s, 'fetch_plugin_source_rpc', return_value={**base_rpc, 'companion_source': local_source}):
            with self.assertRaisesRegex(RuntimeError, 'companion_source.mode mismatch'):
                s.verify_active_plugin_source(expected_mode='published', expected_plugin_dir=plugin_dir)
            got = s.verify_active_plugin_source(
                expected_mode='checkout_local',
                expected_commit=None,
                expected_plugin_dir=plugin_dir,
            )
            self.assertEqual(got['companion_source']['mode'], 'checkout_local')

        local_with_commit = {'schema': 1, 'mode': 'checkout_local', 'commit': 'a' * 40, 'tree': 'b' * 40}
        with patch.object(s, 'fetch_plugin_source_rpc', return_value={**base_rpc, 'companion_source': local_with_commit}):
            with self.assertRaisesRegex(RuntimeError, 'companion_source.commit mismatch'):
                s.verify_active_plugin_source(
                    expected_mode='checkout_local',
                    expected_commit=None,
                    expected_plugin_dir=plugin_dir,
                )

    def test_probe_candidate_config_stages_checkout_local_only_when_explicitly_enabled(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            repo, installed = root / 'repo', root / 'installed'
            for folder in (repo / 'plugins', repo / 'config', repo / 'scripts', installed / 'plugins'):
                folder.mkdir(parents=True)
            (repo / 'plugins/index.ts').write_text('export default {}\n', encoding='utf-8')
            (repo / 'config/opencode.json').write_text('{}', encoding='utf-8')

            # checkout_local=False on unbound repo must NOT stage candidate/ (keeps non---check direct calls fail-closed).
            staged_false = root / 'probe-false'
            seen_false = {}

            def inspect_false(*args, **kwargs):
                seen_false['cfg'] = json.loads((staged_false / 'config/opencode/opencode.json').read_text(encoding='utf-8'))
                seen_false['has_candidate'] = (staged_false / 'candidate').exists()
                return Mock(stdout='inert-port-busy')

            with patch.object(s, 'REPO', repo), patch.object(s, 'CONFIG_HOME', installed), \
                 patch.object(s.tempfile, 'mkdtemp', return_value=str(staged_false)), \
                 patch.object(s, 'rendered_agent_bytes', return_value={}), \
                 patch.object(s.prompt_composer, 'check_all_profiles', return_value=[]), \
                 patch.object(s.subprocess, 'run', side_effect=inspect_false), \
                 patch.object(s.subprocess, 'Popen') as popen:
                self.assertIn('port', s.probe_candidate_config(checkout_local=False))
                popen.assert_not_called()
            self.assertFalse(seen_false['has_candidate'])
            self.assertIn(str((repo / 'plugins').resolve()), seen_false['cfg']['plugins'])

            # checkout_local=True on unbound repo stages candidate/ with copied plugins, symlinked config/scripts, and mode=checkout_local manifest.
            staged_true = root / 'probe-true'
            seen_true = {}

            def inspect_true(*args, **kwargs):
                cand = staged_true / 'candidate'
                seen_true['cfg'] = json.loads((staged_true / 'config/opencode/opencode.json').read_text(encoding='utf-8'))
                seen_true['manifest'] = json.loads((cand / '.published-source.json').read_text(encoding='utf-8'))
                seen_true['plugins_is_real'] = (cand / 'plugins').is_dir() and not (cand / 'plugins').is_symlink()
                seen_true['config_is_link'] = (cand / 'config').is_symlink()
                seen_true['scripts_is_link'] = (cand / 'scripts').is_symlink()
                return Mock(stdout='inert-port-busy')

            with patch.object(s, 'REPO', repo), patch.object(s, 'CONFIG_HOME', installed), \
                 patch.object(s.tempfile, 'mkdtemp', return_value=str(staged_true)), \
                 patch.object(s, 'rendered_agent_bytes', return_value={}), \
                 patch.object(s.prompt_composer, 'check_all_profiles', return_value=[]), \
                 patch.object(s.subprocess, 'run', side_effect=inspect_true), \
                 patch.object(s.subprocess, 'Popen') as popen:
                self.assertIn('port', s.probe_candidate_config(checkout_local=True))
                popen.assert_not_called()
            self.assertTrue(seen_true['plugins_is_real'])
            self.assertTrue(seen_true['config_is_link'])
            self.assertTrue(seen_true['scripts_is_link'])
            self.assertEqual(seen_true['manifest']['mode'], 'checkout_local')
            self.assertIsNone(seen_true['manifest']['commit'])
            self.assertIsNone(seen_true['manifest']['tree'])
            self.assertIn(str((staged_true / 'candidate/plugins').resolve()), seen_true['cfg']['plugins'])
            self.assertFalse((repo / '.published-source.json').exists())


def _free_ephemeral_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(('127.0.0.1', 0))
        return int(sock.getsockname()[1])


def test_unmocked_checkout_local_restart_check_loads_real_opencode_plugins(tmp_path: Path) -> None:
    """Real unmocked restart_oc_server.sh --check in an isolated dirty checkout loads plugins/source-context.ts and refuses broken candidate edits."""
    import shutil

    real_binary = Path.home() / '.opencode/bin/opencode'
    if not real_binary.is_file():
        pytest.skip(f'OpenCode binary missing at {real_binary}')

    worktree_src = Path(__file__).resolve().parents[1]
    wt = tmp_path / 'wt'
    (wt / '.git').mkdir(parents=True)
    shutil.copytree(worktree_src / 'plugins', wt / 'plugins')
    shutil.copytree(worktree_src / 'config', wt / 'config')
    (wt / 'agents').symlink_to((worktree_src / 'agents').resolve())
    wt_scripts = wt / 'scripts'
    wt_scripts.mkdir()
    for entry in sorted((worktree_src / 'scripts').iterdir()):
        if entry.name == '__pycache__' or entry.name.startswith('test_'):
            continue
        if entry.is_file() and entry.suffix in ('.py', '.sh'):
            shutil.copy2(entry, wt_scripts / entry.name)
        else:
            (wt_scripts / entry.name).symlink_to(entry.resolve())

    # Uncommitted dirty edit inside the isolated checkout (no .published-source.json anywhere in wt).
    prose_plugin = wt / 'plugins/readable-prose.ts'
    prose_plugin.write_text(
        prose_plugin.read_text(encoding='utf-8') + '\n// dirty checkout-local candidate marker\n',
        encoding='utf-8',
    )

    fake_home = tmp_path / 'home'
    (fake_home / '.opencode/bin').mkdir(parents=True)
    (fake_home / '.opencode/bin/opencode').symlink_to(real_binary)
    (fake_home / '.config/opencode').mkdir(parents=True)

    # Prepend a test-local systemctl stub on PATH (conftest's documented seam; keeps the conftest
    # sudo/systemctl isolation shim behind it and never reaches real /usr/bin/systemctl).
    fake_bin = tmp_path / 'fake-bin'
    fake_bin.mkdir()
    fake_systemctl = fake_bin / 'systemctl'
    fake_systemctl.write_text(
        '#!/bin/sh\n'
        'if [ "$#" -ne 2 ] || [ "$1" != "--user" ] || [ "$2" != "show-environment" ]; then\n'
        '  printf \'unexpected systemctl invocation in test_opencode_server: %s\\n\' "$*" >&2\n'
        '  exit 126\n'
        'fi\n'
        'printf \'PATH=/usr/local/bin:/usr/bin:/bin\\nLANG=C.UTF-8\\n\'\n',
        encoding='utf-8',
    )
    fake_systemctl.chmod(0o755)

    run_env = {k: v for k, v in os.environ.items() if k not in ('PYTHONPATH', 'AGY_SCRIPTS')}
    run_env['HOME'] = str(fake_home)
    run_env['PATH'] = (
        f"{fake_bin}{os.pathsep}{run_env['PATH']}"
        if run_env.get('PATH')
        else str(fake_bin)
    )

    port = _free_ephemeral_port()
    proc = subprocess.run(
        ['bash', str(wt_scripts / 'restart_oc_server.sh'), '--check', '--port', str(port), '--json'],
        cwd=str(wt),
        env=run_env,
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert proc.returncode == 0, f'stdout:\n{proc.stdout}\nstderr:\n{proc.stderr}'
    assert 'Config check: the candidate config loads cleanly' in proc.stdout
    json_lines = [line for line in proc.stdout.splitlines() if line.strip().startswith('{')]
    assert json_lines and json.loads(json_lines[-1])['outcome'] == 'dry_run'
    assert not (wt / '.published-source.json').exists()
    assert list((fake_home / '.config/opencode').iterdir()) == []

    # Negative check: breaking a dirty plugin file in wt must fail --check cleanly.
    prose_plugin.write_text('export const broken_syntax = ;;;\n', encoding='utf-8')
    bad_port = _free_ephemeral_port()
    bad = subprocess.run(
        ['bash', str(wt_scripts / 'restart_oc_server.sh'), '--check', '--port', str(bad_port)],
        cwd=str(wt),
        env=run_env,
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert bad.returncode == 1, f'expected failure on broken plugin; stdout:\n{bad.stdout}\nstderr:\n{bad.stderr}'
    assert 'failed to load plugin' in (bad.stdout + bad.stderr)
    assert not (wt / '.published-source.json').exists()


if __name__ == '__main__':
    unittest.main()
