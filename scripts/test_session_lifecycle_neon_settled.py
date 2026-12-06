"""U5 of [ap:E7O4O0] rev 1, section 8.1: one table, today's distinct predicates.

Sections 2.4 and 4.2 propose one settled predicate. In today's code background
tasks distinguish Send from close, not close from occupancy or the phase.
"""
import copy

import oc_agy
from claude_headless.antigravity import idle_blocker, phase
from test_agy_feed import delivery, execution


def test_u5_neon_settlement_table():
    # Tuple: name, record facts, delivery facts, close blocker, occupied, phase,
    # positively settled. No process/lock check is performed by any projection.
    rows = [
        ('settled owned turn', {}, {}, None, False, 'done', True),
        ('running own turn', {'own_turn': 'running', 'fully_idle': None}, {},
         'own_turn', True, 'running', False),
        ('pending input', {'pending_inputs': ['fixture input']}, {},
         'pending_input', True, 'unknown', False),
        ('pending wake', {'wake_pending': True}, {},
         'wake_due', True, 'waiting', False),
        ('background task', {'tasks': {'coverage': 'complete', 'items': [{'id': 'fixture task'}]},
                             'fully_idle': False}, {},
         'wake_due', True, 'waiting', False),
        ('pending delivery observation', {}, {'observation_pending': True, 'complete': False},
         None, False, 'unknown', False),
        ('gone owner without evidence', {'owner': 'gone'}, {},
         None, True, 'done', False),
    ]
    disagreements, send_close_differences = set(), set()
    for name, facts, report_facts, blocker_code, occupied, expected_phase, settled in rows:
        record, report = execution(**facts), delivery(**report_facts)
        before = copy.deepcopy((record, report))
        blocker = idle_blocker(record, include_tasks=True)
        actual = (blocker[0] if blocker else None,
                  oc_agy.socket_occupied(record), phase(record, report))
        assert actual == (blocker_code, occupied, expected_phase), name
        assert (record, report) == before, name
        votes = (blocker is None, not actual[1], actual[2] == 'done')
        if settled:
            assert votes == (True, True, True), name
        if len(set(votes)) != 1:
            disagreements.add(name)
        if idle_blocker(record) != blocker:
            send_close_differences.add(name)
    # Honest current result: include_tasks=True makes all three reject background
    # work. Section 8.1's three-row difference list conflates Send with close.
    assert disagreements == {'pending delivery observation', 'gone owner without evidence'}
    assert send_close_differences == {'background task'}
