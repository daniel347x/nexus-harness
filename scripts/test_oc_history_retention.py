"""Retained diagnostic projection, not an obsolete age or plan-file deleter."""
from copy import deepcopy
import json

import oc_history as history


def result(count):
    return {'state': 'failed', 'archived': 11, 'unchanged': 12, 'failed': 1, 'skipped': 0,
            'duration_seconds': 1.25, 'source_counts': {'claude': 1},
            'incomplete': [], 'deferred': [], 'facts_error': [], 'unresolved': [],
            'failures': [], 'source_failures': [],
            'written': ['native-key'] * count,
            'exports': {'exported': [{'period': '2026-10'}], 'failures': []}}


def test_sweep_projection_is_independent_of_success_detail_volume():
    small, large = result(10), result(20000)
    assert history.sweep_summary(small) == history.sweep_summary(large)
    assert 'written' not in history.sweep_summary(large)
    assert history.sweep_summary(large)['exports']['exported'] == 1


def test_failure_projection_preserves_counts_without_mutating_evidence():
    full = result(1)
    full['failures'] = [{'key': 'native-key', 'reason': 'Failure detail ' * 1000} for _ in range(100)]
    before = deepcopy(full)
    projected = history.sweep_summary(full)
    assert full == before
    assert projected['failures_count'] == 100
    assert len(projected['failures']) == 20
    assert all(len(item['reason']) <= 200 for item in projected['failures'])
    assert len(json.dumps(projected).encode()) < 20000


def test_non_text_failure_detail_is_not_stringified_as_a_growing_payload():
    full = result(1)
    full['facts_error'] = [{'key': 'native-key', 'error': {'payload': ['words'] * 20000}}]
    projected = history.capture_summary(full)
    assert projected['facts_error_count'] == 1
    assert projected['facts_error'][0]['reason'] == '<dict>'


def test_purge_failure_projection_preserves_bounded_observed_target_and_step():
    full = result(1)
    full['purge'] = {
        'failures': [{'target': 'target-' + 'x' * 100, 'step': 'step-' + 'y' * 100,
                      'reason': 'Failure detail ' * 100} for _ in range(50)],
        'held': [('held-target', 'program_open_not_done')],
    }
    before = deepcopy(full)
    projected = history.sweep_summary(full)
    assert full == before
    assert projected['purge']['failures_count'] == 50
    assert projected['purge']['held'] == 1
    assert len(projected['purge']['failures']) == 20
    assert projected['purge']['failures'][0] == {
        'reason': ('Failure detail ' * 100)[:200], 'ids_count': 1,
        'ids': [('target-' + 'x' * 100)[:48]], 'step': ('step-' + 'y' * 100)[:48],
    }
