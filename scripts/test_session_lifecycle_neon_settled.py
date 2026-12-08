"""U5 of [ap:E7O4O0] rev 1.1, section 8.1: three predicates, kept three.

Section 2.1 retains Send, socket occupancy and close as separate predicates.
Each row checks four exact answers, including the separate phase projection.
"""
import copy

import oc_agy
from claude_headless.antigravity import idle_blocker, note_schedule, work_status
from test_agy_feed import delivery, execution


def test_u5_neon_settlement_table():
    # Tuple: name, record facts, delivery facts, Send blocker, close blocker, occupied, phase,
    # positively settled. No process/lock check is performed by any projection.
    rows = [
        ('settled owned turn', {}, {}, None, None, False, 'done', True),
        ('running own turn', {'own_turn': 'running', 'fully_idle': None}, {},
         'own_turn', 'own_turn', True, 'running', False),
        ('pending input', {'pending_inputs': ['fixture input']}, {},
         'own_turn', 'own_turn', True, 'waiting', False),  # P2 §3.3 rule 5 & 8 / §3.5 / N1
        ('pending wake', {'wake_pending': True}, {},
         'wake_due', 'wake_due', True, 'waiting', False),
        ('background task', {'tasks': {'coverage': 'complete', 'items': [{'id': 'fixture task'}]},
                             'fully_idle': False}, {},
         None, 'wake_due', True, 'waiting', False),
        ('pending delivery observation', {}, {'observation_pending': True, 'complete': False},
         None, None, False, 'unknown', False),
        ('gone owner without evidence', {'owner': 'gone'}, {},
         'account_unknown', 'gone', True, 'done', False),  # P2 rev 2.5 may_send rule 3 & may_close rule 1 / N1
        # Ticket HN2K34: a native schedule starts turns by itself after fullyIdle, so close alone refuses it.
        ('retained native schedule', {'native_schedules': [{'tool_call_id': 'fixture schedule'}]}, {},
         None, 'schedule', False, 'done', False),
    ]
    disagreements, send_close_differences = set(), set()
    for name, facts, report_facts, send_code, blocker_code, occupied, expected_phase, settled in rows:
        record = execution(
            schedule_scan={'requests': {}, 'prefix_through': -1, 'live_from': 0},
            schedule_denied=[],
            **facts)
        report = delivery(**report_facts)
        before = copy.deepcopy((record, report))
        blocker = idle_blocker(record, include_tasks=True)
        send = idle_blocker(record)
        actual = (send[0] if send else None, blocker[0] if blocker else None,
                  oc_agy.socket_occupied(record), work_status(record, report)['phase'])
        assert actual == (send_code, blocker_code, occupied, expected_phase), name
        assert (record, report) == before, name
        votes = (blocker is None, not actual[2], actual[3] == 'done')
        if settled:
            assert votes == (True, True, True), name
        if len(set(votes)) != 1:
            disagreements.add(name)
        if send != blocker:
            send_close_differences.add(name)
    # Background work and a retained schedule differ on Send versus close; the delivery and gone cases (and the
    # schedule) differ between close, occupancy and phase. Rev 1.1 preserves those distinctions.
    assert disagreements == {'pending delivery observation', 'gone owner without evidence', 'retained native schedule'}
    assert send_close_differences == {'background task', 'gone owner without evidence', 'retained native schedule'}


def test_a_native_schedule_call_is_retained_once_with_its_timing():
    record = execution()
    call = {'id': 'call-1', 'name': 'schedule', 'args': {
        'CronExpression': '* * * * *', 'IsDaemon': True, 'MaxIterations': 1, 'Prompt': 'not retained'}}
    # P2 §4.5, H2.2: only effective hooks latch; a denied PreToolUse is counted separately.
    note_schedule(record, call, 1, 'cursor-a', source='hook')
    note_schedule(record, call, 1, 'cursor-b', source='hook')  # repeated PostToolUse of the same call
    assert record['native_schedules'] == [{'tool_call_id': 'call-1', 'generation': 1, 'hook_cursor': 'cursor-a',
                                           'source': 'hook',
                                           'CronExpression': '* * * * *', 'IsDaemon': True, 'MaxIterations': 1}]
    assert idle_blocker(record) is None and idle_blocker(record, include_tasks=True)[0] == 'schedule'
