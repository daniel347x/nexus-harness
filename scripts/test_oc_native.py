#!/usr/bin/env python3
"""oc_native: the one reading of open runtime-compatibility items — its locked six-key shape, the service item's
accounted set, `unread`, the inventory item, and the two commands. Run: bash scripts/run_tests.sh
scripts/test_oc_native.py
"""
import json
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


def inject(monkeypatch, *, environ=None, manager=MANAGER, health=None, pid=HOST_PID, service='claude-host'):
    """Every source of a reading, injected: no live host, no manager, no /proc."""
    monkeypatch.setattr(oc_native, '_load_inventory', lambda: native_surface)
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
