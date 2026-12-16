"""Offline coverage of the retained native parsing and comparison helpers."""
import pytest

from claude_headless import controls


@pytest.mark.parametrize('requested,applied,verdict', [
    ('claude-opus-5-5', 'claude-opus-5-5-20261001', 'match'),
    ('claude-opus-5-5', 'claude-opus-5-5[1m]', 'differs'),
    ('claude-opus-5-5', 'opus', 'unknown'),
    ('claude-opus-5-5', 'sonnet', 'differs'),
    ('claude-opus-5-5', None, 'unknown'),
    ('sonnet', 'claude-sonnet-5-5', 'match'),
    ('opus', 'claude-opus-4-6', 'match'),
    ('fable', 'claude-fable-5-1', 'match'),
    ('claude-fable-5-2', 'claude-fable-5-1', 'differs'),
    ('son', 'claude-sonnet-5-5', 'differs'),
    ('sonnet', 'sonnetx-5', 'differs'),
    ('claude-haiku-4-5', 'claude-haiku-4-5-remap', 'differs'),
    ('', 'claude-opus-5-5', 'unknown'),
])
def test_model_comparison(requested, applied, verdict):
    assert controls.compare_model(requested, applied) == verdict
    assert controls.model_matches(requested, applied) == (verdict == 'match')


@pytest.mark.parametrize('requested,applied,verdict', [
    ('high', 'HIGH', 'match'), ('high', 'low', 'differs'),
    ('high', 'x-high', 'unknown'), ('high', {'level': 'high'}, 'unknown'),
    (None, 'high', 'unknown'),
])
def test_effort_comparison(requested, applied, verdict):
    assert controls.compare_effort(requested, applied) == verdict
    assert controls.effort_matches(requested, applied) == (verdict == 'match')


def test_readback_uses_only_native_applied_values():
    body = {'applied': {'model': 'claude-haiku-4-5', 'effort': 'low'},
            'effective': {'model': 'another-model', 'effortLevel': 'high'}}
    parsed = controls.parse_readback({'status': 'success', 'response': {'response': body}})
    assert parsed == {'model': 'claude-haiku-4-5', 'effort': 'low', 'complete': True, **body}
    for missing in ('model', 'effort'):
        partial = {**body, 'applied': {k: v for k, v in body['applied'].items() if k != missing}}
        parsed = controls.parse_readback({'status': 'success', 'response': {'response': partial}})
        assert parsed[missing] is None and not parsed['complete']
    effective = controls.parse_readback({'status': 'success', 'response': {'response': {'effective': body['effective']}}})
    assert effective['model'] is None and effective['effort'] is None and not effective['complete']


@pytest.mark.parametrize('record', [None, {'status': 'pending'}, {'status': 'error'}])
def test_non_success_is_not_a_readback(record):
    assert controls.parse_readback(record) is None


def test_reshaped_success_stays_incomplete():
    for response in ('v3', {}, {'response': {'applied': []}}):
        assert not controls.parse_readback({'status': 'success', 'response': response})['complete']


def test_workflowy_status_requires_actual_tools():
    server = {'name': 'workflowy', 'status': 'connected', 'tools': [{'name': 'node'}]}
    record = {'response': {'response': {'mcpServers': [server]}}}
    assert controls.workflowy_status(record) == (server, True)
    server['tools'] = []
    assert controls.workflowy_status(record) == (server, False)


def test_inventory_keeps_only_surviving_methods():
    assert controls.SETTING_METHODS == ('apply_flag_settings', 'apply_effort')
    assert set(controls.CONTROL_METHODS) == {
        'apply_effort', 'apply_flag_settings', 'get_settings', 'interrupt',
        'mcp_reconnect', 'mcp_status', 'stop_task',
    }
