"""Offline regressions for the scoped retired bodies and transport changes."""
from pathlib import Path
import json

from claude_headless import root_search


def test_root_setting_ignores_ambient_override(tmp_path, monkeypatch):
    config = tmp_path / 'roots.json'
    config.write_text(json.dumps({'extra_roots': ['/tracked']}))
    monkeypatch.setenv('ROOT_SEARCH_GUARD_ROOTS', '/ambient')
    assert root_search.configured_roots(config=config) == ['/tracked']


def test_explicit_roots_and_syntactic_doubt_remain_supported():
    env = root_search.Env(home='/home/test', extra_roots=['/tracked'], is_repo=lambda p: False, listdir=lambda p: [])
    assert root_search.judge('shell', {'command': 'grep -r needle /tracked'}, '/work', env=env)
    assert root_search.judge('shell', {'command': 'grep -r needle "$UNKNOWN"'}, '/work', env=env) is None


def test_retired_pack_bodies_are_absent():
    import oc_pack
    for name in ('send', 'run_ended', 'wait_idle', 'warm'):
        assert not hasattr(oc_pack, name)


def test_retired_native_state_and_polling_are_absent():
    from claude_headless import controls
    for name in ('dispatch_control', 'await_control', 'mcp_control', 'ensure_workflowy_ready',
                 'open_unverified', 'escalate_control_incident', '_deferred', '_durable', '_record', '_record_update'):
        assert not hasattr(controls, name)
