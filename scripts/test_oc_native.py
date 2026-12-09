#!/usr/bin/env python3
"""oc_native: the one reading of open runtime-compatibility items — its locked six-key shape, the service item's
accounted set, `unread`, the inventory item, and the two commands. Run: bash scripts/run_tests.sh
scripts/test_oc_native.py
"""
import json
import hashlib
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent
REPO = HERE.parent
sys.path.insert(0, str(HERE))
import native_surface  # noqa: E402
import oc_native  # noqa: E402
import service_env  # noqa: E402

MANAGER = {'HOME': '/home/someone', 'PATH': '/usr/bin:/bin', 'LANG': 'C.UTF-8'}
HOST_PID = 4242


@pytest.fixture(autouse=True)
def _no_host_binaries(tmp_path, monkeypatch):
    """No test hashes a real installed binary or writes the real state folder."""
    monkeypatch.setenv('XDG_STATE_HOME', str(tmp_path / 'xdg'))
    monkeypatch.setattr(oc_native, 'BINARY_PATHS', {})


def inject(monkeypatch, *, environ=None, manager=MANAGER, health=None, pid=HOST_PID, service='claude-host',
           surface=None):
    """Every source of a reading, injected: no live host, no manager, no /proc."""
    monkeypatch.setattr(oc_native, '_load_inventory', lambda: surface or native_surface)
    if manager is None:
        def unreadable():
            raise OSError('no user manager')
        monkeypatch.setattr(oc_native, '_read_manager', unreadable)
    else:
        monkeypatch.setattr(oc_native, '_read_manager', lambda: dict(manager))
    monkeypatch.setattr(oc_native, '_service_pids',
                        lambda host_health: {service: pid} if pid else {})
    held = environ or {}

    def read_environ(pid_):
        if isinstance(held, Exception):
            raise held
        return dict(held)

    monkeypatch.setattr(oc_native, '_read_proc_environ', read_environ)
    if health is None:
        health = {'host_pid': HOST_PID}  # no native_surface key: the host cannot serve its register until V2a
    return oc_native.reading(host_health=health, now=1765195260.0)


def test_the_reading_has_exactly_the_locked_six_keys():
    value = oc_native.reading(host_health={'native_surface': {'inventory': 'x'}}, now=1234.0)
    assert set(value) == {'schema', 'at', 'inventory', 'items', 'unread', 'runtimes'}
    assert value['schema'] == 1 and value['at'] == 1234.0 and value['runtimes'] == {}
    assert isinstance(value['items'], list) and isinstance(value['unread'], list)


def test_a_service_holding_only_accounted_names_has_no_item(monkeypatch):
    accounted = {'HOME': '/h', 'PATH': '/usr/bin', 'TERM': 'xterm', 'CLAUDE_HOST_READER_QUERIES': '1',
                 'PWD': '/', 'SHLVL': '1', '_': '/usr/bin/python3'}
    value = inject(monkeypatch, environ=accounted)
    assert value['items'] == []
    assert value['unread'] == ['host:native_surface']  # until V2a serves health.native_surface


def test_a_service_item_counts_its_unaccounted_and_runtime_names(monkeypatch):
    held = {'HOME': '/h', 'PATH': '/usr/bin', 'TERM': 'xterm', 'CLAUDE_HOST_READER_QUERIES': '1',
            'HOSTTYPE': 'x86_64', 'NAME': 'box', 'CLAUDE_CODE_FUTURE': 'x', 'AI_AGENT': 'a', 'FOO': 'f'}
    value = inject(monkeypatch, environ=held)
    assert [item['key'] for item in value['items']] == ['service:claude-host']
    item = value['items'][0]
    assert item['kind'] == 'service' and item['pid'] == HOST_PID
    assert item['unaccounted'] == 5  # HOSTTYPE, NAME, CLAUDE_CODE_FUTURE, AI_AGENT, FOO
    assert item['agent_names'] == 2  # AI_AGENT and CLAUDE_CODE_FUTURE; a declared starter/own name is never counted
    assert item['names'] == ['AI_AGENT', 'CLAUDE_CODE_FUTURE', 'FOO', 'HOSTTYPE', 'NAME']
    assert 'AI_AGENT' in item['say'] or str(HOST_PID) in item['say']


def test_the_names_list_is_sorted_and_capped_without_a_sentinel(monkeypatch):
    held = {f'FOO_{index:02d}': 'x' for index in range(25)}
    value = inject(monkeypatch, environ=held)
    names = value['items'][0]['names']
    assert names == sorted(names) and len(names) == 20 and '…' not in names
    assert value['items'][0]['unaccounted'] == 25


# ------------------------------------------------ each running service is judged against its own declaration (F1)

@pytest.mark.parametrize('service,leaked,agent_name', [
    ('claude-host', 'OPENCODE_PTY_HANDOFF', True),      # opencode.own, and a runtime namespace
    ('claude-host', 'CLAUDE_HISTORY_ROOT', True),       # manager-app.starter, and a runtime namespace
    ('opencode', 'CLAUDE_HOST_READER_QUERIES', True),   # claude-host.starter
    ('manager-app', 'UV_PROJECT_ENVIRONMENT', False),   # opencode.own, no runtime prefix at all
])
def test_a_name_declared_only_for_another_service_is_unaccounted(monkeypatch, service, leaked, agent_name):
    """A union of all four declarations hides every one of these leaks; a service's own declaration does not."""
    value = inject(monkeypatch, environ={'HOME': '/h', 'PATH': '/usr/bin', leaked: 'x'}, service=service)
    assert [item['key'] for item in value['items']] == [f'service:{service}']
    item = value['items'][0]
    assert item['names'] == [leaked] and item['unaccounted'] == 1
    assert item['agent_names'] == (1 if agent_name else 0)
    assert (native_surface.env_runtime(leaked) is not None) is agent_name


def test_a_service_own_declared_runtime_name_is_accounted_and_never_an_agent_name(monkeypatch):
    """The positive control: `CLAUDE_HOST_READER_QUERIES` is claude-host's own declared name, so it is no item."""
    value = inject(monkeypatch, environ={'HOME': '/h', 'PATH': '/usr/bin', 'CLAUDE_HOST_READER_QUERIES': '1'},
                   service='claude-host')
    assert value['items'] == []


def test_a_service_the_inventory_does_not_declare_is_unread_not_judged(monkeypatch):
    """A missing `[service.<name>]` makes the inventory unread for that look; the service is never judged against
    the other three declarations."""
    real = native_surface.service

    def service(name):
        if name == 'opencode':
            raise KeyError(name)
        return real(name)

    monkeypatch.setattr(native_surface, 'service', service)
    value = inject(monkeypatch, environ={'FOO': 'f'}, service='opencode')
    assert 'inventory' in value['unread'] and 'service:opencode' not in value['unread']
    assert value['items'] == []


@pytest.mark.parametrize('service,display', [('claude-host', 'The Claude host'), ('opencode', 'The OpenCode service'),
                                             ('payload-proxy', 'The payload proxy'), ('manager-app', 'The Manager App')])
def test_each_service_has_its_own_sentence(monkeypatch, service, display):
    value = inject(monkeypatch, environ={'FOO': 'f'}, service=service)
    assert value['items'][0]['key'] == f'service:{service}'
    assert value['items'][0]['say'].startswith(display)


def test_an_unreadable_host_is_unread_not_absent(monkeypatch):
    def broken():
        raise OSError('no host')
    monkeypatch.setattr(oc_native, '_load_inventory', lambda: native_surface)
    monkeypatch.setattr(oc_native, '_read_manager', lambda: dict(MANAGER))
    monkeypatch.setattr(oc_native, '_fetch_host_health', broken)
    monkeypatch.setattr(oc_native, '_service_pids', lambda host_health: {})
    value = oc_native.reading(now=1.0)
    assert value['unread'] == ['host']


def test_a_host_without_its_register_is_unread_until_v2a(monkeypatch):
    value = inject(monkeypatch, environ={}, health={'host_pid': HOST_PID})
    assert 'host:native_surface' in value['unread']


def host_health(*, unknown=(), overflow=0, inventory=None):
    return {'host_pid': HOST_PID, 'native_surface': {
        'inventory': native_surface.revision() if inventory is None else inventory,
        'unknown': list(unknown), 'overflow': {'count': overflow}}}


def test_the_host_register_opens_items_the_inventory_lacks(monkeypatch):
    """P5 §7.1: a key in health.native_surface.unknown is one unknown item, its source the host."""
    item = next(i for i in inject(monkeypatch, environ={}, health=host_health(unknown=[{
        'key': 'claude/frame_type/future', 'runtime': 'claude', 'surface': 'frame_type', 'name': 'future',
        'effect': 'holds_settlement', 'first_at': 1.0, 'last_at': 2.0, 'count': 3,
        'first_session': 'cc-1', 'versions': ['2.1.340']}]))['items'] if i['kind'] == 'unknown')
    assert item['key'] == 'unknown:claude/frame_type/future' and item['source'] == 'host'
    assert item['effect'] == 'holds_settlement' and item['count'] == 3 and item['versions'] == ['2.1.340']
    assert item['first_at'] == 1.0 and 'future' in item['say']



def test_the_hosts_item_wins_over_a_verdict_sighting_of_the_same_key(monkeypatch, tmp_path):
    pin_artifact(monkeypatch, tmp_path, 'claude', verdict={
        'state': 'items', 'version': '9.9.9', 'at': '2026-12-08T00:00:00Z',
        'items': [{'surface': 'frame_type', 'name': 'future', 'change': 'new', 'check': 'session_lists'}]})
    items = [i for i in inject(monkeypatch, environ={}, health=host_health(unknown=[{
        'key': 'claude/frame_type/future', 'runtime': 'claude', 'surface': 'frame_type', 'name': 'future',
        'effect': 'holds_settlement', 'first_at': 1.0, 'last_at': 1.0, 'count': 1,
        'first_session': 'cc-1', 'versions': []}]))['items'] if i['key'] == 'unknown:claude/frame_type/future']
    assert len(items) == 1 and items[0]['source'] == 'host'


def test_a_reviewed_blocking_name_waits_for_the_hosts_next_restart(monkeypatch):
    known = {'key': 'claude/system_subtype/status', 'runtime': 'claude', 'surface': 'system_subtype',
             'name': 'status', 'effect': 'refuses_collection', 'first_at': 1.0, 'last_at': 2.0, 'count': 1,
             'first_session': 'cc-1', 'versions': []}
    waited = next(i for i in inject(monkeypatch, environ={},
                                    health=host_health(unknown=[known], inventory='000000000000'))['items']
                  if i['kind'] == 'unknown')
    assert "reviewed; takes effect at the host's next warm restart" in waited['say']
    # The same name and effect at the host's own revision: nothing waits, so nothing is open.
    assert [i for i in inject(monkeypatch, environ={}, health=host_health(unknown=[known]))['items']
            if i['kind'] == 'unknown'] == []
    # A non-blocking effect on a name the inventory knows, at a stale revision: nothing waits on a restart.
    recorded = {**known, 'effect': 'recorded'}
    assert [i for i in inject(monkeypatch, environ={}, health=host_health(unknown=[recorded],
                                                                        inventory='000000000000'))['items']
            if i['kind'] == 'unknown'] == []


def test_an_overflowed_host_register_is_one_overflow_item(monkeypatch):
    item = next(i for i in inject(monkeypatch, environ={}, health=host_health(overflow=2))['items']
                if i['kind'] == 'overflow')
    assert item['key'] == 'overflow:host' and item['count'] == 2 and 'restart' in item['say']
    assert [i for i in inject(monkeypatch, environ={}, health=host_health(overflow=0))['items']
            if i['kind'] == 'overflow'] == []


def test_a_host_item_carries_no_environment_value(monkeypatch):
    """NP8: names only, never a value, even when the host's own record were to carry one."""
    marker = 'planted-value-4f19'
    item = next(i for i in inject(monkeypatch, environ={}, health=host_health(unknown=[{
        'key': 'claude/env/FUTURE_X', 'runtime': 'claude', 'surface': 'env', 'name': 'FUTURE_X',
        'effect': 'dropped', 'first_at': 1.0, 'last_at': 1.0, 'count': 1, 'first_session': 'cc-1',
        'versions': [], 'value': marker}]))['items'] if i['kind'] == 'unknown')
    assert marker not in json.dumps(item)


def test_an_unreadable_manager_judges_no_service(monkeypatch):
    value = inject(monkeypatch, environ={'FOO': 'f'}, manager=None)
    assert value['unread'] == ['host:native_surface', 'manager']
    assert value['items'] == []


def test_an_unreadable_proc_entry_names_its_service(monkeypatch):
    value = inject(monkeypatch, environ=PermissionError('denied'))
    assert value['unread'] == ['host:native_surface', 'service:claude-host']
    assert value['items'] == []


def test_an_inventory_that_does_not_load_is_one_inventory_item_and_skips_services(monkeypatch):
    def broken():
        raise native_surface.InventoryError('native_surface.toml: bad')
    monkeypatch.setattr(oc_native, '_load_inventory', broken)
    monkeypatch.setattr(oc_native, '_read_manager', lambda: dict(MANAGER))
    monkeypatch.setattr(oc_native, '_service_pids', lambda host_health: {'claude-host': HOST_PID})
    value = oc_native.reading(host_health={}, now=2.0)
    assert value['inventory'] is None
    assert [item['kind'] for item in value['items']] == ['inventory']
    assert value['items'][0]['key'] == 'inventory' and value['items'][0]['error'] == 'InventoryError'
    assert 'bad' in value['items'][0]['say']


def test_another_inventory_failure_is_re_raised(monkeypatch):
    def broken():
        raise ValueError('not ours')
    monkeypatch.setattr(oc_native, '_load_inventory', broken)
    with pytest.raises(ValueError):
        oc_native.reading(host_health={}, now=2.0)


def test_items_and_unread_are_sorted_and_deduplicated(monkeypatch):
    monkeypatch.setattr(oc_native, '_load_inventory', lambda: native_surface)
    monkeypatch.setattr(oc_native, '_read_manager', lambda: dict(MANAGER))
    monkeypatch.setattr(oc_native, '_service_pids', lambda host_health: {'opencode': 7, 'claude-host': 9})
    monkeypatch.setattr(oc_native, '_read_proc_environ', lambda pid: {'FOO': 'f'})
    value = oc_native.reading(host_health={}, now=3.0)
    assert [item['key'] for item in value['items']] == ['service:claude-host', 'service:opencode']


# ------------------------------------------------------------------------------------ the service that reads clean

def test_a_service_started_on_the_built_environment_has_no_item(monkeypatch):
    """The scratch process is a real one: its /proc entry is read exactly as a live service's would be."""
    service = 'payload-proxy'
    built = service_env.service_environment(service, starter=dict(os.environ))
    process = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)'], env=built.env)
    try:
        monkeypatch.setattr(oc_native, '_load_inventory', lambda: native_surface)
        monkeypatch.setattr(oc_native, '_read_manager', service_env._read_manager_env)
        monkeypatch.setattr(oc_native, '_service_pids', lambda host_health: {service: process.pid})
        value = oc_native.reading(host_health={}, now=4.0)
        assert [item for item in value['items'] if item['kind'] == 'service'] == [], value['items']
    finally:
        process.kill()
        process.wait(timeout=30)


# ------------------------------------------------------------------------------------------------- the commands

def test_status_exits_zero_whenever_it_produces_a_reading(monkeypatch, capsys):
    inject(monkeypatch, environ={'FOO': 'f', 'CLAUDE_CODE_FUTURE': 'x'})
    assert oc_native.main(['status']) == 0
    text = capsys.readouterr().out
    assert 'Runtime compatibility:' in text and 'service:claude-host' in text
    assert oc_native.main(['status', '--json']) == 0
    value = json.loads(capsys.readouterr().out)
    assert set(value) == {'schema', 'at', 'inventory', 'items', 'unread', 'runtimes'}
    assert value['items'][0]['key'] == 'service:claude-host'


def test_status_exits_one_only_on_a_crash_that_prevented_a_reading(monkeypatch, capsys):
    def broken(**kwargs):
        raise RuntimeError('boom')
    monkeypatch.setattr(oc_native, 'reading', broken)
    assert oc_native.main(['status']) == 1
    assert 'RuntimeError: boom' in capsys.readouterr().err


def test_an_unknown_command_or_flag_is_refused(monkeypatch, capsys):
    assert oc_native.main(['nonsense']) == 2
    assert oc_native.main(['status', '--wat']) == 2
    assert 'usage:' in capsys.readouterr().err


def test_probe_names_what_nothing_accounts_for(monkeypatch, capsys):
    monkeypatch.setattr(oc_native, '_load_inventory', lambda: native_surface)
    monkeypatch.setattr(oc_native, '_read_manager', lambda: dict(MANAGER, FIXTURE_DECLARED='x'))
    monkeypatch.setenv('FIXTURE_DECLARED', 'x')  # a manager name: accounted for
    monkeypatch.setenv('FOO_SESSION_TOKEN', 'x')  # no known prefix: unaccounted, and clearly named
    monkeypatch.setenv('CLAUDE_CODE_FUTURE', 'x')  # a runtime namespace: unaccounted and an agent name
    monkeypatch.setenv('UV_PROJECT_ENVIRONMENT', '.venv-fixture')  # declared `own` of opencode: accounted for
    value = oc_native.probe()
    assert 'FOO_SESSION_TOKEN' in value['unaccounted'] and 'CLAUDE_CODE_FUTURE' in value['unaccounted']
    assert 'FIXTURE_DECLARED' not in value['unaccounted']
    assert 'UV_PROJECT_ENVIRONMENT' not in value['unaccounted']
    for accounted in ('HOME', 'PATH', 'PWD', 'SHLVL', '_'):
        assert accounted not in value['unaccounted']
    assert 'CLAUDE_CODE_FUTURE' in value['agent_names']
    assert all(native_surface.env_runtime(name) is not None for name in value['agent_names'])
    assert oc_native.main(['probe']) == 0
    printed = capsys.readouterr().out.splitlines()
    assert 'FOO_SESSION_TOKEN' in printed and 'FIXTURE_DECLARED' not in printed
    assert oc_native.main(['probe', '--json']) == 0
    assert 'unaccounted' in json.loads(capsys.readouterr().out)


def test_probe_warns_and_uses_the_base_when_the_manager_is_unreadable(monkeypatch, capsys):
    monkeypatch.setattr(oc_native, '_load_inventory', lambda: native_surface)

    def unreadable():
        raise OSError('no manager')
    monkeypatch.setattr(oc_native, '_read_manager', unreadable)
    monkeypatch.setenv('FOO_SESSION_TOKEN', 'x')
    value = oc_native.probe()
    assert 'FOO_SESSION_TOKEN' in value['unaccounted']
    assert 'HOME' not in value['unaccounted']
    assert 'user manager is unreadable' in capsys.readouterr().err


# ------------------------------------------------- installed artifacts, verdicts and checks (V3)

class KnowingInventory:
    """native_surface, plus a test's extra known names and consumed/set entries."""

    def __init__(self, *, known=(), consumed=()):
        self.known_names = set(known)
        self.consumed = set(consumed)

    def known(self, runtime, surface, name):
        return name in self.known_names or native_surface.known(runtime, surface, name)

    def names(self, runtime, surface, status=None):
        base = native_surface.names(runtime, surface, status)
        if status in ('consumed', 'set'):
            base = base | (self.consumed if status == 'consumed' else set())
        return base

    def env_runtime(self, name):
        return native_surface.env_runtime(name)

    def service(self, name):
        return native_surface.service(name)

    def revision(self):
        return 'knowing'


def pin_artifact(monkeypatch, tmp_path, runtime='claude', *, data=b'#!/bin/sh\nfixture\n', verdict=None):
    """A fixture binary the reading judges, with an optional verdict for exactly its bytes."""
    binary = tmp_path / f'{runtime}-bin'
    binary.write_bytes(data)
    monkeypatch.setitem(oc_native.BINARY_PATHS, runtime, binary)
    if verdict is not None:
        state = oc_native._state_root()
        state.mkdir(parents=True, exist_ok=True)
        sha = hashlib.sha256(data).hexdigest()
        verdict = {'schema': 1, 'runtime': runtime, 'binary': {'path': str(binary), 'sha256': sha},
                   'items': [], 'checks': [], **verdict}
        (state / f"check-{runtime}-{sha[:12]}.json").write_text(json.dumps(verdict))
    return binary


def test_runtimes_name_each_installed_binary_and_its_verdict(monkeypatch, tmp_path):
    binary = pin_artifact(monkeypatch, tmp_path, 'claude', verdict={
        'state': 'items', 'version': '9.9.9', 'at': '2026-12-08T00:00:00Z',
        'items': [{'surface': 'env', 'name': 'CLAUDE_FUTURE_X', 'change': 'new', 'check': 'session_lists'}]})
    value = inject(monkeypatch, environ={})
    sha12 = hashlib.sha256(binary.read_bytes()).hexdigest()[:12]
    assert value['runtimes']['claude'] == {'version': '9.9.9', 'sha12': sha12, 'verdict': 'items',
                                           'checked_at': '2026-12-08T00:00:00Z'}
    assert [item for item in value['items'] if item['kind'] == 'check'] == []


def test_the_check_item_judges_unchecked_running_failed_to_run_and_inconclusive(monkeypatch, tmp_path):
    binary = pin_artifact(monkeypatch, tmp_path, 'claude')
    sha12 = hashlib.sha256(binary.read_bytes()).hexdigest()[:12]
    monkeypatch.setattr(oc_native, '_unit_active', lambda runtime, sha: False)
    monkeypatch.setattr(oc_native, '_check_started', lambda runtime, sha: False)
    item = next(i for i in inject(monkeypatch, environ={})['items'] if i['kind'] == 'check')
    assert item['key'] == 'check:claude' and item['state'] == 'unchecked' and item['sha12'] == sha12
    monkeypatch.setattr(oc_native, '_unit_active', lambda runtime, sha: True)
    assert next(i for i in inject(monkeypatch, environ={})['items'] if i['kind'] == 'check')['state'] == 'running'
    monkeypatch.setattr(oc_native, '_unit_active', lambda runtime, sha: False)
    monkeypatch.setattr(oc_native, '_check_started', lambda runtime, sha: True)
    assert next(i for i in inject(monkeypatch, environ={})['items']
                if i['kind'] == 'check')['state'] == 'failed_to_run'
    pin_artifact(monkeypatch, tmp_path, 'claude', verdict={'state': 'inconclusive', 'version': '9.9.9',
                                                          'at': '2026-12-08T00:00:00Z'})
    item = next(i for i in inject(monkeypatch, environ={})['items'] if i['kind'] == 'check')
    assert item['state'] == 'inconclusive'


def test_row_memory_reads_the_locked_engine_check_schema(monkeypatch, tmp_path):
    binary = pin_artifact(monkeypatch, tmp_path, 'claude')
    sha12 = hashlib.sha256(binary.read_bytes()).hexdigest()[:12]
    monkeypatch.setattr(oc_native, '_unit_active', lambda runtime, sha: False)
    engine = tmp_path / 'xdg/opencode-companion/engine'
    engine.mkdir(parents=True)

    def memory(payload):
        (engine / 'engine-check.json').write_text(json.dumps(payload) if not isinstance(payload, str) else payload)
        return next(i for i in inject(monkeypatch, environ={})['items'] if i['kind'] == 'check')['state']

    assert memory({'native-surface': {'check_started': {'claude': {'sha12': sha12, 'at': '2026-12-08T00:00:00Z'}}}}) \
        == 'failed_to_run'
    assert memory({'native-surface': {'check_started': {'claude': {sha12: '2026-12-08T00:00:00Z'}}}}) \
        == 'failed_to_run'
    assert memory({'native-surface': {'check_started': {'claude': {'sha12': '0' * 12}}}}) == 'unchecked'
    assert memory('{not json') == 'unchecked'


def test_verdict_unknown_names_open_until_the_inventory_knows_them(monkeypatch, tmp_path):
    pin_artifact(monkeypatch, tmp_path, 'claude', verdict={
        'state': 'items', 'version': '9.9.9', 'at': '2026-12-08T00:00:00Z',
        'items': [{'surface': 'env', 'name': 'CLAUDE_FUTURE_X', 'change': 'new', 'check': 'session_lists'}]})
    item = next(i for i in inject(monkeypatch, environ={})['items'] if i['kind'] == 'unknown')
    assert item['key'] == 'unknown:claude/env/CLAUDE_FUTURE_X'
    assert item['source'] == 'verdict' and item['effect'] == 'review' and item['count'] == 1
    assert item['versions'] == ['9.9.9'] and item['first_at'] == '2026-12-08T00:00:00Z'
    assert 'CLAUDE_FUTURE_X' in item['say']
    assert [i for i in inject(monkeypatch, environ={},
                              surface=KnowingInventory(known={'CLAUDE_FUTURE_X'}))['items']
            if i['kind'] == 'unknown'] == []


def test_verdict_missing_names_require_a_consumed_or_set_entry(monkeypatch, tmp_path):
    for name, expected in (('CLAUDE_CODE_SESSION_ID', False), ('CLAUDE_CONSUMED_FIXTURE', True)):
        pin_artifact(monkeypatch, tmp_path, 'claude', verdict={
            'state': 'items', 'version': '9.9.9', 'at': '2026-12-08T00:00:00Z',
            'items': [{'surface': 'env', 'name': name, 'change': 'missing', 'check': 'cli_flags'}]})
        missing = [i for i in inject(monkeypatch, environ={},
                                     surface=KnowingInventory(consumed={'CLAUDE_CONSUMED_FIXTURE'}))['items']
                   if i['kind'] == 'missing']
        assert bool(missing) is expected
        if expected:
            assert missing[0]['key'] == f'missing:claude/env/{name}' and missing[0]['source'] == 'verdict'


def test_review_writes_a_packet_and_prints_the_fixed_prompt(monkeypatch, tmp_path, capsys):
    pin_artifact(monkeypatch, tmp_path, 'claude', verdict={
        'state': 'items', 'version': '9.9.9', 'at': '2026-12-08T00:00:00Z', 'mode': 'static',
        'items': [{'surface': 'env', 'name': 'CLAUDE_FUTURE_X', 'change': 'new', 'check': 'session_lists'}],
        'checks': [{'id': 'namespace_literals', 'state': 'ok', 'coverage': 'x', 'found': [],
                    'review': [{'surface': 'env', 'name': 'CLAUDE_REVIEW_Y', 'change': 'new',
                                'evidence': 'embedded'}]}]})
    assert oc_native.main(['review', 'claude']) == 0
    out = capsys.readouterr().out
    state = oc_native._state_root()
    (packet,) = state.glob('review-claude-*.txt')
    text = packet.read_text()
    assert 'runtime: claude' in text and 'current: 9.9.9' in text and 'verdict: items' in text
    assert '- claude/env/CLAUDE_FUTURE_X' in text and 'check session_lists' in text
    assert '- claude/env/CLAUDE_REVIEW_Y' in text and 'check namespace_literals' in text
    assert '[surface.claude.env]' in text
    assert str(packet) in out
    doc = (REPO / 'docs/native-surface.md').read_text(encoding='utf-8')
    start = doc.find('## Fixed review prompt')
    block = doc[doc.find('```', start):doc.find('\n```', doc.find('```', start) + 3) + 4]
    assert block in out
    # A runtime without a verdict or without a binary exits 1 and writes no packet.
    state.mkdir(parents=True, exist_ok=True)
    for path in state.glob('check-claude-*.json'):
        path.unlink()
    assert oc_native.main(['review', 'claude']) == 1
    monkeypatch.setattr(oc_native, 'BINARY_PATHS', {})
    assert oc_native.main(['review', 'claude']) == 1
    assert oc_native.main(['review', 'nope']) == 1


def test_artifact_record_hashes_only_when_the_fingerprint_changes(monkeypatch, tmp_path):
    binary = pin_artifact(monkeypatch, tmp_path, 'claude')
    calls = []
    real = oc_native._sha256
    monkeypatch.setattr(oc_native, '_sha256', lambda path: (calls.append(path), real(path))[1])
    first = oc_native.artifact_record('claude')
    assert len(calls) == 1 and first['sha12'] == first['sha256'][:12]
    second = oc_native.artifact_record('claude')
    assert len(calls) == 1 and second == first
    binary.write_bytes(b'#!/bin/sh\ndifferent bytes\n')
    third = oc_native.artifact_record('claude')
    assert len(calls) == 2 and third['sha256'] != first['sha256']


def test_unread_names_a_broken_artifacts_cache_and_a_broken_verdict(monkeypatch, tmp_path):
    binary = pin_artifact(monkeypatch, tmp_path, 'claude')
    state = oc_native._state_root()
    state.mkdir(parents=True, exist_ok=True)
    (state / 'artifacts.json').write_text('{nope')
    assert 'artifacts' in inject(monkeypatch, environ={})['unread']
    sha12 = hashlib.sha256(binary.read_bytes()).hexdigest()[:12]
    (state / f'check-claude-{sha12}.json').write_text('{nope')
    assert 'verdict:claude' in inject(monkeypatch, environ={})['unread']


def write_opencode_verdict(state_root: Path, packages: Path, *, sha256: str, **fields) -> dict:
    """One `check-opencode-<tree sha12>.json`, keyed by a candidate source tree's digest (UP-19, §6.3)."""
    state_root.mkdir(parents=True, exist_ok=True)
    document = {'schema': 1, 'runtime': 'opencode', 'binary': {'path': str(packages), 'sha256': sha256},
                'items': [], 'checks': [], **fields}
    (state_root / f'check-opencode-{sha256[:12]}.json').write_text(json.dumps(document))
    return document


def test_a_clean_machine_turns_green_with_an_installed_opencode_binary(monkeypatch, tmp_path):
    """C10: OpenCode has no static binary check, so an installed binary with no UP-19 verdict is not an item."""
    pin_artifact(monkeypatch, tmp_path, 'claude', verdict={'state': 'clean', 'version': '9.9.9',
                                                          'at': '2026-12-08T00:00:00Z'})
    pin_artifact(monkeypatch, tmp_path, 'antigravity', verdict={'state': 'clean', 'version': '1.5.25',
                                                                'at': '2026-12-08T00:00:00Z'})
    opencode = pin_artifact(monkeypatch, tmp_path, 'opencode')
    value = inject(monkeypatch, environ={},
                   health={'host_pid': HOST_PID, 'native_surface': {'inventory': '3f9a1c0b7e21'}})
    assert value['items'] == []
    assert value['unread'] == []
    sha12 = hashlib.sha256(opencode.read_bytes()).hexdigest()[:12]
    assert value['runtimes']['opencode'] == {'version': None, 'sha12': sha12, 'verdict': 'none',
                                             'checked_at': None}
    assert value['runtimes']['claude']['verdict'] == 'clean'
    assert value['runtimes']['antigravity']['verdict'] == 'clean'


def test_an_opencode_source_tree_verdict_is_read_by_its_newest_file_and_is_no_item(monkeypatch, tmp_path):
    pin_artifact(monkeypatch, tmp_path, 'opencode')
    state = oc_native._state_root()
    write_opencode_verdict(state, tmp_path / 'packages', sha256='0' * 64, state='clean', version='candidate',
                           at='2026-12-08T00:00:00Z')
    assert oc_native.installed_verdict('opencode')['state'] == 'clean'
    value = inject(monkeypatch, environ={})
    assert [item for item in value['items'] if item['kind'] == 'check'] == []
    assert value['runtimes']['opencode']['verdict'] == 'clean'
    assert value['runtimes']['opencode']['version'] == 'candidate'


def test_an_opencode_tree_digest_verdict_surfaces_its_unknown_and_reviews_from_source(monkeypatch, tmp_path,
                                                                                      capsys):
    packages = tmp_path / 'packages'
    (packages / 'core/src').mkdir(parents=True)
    (packages / 'core/src/pty.ts').write_text('const env = {\n  OPENCODE_PTY_FIXTURE: "1",\n}\n')
    pin_artifact(monkeypatch, tmp_path, 'opencode')
    state = oc_native._state_root()
    write_opencode_verdict(state, packages, sha256='ab' * 32, state='items', version='candidate', mode='candidate',
                           at='2026-12-08T00:00:00Z',
                           items=[{'surface': 'env', 'name': 'OPENCODE_PTY_FIXTURE', 'change': 'new',
                                   'check': 'shell_names'}],
                           checks=[{'id': 'shell_names', 'required': False, 'state': 'found',
                                    'coverage': '1 assigned shell env name',
                                    'found': [{'surface': 'env', 'name': 'OPENCODE_PTY_FIXTURE',
                                               'change': 'new'}]}])
    verdict = oc_native.installed_verdict('opencode')
    assert verdict['state'] == 'items' and verdict['binary']['path'] == str(packages)
    value = inject(monkeypatch, environ={})
    assert [item['key'] for item in value['items'] if item['kind'] == 'unknown'] == \
        ['unknown:opencode/env/OPENCODE_PTY_FIXTURE']
    assert [item for item in value['items'] if item['kind'] == 'check'] == []
    assert oc_native.main(['review', 'opencode']) == 0
    (packet,) = state.glob('review-opencode-*.txt')
    text = packet.read_text()
    assert 'runtime: opencode' in text and 'current: candidate' in text and 'verdict: items' in text
    assert '- opencode/env/OPENCODE_PTY_FIXTURE' in text and 'check shell_names' in text
    assert 'artifact: core/src/pty.ts:' in text and 'OPENCODE_PTY_FIXTURE' in text
    assert 'previous: none' in text
    assert str(packet) in capsys.readouterr().out


def test_an_inconclusive_opencode_verdict_is_the_one_check_item_with_the_verdicts_sha12(monkeypatch, tmp_path):
    binary = pin_artifact(monkeypatch, tmp_path, 'opencode')
    state = oc_native._state_root()
    write_opencode_verdict(state, tmp_path / 'packages', sha256='cd' * 32, state='inconclusive', version='candidate',
                           at='2026-12-08T00:00:00Z')
    value = inject(monkeypatch, environ={})
    (item,) = [entry for entry in value['items'] if entry['kind'] == 'check']
    assert item['key'] == 'check:opencode' and item['state'] == 'inconclusive'
    assert item['sha12'] == 'cdcdcdcdcdcd'
    binary_sha12 = hashlib.sha256(binary.read_bytes()).hexdigest()[:12]
    assert binary_sha12 != item['sha12']
    assert value['runtimes']['opencode']['verdict'] == 'inconclusive'


# ------------------------------------------------ host-register review packets and review --apply

def test_review_omits_already_known_verdict_items_and_includes_host_register_unknowns(monkeypatch, tmp_path):
    pin_artifact(monkeypatch, tmp_path, 'claude', verdict={
        'state': 'items', 'version': '2.1.337', 'at': '2026-12-08T00:00:00Z', 'mode': 'static',
        'items': [
            {'surface': 'env', 'name': 'CLAUDE_CODE_SESSION_ID', 'change': 'new', 'check': 'session_lists'},
            {'surface': 'env', 'name': 'CLAUDE_FUTURE_UNREVIEWED', 'change': 'new', 'check': 'session_lists'},
        ]})
    health = host_health(unknown=[
        {'key': 'claude/readback_key/autoCompactEnabled', 'runtime': 'claude', 'surface': 'readback_key',
         'name': 'autoCompactEnabled', 'effect': 'recorded', 'versions': ['2.1.337'], 'count': 1},
        {'key': 'claude/readback_key/futureSettingKey', 'runtime': 'claude', 'surface': 'readback_key',
         'name': 'futureSettingKey', 'effect': 'recorded', 'versions': ['2.1.337'], 'count': 2},
    ])
    lines = []
    assert oc_native.review('claude', host_health=health, out=lines.append) == 0
    (packet,) = oc_native._state_root().glob('review-claude-*.txt')
    text = packet.read_text(encoding='utf-8')
    assert 'unclassified: 2' in text
    assert 'CLAUDE_CODE_SESSION_ID' not in text
    assert 'autoCompactEnabled\n' not in text
    assert '- claude/env/CLAUDE_FUTURE_UNREVIEWED' in text
    assert '- claude/readback_key/futureSettingKey · change new · check host:recorded · versions 2.1.337 · count 2' in text
    assert '[surface.claude.readback_key]' in text


def test_start_review_writes_one_batch_packet_and_launches_a_non_claude_inline_seat(monkeypatch, tmp_path):
    sample_reading = {
        'schema': 1, 'at': 10.0, 'inventory': '1aaa6826463e', 'unread': [], 'runtimes': {},
        'items': [
            {'key': 'unknown:claude/readback_key/futureA', 'kind': 'unknown', 'runtime': 'claude',
             'surface': 'readback_key', 'name': 'futureA', 'effect': 'recorded', 'source': 'host',
             'versions': ['2.1.337'], 'count': 1, 'say': 'unknown futureA'},
            {'key': 'unknown:claude/env/SHELL', 'kind': 'unknown', 'runtime': 'claude',
             'surface': 'env', 'name': 'SHELL', 'effect': 'review', 'source': 'verdict',
             'versions': ['2.1.337'], 'count': 1, 'say': 'unknown SHELL'},
            {'key': 'unknown:claude/system_subtype/status', 'kind': 'unknown', 'runtime': 'claude',
             'surface': 'system_subtype', 'name': 'status', 'effect': 'refuses_collection', 'source': 'host',
             'versions': ['2.1.337'], 'count': 1,
             'say': "claude/system_subtype/status (refuses_collection): reviewed; takes effect at the host's next warm restart."},
            {'key': 'service:opencode', 'kind': 'service', 'say': 'unaccounted'},
        ],
    }
    keys_file = tmp_path / 'batch.json'
    keys_file.write_text(json.dumps({'keys': ['unknown:claude/readback_key/futureA']}), encoding='utf-8')
    launched = []

    def fake_start(**kwargs):
        launched.append(kwargs)
        kwargs['first_message']('ses_review001')
        return 'ses_review001'

    result = oc_native.start_review(
        keys_file=keys_file, batch='deadbeef', state_root=tmp_path / 'ns',
        reader=lambda: sample_reading, is_busy=lambda sid: False, start_quick=fake_start, out=lambda _: None)
    assert result['state'] == 'started' and result['session'] == 'ses_review001'
    assert result['keys'] == ['unknown:claude/readback_key/futureA']
    assert result['agent'] == oc_native.DEFAULT_REVIEW_AGENT
    assert not keys_file.exists()
    assert len(launched) == 1
    call = launched[0]
    assert call['agent'] == 'quick-sol61-high' and call['socket'] is None and call['socket_result'] is False
    assert call['row'] == 'MGR_TOOL' and call['kind'] == 'seat' and call['lookup_conductor'] is False
    prompt = call['first_message']('ses_review001')
    assert 'ses_review001' in prompt and 'futureA' in prompt and 'SHELL' not in prompt
    assert 'do not touch Workflowy' in prompt and "for Dan's own good" in prompt
    packet = Path(result['packet'])
    assert packet.is_file() and 'claude/readback_key/futureA' in packet.read_text(encoding='utf-8')
    # While the previous review seat is still running, a second call starts nothing.
    busy = oc_native.start_review(
        state_root=tmp_path / 'ns', reader=lambda: sample_reading,
        is_busy=lambda sid: sid == 'ses_review001', start_quick=fake_start, out=lambda _: None)
    assert busy['state'] == 'busy' and busy['session'] == 'ses_review001' and len(launched) == 1


def test_start_review_dry_run_and_clean_and_cli_validation(monkeypatch, tmp_path):
    sample_reading = {
        'schema': 1, 'at': 10.0, 'inventory': '1aaa6826463e', 'unread': [], 'runtimes': {},
        'items': [{'key': 'unknown:claude/readback_key/futureA', 'kind': 'unknown', 'runtime': 'claude',
                   'surface': 'readback_key', 'name': 'futureA', 'effect': 'recorded', 'source': 'host',
                   'versions': ['2.1.337'], 'count': 1, 'say': 'unknown futureA'}],
    }
    dry = oc_native.start_review(
        state_root=tmp_path / 'ns', dry_run=True, reader=lambda: sample_reading,
        start_quick=lambda **kw: pytest.fail('dry run must start nothing'), out=lambda _: None)
    assert dry['state'] == 'dry_run' and dry['keys'] == ['unknown:claude/readback_key/futureA']
    assert not (tmp_path / 'ns').exists()
    clean = oc_native.start_review(
        keys=['unknown:claude/readback_key/absent'], state_root=tmp_path / 'ns', reader=lambda: sample_reading,
        is_busy=lambda sid: False, start_quick=lambda **kw: pytest.fail('clean must start nothing'), out=lambda _: None)
    assert clean['state'] == 'clean' and clean['keys'] == []
    assert oc_native.main(['review', '--apply', 'claude']) == 2
    assert oc_native.main(['review', '--dry-run', 'claude']) == 2
    refused_claude = oc_native.start_review(
        agent='quick-haiku55-high', state_root=tmp_path / 'ns', reader=lambda: sample_reading,
        is_busy=lambda sid: False, out=lambda _: None)
    assert refused_claude['state'] == 'error' and 'claude' in refused_claude['reason']
    refused_neon = oc_native.start_review(
        agent='quick-neon-xhigh', state_root=tmp_path / 'ns', reader=lambda: sample_reading,
        is_busy=lambda sid: False, out=lambda _: None)
    assert refused_neon['state'] == 'error' and 'antigravity' in refused_neon['reason']


def test_ascii_context_escapes_nul_and_control_bytes_so_packets_stay_plain_text(tmp_path):
    blob = tmp_path / 'fake.bin'
    blob.write_bytes(b'\x00\x01before\n\tMY_NATIVE_KEY\x00\x1f\x7f\xffafter')
    rendered = oc_native._ascii_context(blob, 'MY_NATIVE_KEY')
    assert 'MY_NATIVE_KEY' in rendered
    assert '\\x00' in rendered and '\\n' in rendered and '\\t' in rendered and '\\xff' in rendered
    assert all(32 <= ord(ch) <= 126 for ch in rendered)
