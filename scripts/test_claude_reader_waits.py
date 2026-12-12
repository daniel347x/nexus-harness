"""``since`` and ``wait`` (line B, contract rev 1 §7, rulings 31, 34, 48-50): a hold's terms split into the call and
its wait; a refused form writes nothing. (The ``session`` and ``changes`` holds read line A's cards and are proven
once A merges.)
"""
import pytest

from claude_headless.catalog import QuestionRefused, hold_terms


def test_hold_terms_split_and_refuse():
    assert hold_terms('changes', {'since': 4, 'role': 'worker'}) == ({'since': 4, 'role': 'worker'}, None, 0)
    assert hold_terms('changes', {'since': 4, 'wait': 5}) == ({'since': 4}, 4, 5)
    assert hold_terms('session', {'id': 'cc-x', 'since': 9}) == ({'id': 'cc-x'}, 9, 0)
    for method, params in [('session', {'id': 'cc-x', 'wait': 5}), ('session', {'id': 'cc-x', 'since': -1}),
                           ('changes', {'since': 'x', 'wait': 1}), ('changes', {'since': True})]:
        with pytest.raises(QuestionRefused):
            hold_terms(method, params)
