"""The progress-frame cost (quick job [ap:I4WXPW], part 1 [ap:NQ6Z23] R1): ``ObservationLedger.task_event`` runs the
whole inventory only for a task the ledger has no row for, or at a terminal frame whose row still lacks its source or
its tool_use_id. At most twice per task, never on a progress frame for a known row."""
import pytest

import claude_headless.observations as obs
from test_claude_observations import fixture


@pytest.mark.parametrize('source_known, expected', [(False, 2), (True, 1)], ids=['source-unknown', 'source-known'])
def test_progress_frames_of_a_known_task_never_rerun_the_inventory(tmp_path, monkeypatch, source_known, expected):
    """100 progress frames for one known, non-detachable task: one inventory() at first sight, and one at its terminal
    frame only while the row still lacks its source (an unknown input can still resolve there)."""
    host, session, ledger, task, state = fixture(tmp_path, monkeypatch, command='sleep 60; touch written')
    if not source_known:
        task['tool_use_id'] = None  # the native registry has not correlated the task's input yet
    calls, frames = [], []
    inventory = ledger.inventory
    monkeypatch.setattr(ledger, 'inventory', lambda: calls.append(len(frames)) or inventory())
    try:
        oid = obs.identity('claude', session.record['execution_id'], 1, 'task-one', 'run-one')
        for _ in range(100):
            cursor = host.store.event(session.sid, 1, 'fixture_progress')
            ledger.task_event(session, {'task_id': 'task-one', 'run_id': 'run-one', 'subtype': 'task_progress'}, cursor)
            frames.append(cursor)
        row = ledger.get(oid)
        assert row and not row['detachable'] and bool(row['source']) is source_known
        assert calls == [0]  # first sight only
        cursor = host.store.event(session.sid, 1, 'fixture_terminal')
        ledger.task_event(session, {'task_id': 'task-one', 'run_id': 'run-one', 'subtype': 'task_notification',
                                    'status': 'completed'}, cursor)
        assert calls == [0, 100][:expected]
        row = ledger.get(oid)
        assert [e['status'] for e in row['terminal_evidence']] == ['completed']
        assert row['terminal_evidence'][0]['cursor'] == cursor and state['controls'] == []
    finally:
        host.store.db.close()


def test_a_task_with_no_row_is_inventoried_at_each_sight_until_it_has_one(tmp_path, monkeypatch):
    """A frame naming a task the ledger has no row for still runs the inventory, so a natural completion cannot erase
    an observer's wait; once a row exists, its progress frames read only that row."""
    host, session, ledger, task, state = fixture(tmp_path, monkeypatch)
    calls = []
    inventory = ledger.inventory
    monkeypatch.setattr(ledger, 'inventory', lambda: calls.append(1) or inventory())
    try:
        unknown = {'task_id': 'task-two', 'run_id': 'run-two', 'subtype': 'task_progress'}
        for _ in range(3):
            ledger.task_event(session, unknown, host.store.event(session.sid, 1, 'fixture_progress'))
        assert len(calls) == 3  # never inventoried into a row: each frame asks again
        for _ in range(3):
            ledger.task_event(session, {'task_id': 'task-one', 'run_id': 'run-one', 'subtype': 'task_progress'},
                              host.store.event(session.sid, 1, 'fixture_progress'))
        assert len(calls) == 3  # task-one already has the row those inventories wrote: its frames read only that
        row = ledger.get(obs.identity('claude', session.record['execution_id'], 1, 'task-one', 'run-one'))
        assert row['detachable'] and row['source'] and row['owner']['tool_use_id'] == 'tool-one'
    finally:
        host.store.db.close()
