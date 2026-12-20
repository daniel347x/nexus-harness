"""Launch-local Manager persona/tools regressions, without inference or account changes."""
import json

import pytest

from claude_headless import launch, manager
import workflowy_endpoint
from test_claude_headless_launch import build, pair, stage_workflowy_config


@pytest.fixture(autouse=True)
def _stage_workflowy_config(tmp_path, monkeypatch):
    cfg_path, _ = stage_workflowy_config(tmp_path)
    monkeypatch.setattr(workflowy_endpoint, 'DEFAULT_OPENCODE_CONFIG', cfg_path)


@pytest.mark.parametrize('role', ['manager', 'manager_sub'])
def test_manager_persona_tools_and_settings(tmp_path, role):
    result = build(tmp_path, role=role, environ={
        'WORKFLOWY_MCP_BEARER': 'inert', 'ENABLE_TOOL_SEARCH': 'true',
        'CLAUDE_CODE_MAX_MCP_DESCRIPTION_LENGTH': '1',
        'CLAUDE_CODE_DISABLE_BACKGROUND_TASKS': '1'})
    argv = result['argv']
    assert '--system-prompt-file' in argv and '--append-system-prompt-file' not in argv
    assert pair(argv, '--tools').split(',') == [
        'Bash', 'Read', 'Edit', 'Write', 'Grep', 'Glob', 'WebFetch', 'WebSearch', 'TaskStop']
    assert '--disable-slash-commands' in argv
    assert '--allowedTools' not in argv
    assert result['env']['ENABLE_TOOL_SEARCH'] == 'false'
    assert result['env']['CLAUDE_CODE_MAX_MCP_DESCRIPTION_LENGTH'] == '16384'
    assert result['profile']['attribution'] == {'commit': '', 'pr': ''}
    assert result['profile']['includeGitInstructions'] is False
    assert 'CLAUDE_CODE_DISABLE_BACKGROUND_TASKS' not in result['env']


@pytest.mark.parametrize('role', ['manager', 'manager_sub', 'conductor', 'worker', 'helper', 'base'])
def test_every_role_keeps_edit_and_web_tools_without_permission_preapproval(tmp_path, role):
    result = build(tmp_path, role=role)
    tools = pair(result['argv'], '--tools').split(',')
    assert {'Edit', 'Write', 'WebFetch', 'WebSearch'} <= set(tools)
    assert '--allowedTools' not in result['argv']
    assert 'Agent' not in tools and 'SendMessage' not in tools and 'Monitor' not in tools


def test_policy_can_switch_back_per_role_and_resume_keeps_original(tmp_path, monkeypatch):
    config = tmp_path / 'roles.json'
    config.write_text(json.dumps({'default': {
        'system_prompt_mode': 'append', 'tools': 'default', 'disable_skills': False},
        'manager': {'system_prompt_mode': 'replace', 'tools': ['Bash'], 'disable_skills': True}}))
    monkeypatch.setattr(launch, 'ROLE_POLICY_PATH', config)
    old, new, fresh = [tmp_path / name for name in ('old', 'new', 'fresh')]
    for p in (old, new, fresh):
        p.mkdir()
    first = build(old, role='manager')
    (old / 'launch.json').write_text(json.dumps(first['safe']))
    config.write_text(json.dumps({'default': {
        'system_prompt_mode': 'append', 'tools': 'default', 'disable_skills': False}}))
    second = build(new, role='manager', resume=True, snapshot_source=str(old))
    assert second['safe']['role_policy'] == first['safe']['role_policy']
    assert '--system-prompt-file' in second['argv']
    assert '--append-system-prompt-file' in build(fresh, role='manager')['argv']


def test_pre_policy_resume_retains_append_default(tmp_path):
    old, new = tmp_path / 'old', tmp_path / 'new'
    old.mkdir(); new.mkdir()
    first = build(old, role='manager')
    first['safe'].pop('role_policy')
    (old / 'launch.json').write_text(json.dumps(first['safe']))
    assert '--append-system-prompt-file' in build(
        new, role='manager', resume=True, snapshot_source=str(old))['argv']


@pytest.mark.parametrize('policy', [
    {}, {'system_prompt_mode': 'bad', 'tools': ['Bash'], 'disable_skills': False},
    {'system_prompt_mode': 'replace', 'tools': ['Bash', 'Bash'], 'disable_skills': False},
])
def test_invalid_policy_refuses_before_snapshots(tmp_path, monkeypatch, policy):
    config = tmp_path / 'roles.json'
    config.write_text(json.dumps({'default': policy}))
    monkeypatch.setattr(launch, 'ROLE_POLICY_PATH', config)
    with pytest.raises(ValueError):
        build(tmp_path, role='manager')
    assert not (tmp_path / 'prompt.md').exists()
