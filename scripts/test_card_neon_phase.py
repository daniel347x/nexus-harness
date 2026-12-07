"""The held H2.1-wire phase piece: one phase function, and no card build on a stale read.

This branch is based on H2.3's original rev 2.4 amendment, never a copied phase implementation.
"""
import copy

import pytest

import session_card
from claude_headless import agy_reads, antigravity, card_writer
from test_agy_feed import delivery, execution


@pytest.mark.parametrize('facts,expected', [
    ({}, 'done'),
    ({'own_turn': 'running', 'fully_idle': False}, 'running'),
    ({'owner': 'gone', 'own_turn': 'running', 'active_response': 'old input'}, 'attention'),
    ({'pending_inputs': ['pending input']}, 'waiting'),
    ({'observation_unavailable': {'reason': 'The source is unavailable'}}, 'unknown'),
    ({'terminal_error': {'category': 'interrupted', 'message': 'The episode was interrupted'}}, 'attention'),
    ({'tasks': {'coverage': 'complete', 'items': [
        {'id': 'old task', 'generation': 0, 'state': 'ended', 'end_reason': 'died_with_generation'}]}}, 'done'),
])
def test_work_status_is_the_card_phase(facts, expected):
    record = execution(last_input_uuid='fixture input', turned_generation=1, **copy.deepcopy(facts))
    report = delivery()
    before = copy.deepcopy((record, report))
    assert antigravity.work_status(record, report)['phase'] == expected
    assert expected == session_card.phase(card_writer.neon_card(record, source={}, delivery=report))
    assert (record, report) == before


def test_work_status_delegates_the_phase_instead_of_keeping_a_second_oracle(monkeypatch):
    monkeypatch.setattr(session_card, 'phase', lambda card: 'fixture phase')
    assert antigravity.work_status(execution(), delivery())['phase'] == 'fixture phase'
    assert not hasattr(antigravity, 'phase') and not hasattr(antigravity, '_phase_with_flags')


@pytest.mark.parametrize('facts', [{}, {'terminal_error': 'A fixture error'}, {'owner': 'gone'},
                                  {'durability': 'unknown'}, {'choices': {'verified': False}}])
def test_unsettled_reads_build_no_card_and_keep_ready_and_error(monkeypatch, facts):
    record = execution(**facts)
    metadata = antigravity.work_status(record, delivery())

    def no_card(*args, **kwargs):
        raise AssertionError('a read computed a card')

    monkeypatch.setattr(card_writer, 'neon_card', no_card)
    row = agy_reads._unsettled(record, None, 'The stored card is pending')
    assert row['phase'] == 'unknown' and row['delivery_attention'] is None
    assert row['terminal_error'] == metadata['terminal_error'] and row['ready'] == metadata['ready']


@pytest.mark.parametrize('source_facts,gone_expected', [
    ({'prefix_ok': False, 'reconciled': True}, 'attention'),
    ({'pending': True, 'prefix_ok': False, 'reconciled': True}, 'attention'),
    ({'pending': True, 'prefix_ok': True, 'reconciled': True}, 'unknown'),
    ({'prefix_ok': True, 'reconciled': False}, 'unknown'),
])
def test_published_phase_and_card1_share_the_actual_source(tmp_path, source_facts, gone_expected):
    """The delivery report alone does not carry a false prefix_ok; publication must pass its existing source."""
    from claude_headless.store import Store
    store = Store(tmp_path / 'state')
    try:
        record = execution(last_input_uuid='fixture input', turned_generation=1)
        record['run_dir'] = str(store.root / 'native' / record['host_uuid'])
        store.agy_put('execution', record['host_uuid'], record)
        store.agy_put('source', record['host_uuid'], {'generation': 1, 'last_step': -1, 'offset': 0,
                                                     **source_facts}, 1)
        body = agy_reads.card_body(store, record)
        assert body['phase'] == session_card.phase(body['card1']) == 'unknown'
        gone = {**record, 'owner': 'gone'}
        store.agy_put('execution', gone['host_uuid'], gone)
        gone_body = agy_reads.card_body(store, gone)
        assert gone_body['phase'] == session_card.phase(gone_body['card1']) == gone_expected
    finally:
        store.db.close()
