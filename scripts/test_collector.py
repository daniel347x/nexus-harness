"""The retired host policy leaves pure record helpers and read-only lifecycle telemetry."""
import copy
from types import SimpleNamespace

import pytest

from claude_headless import collector
from session_card import decider


def test_decider_vocabulary_and_existing_forced_operator_fence():
    assert collector.validate_decider(None) == decider('unknown')
    by = decider('keeper', 'fixture', attested=True)
    assert collector.validate_decider(by)['attested'] is False
    assert collector.validate_decider(by, allow_attested=True)['attested'] is True
    host = SimpleNamespace(sessions={})
    with pytest.raises(ValueError, match='operator decider'):
        collector.resolve_close_decider(host, by, force=True)
    assert collector.resolve_close_decider(host, decider('dan'), force=True)['kind'] == 'dan'


@pytest.mark.parametrize('bad', [None, {}, {'kind': 'bad'}, {'kind': 'dan', 'extra': True}])
def test_invalid_decider_shapes(bad):
    with pytest.raises(ValueError):
        collector.validate_decider(bad, default_kind=None)


def test_hold_admission_is_idempotent_and_retains_release():
    record = {'execution_id': 'cc-fixture', 'generation': 1}
    by = decider('dan', 'fixture')
    changed, first = collector.admit_hold_on_record(record, hold_class='stays', ref='fixture',
                                                   decider_obj=by, now=10)
    assert changed and first['released'] is None
    assert collector.admit_hold_on_record(record, hold_class='stays', ref='fixture',
                                         decider_obj=by, now=11)[0] is False
    released, old = collector.release_hold_on_record(record, ref='fixture', decider_obj=by, now=12)
    assert released and old['released']['at'] == 12
    assert collector.release_hold_on_record(record, ref='fixture', decider_obj=by, now=13) == (False, None)
    assert collector.admit_hold_on_record(record, hold_class='stays', ref='fixture',
                                         decider_obj=by, now=14)[0]
    assert len(record['holds']) == 2 and record['holds'][0]['released']


@pytest.mark.parametrize('changes', [
    {'hold_class': 'bad'}, {'ref': None}, {'expiry': 9}, {'expiry': float('inf')}, {'expiry': True},
])
def test_hold_validation_stays_unchanged(changes):
    args = {'hold_class': 'stays', 'ref': 'fixture', 'now': 10, **changes}
    with pytest.raises(ValueError):
        collector.admit_hold_on_record({}, **args)


def test_items_are_keyed_and_only_end_as_causes():
    record = {'execution_id': 'agy-fixture', 'generation': 1}
    assert collector.write_item(record, 'release_stuck', raised_at=10)[0]
    assert not collector.write_item(record, 'release_stuck', raised_at=11)[0]
    assert collector.end_items_on_record(record, lambda row: row['reason'] == 'release_stuck', at=12)
    assert record['items'][0]['disposed']['how'] == 'cause_gone'
    assert not collector.end_items_on_record(record, lambda row: True, at=13)


def test_host_telemetry_never_schedules_or_writes():
    class Store:
        def meta_get(self, key):
            return None
        def __getattr__(self, name):
            raise AssertionError('unexpected store operation: ' + name)
    host = SimpleNamespace(sessions={}, store=Store(), monotonic=lambda: 100, supervisor=SimpleNamespace(clock=lambda: 100))
    counts = collector.Collector(host)
    assert not hasattr(counts, 'tick') and not hasattr(counts, '_judge_one')
    assert not hasattr(collector, 'MAX_CLOSES_IN_FLIGHT')
    counts.note('cc-fixture')
    assert counts.health()['resident'] == {cls: 0 for cls in collector.CLASSES}
    assert counts.memory_snapshot_inputs() == []
    assert counts.tasks == {}


def test_memory_measurement_is_only_observation(monkeypatch):
    from claude_headless import collection
    monkeypatch.setattr(collection, '_proc_children', lambda: {10: [11]})
    monkeypatch.setattr(collector, '_read_smaps_rollup', lambda pid: (100, 50))
    rows = [{'id': 'cc-fixture', 'pid': 10, 'class': 'job', 'past_grace': True}]
    before = copy.deepcopy(rows)
    got = collector.measure_lifecycle_memory(rows)
    assert got['total'] == {'sessions': 1, 'processes': 2, 'rss_bytes': 200, 'pss_bytes': 100}
    assert got['past_grace'] == got['total'] and rows == before
