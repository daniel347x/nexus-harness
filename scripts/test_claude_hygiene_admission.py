"""Line E · the start admission by key ([ap:BQKQDF] 128(2)).

``host_start.start_admission`` judges only the operation rows that can still be physically pending: the agenda's
``transition`` entries (the static half of ``restart_state.physical_pending``, kept where each row is written) and the
rows written past the agenda's position (another writer's included), each read by its key. It stays exactly as strict:
a pending transition refuses the start whoever wrote it, and a store without that position (yesterday's, or an agenda
from before the kind) is read whole, as before.
"""
import json
import sqlite3
import time

import pytest

from claude_headless import agenda
from claude_headless.restart_state import physical_pending, read_operations, read_operations_owed
from test_claude_cost_passes import build, close, host_on

PENDING = {'service': {'state': 'starting'}, 'host_stop_intended': True, 'requested_transition': 'requested',
           'request': {}}
RELEASED = {'ready': {'service': {'state': 'ready'}, 'requested_transition': 'succeeded'},
            'refused': {'service': {'state': 'unchecked'}, 'requested_transition': 'refused'},
            'cancelled': {'service': {'state': 'unchecked'}, 'requested_transition': 'cancelled'}}


def operation(rid, transition):
    return {'operation_id': rid, 'publication_enabled': False, 'transition': transition, 'evidence': 'x' * 4000}


def other_writer(root, rid, transition):
    """Another process's write (no agenda hook): INSERT OR REPLACE takes a new, higher rowid."""
    db = sqlite3.connect(root / 'host.sqlite3')
    try:
        db.execute('INSERT OR REPLACE INTO observer_recoveries VALUES (?,?,?)',
                   ('', rid, json.dumps(operation(rid, transition))))
        db.commit()
    finally:
        db.close()


def position(root):
    db = sqlite3.connect(f'file:{root / "host.sqlite3"}?mode=ro', uri=True)
    try:
        return json.loads(db.execute("SELECT value FROM meta WHERE key='agenda_through'").fetchone()[0])
    finally:
        db.close()


def rowid_of(root, rid):
    db = sqlite3.connect(f'file:{root / "host.sqlite3"}?mode=ro', uri=True)
    try:
        return db.execute("SELECT rowid FROM observer_recoveries WHERE sid='' AND rid=?", (rid,)).fetchone()[0]
    finally:
        db.close()


def owed_ids(root):
    return sorted(row['operation_id'] for row in read_operations_owed(root) if 'operation_id' in row)


def started_with(root, rows):
    """A host started once (its agenda attached), these operation rows written through its store, the agenda caught up
    past them; then stopped."""
    host = host_on(root)
    try:
        for rid, transition in rows.items():
            host.store.put('observer_recoveries', '', operation(rid, transition), rid)
        host.agenda.due(time.time())
    finally:
        close(host)


def test_a_pending_transition_still_refuses_the_start(tmp_path):
    root = tmp_path / 'state'
    build(root, 60)
    started_with(root, {**{name: t for name, t in RELEASED.items()}, 'op-pending': PENDING})
    assert owed_ids(root) == ['op-pending']  # the released three are never decoded
    with pytest.raises(RuntimeError, match='unfinished physical transition op-pending'):
        host_on(root)


def test_released_transitions_are_not_read_and_the_start_admits(tmp_path):
    root = tmp_path / 'state'
    build(root, 60)
    started_with(root, RELEASED)
    assert owed_ids(root) == [] and len(read_operations(root)) >= 3
    close(host_on(root))


def test_another_writers_pending_transition_is_caught_past_the_position(tmp_path):
    root = tmp_path / 'state'
    build(root, 60)
    started_with(root, RELEASED)
    other_writer(root, 'ready', PENDING)  # a released row made pending by a later write, the agenda not told
    assert rowid_of(root, 'ready') > position(root)['observer_recoveries']
    assert owed_ids(root) == ['ready']
    with pytest.raises(RuntimeError, match='unfinished physical transition ready'):
        host_on(root)


def test_another_writers_pending_transition_is_caught_by_the_repair(tmp_path):
    root = tmp_path / 'state'
    build(root, 60)
    host = host_on(root)
    try:
        for rid, transition in RELEASED.items():
            host.store.put('observer_recoveries', '', operation(rid, transition), rid)
        other_writer(root, 'refused', PENDING)  # while this host runs
        host.agenda.due(time.time())  # its repair derives the row another writer touched, and moves the position
    finally:
        close(host)
    assert rowid_of(root, 'refused') <= position(root)['observer_recoveries']  # no longer past the position
    assert owed_ids(root) == ['refused']  # named by its entry instead
    with pytest.raises(RuntimeError, match='unfinished physical transition refused'):
        host_on(root)


def test_without_the_agendas_position_every_row_is_read(tmp_path):
    root = tmp_path / 'state'
    build(root, 60)  # line F's fixture is written by a bare Store: no agenda, as yesterday's host leaves a store
    other_writer(root, 'refused', RELEASED['refused'])
    assert read_operations_owed(root) == read_operations(root) and len(read_operations(root)) >= 2
    started_with(root, {})
    assert position(root)['kinds'] == list(agenda.KINDS)
    db = sqlite3.connect(root / 'host.sqlite3')  # an agenda from before the transition kind
    try:
        through = position(root)
        del through['kinds']
        db.execute("UPDATE meta SET value=? WHERE key='agenda_through'", (json.dumps(through),))
        db.commit()
    finally:
        db.close()
    assert read_operations_owed(root) == read_operations(root)  # no position it can trust: every row
    close(host_on(root))  # and the next attach rebuilds the agenda with every kind
    assert position(root)['kinds'] == list(agenda.KINDS) and owed_ids(root) == []


@pytest.mark.parametrize('name,transition', [
    ('absent', None), ('empty', {}), ('ready', RELEASED['ready']), ('refused', RELEASED['refused']),
    ('cancelled', RELEASED['cancelled']), ('pending', PENDING),
    ('stop intended though refused', {**RELEASED['refused'], 'host_stop_intended': True}),
    ('physically active', {'service': {'state': 'starting'}, 'physical_active': True, 'request': {}}),
    ('service not an object', {'service': None, 'requested_transition': 'refused'}),
    ('not an object', 'garbled'),
])
def test_the_entry_covers_every_row_physical_pending_could_refuse_or_fail_on(tmp_path, name, transition):
    """At the write point and in the rebuild's few extracted keys alike: an entry exactly when physical_pending could
    answer True, or would fail on the row; no entry for a row it releases at once."""
    body = {'operation_id': name, 'publication_enabled': False}
    if transition is not None:
        body['transition'] = transition
    try:
        could = physical_pending(body, witness_fn=lambda pid: 'alive') is not False
    except Exception:
        could = True  # the start fails on this row today: it must still read it
    assert ('transition' in agenda.derive('observer_recoveries', body)) == could, name
    root = tmp_path / 'state'
    build(root, 20)
    db = sqlite3.connect(root / 'host.sqlite3')
    try:
        db.execute('INSERT OR REPLACE INTO observer_recoveries VALUES (?,?,?)', ('', name, json.dumps(body)))
        db.commit()
    finally:
        db.close()
    host = host_on(root) if not could else None
    if host is None:  # a row the start refuses or fails on: rebuild the agenda without a start
        from claude_headless.store import Store

        class Standin:
            health_parts = []

        stand = Standin()
        stand.store = Store(root)
        table = agenda.attach(stand)
        try:
            named = {rid for sid, rid, _ in table.entries('transition')}
        finally:
            stand.store.db.close()
    else:
        try:
            named = {rid for sid, rid, _ in host.agenda.entries('transition')}
        finally:
            close(host)
    assert (name in named) == could, name


def test_an_unreadable_operation_row_is_still_read_by_the_start(tmp_path):
    root = tmp_path / 'state'
    build(root, 20)
    started_with(root, RELEASED)
    db = sqlite3.connect(root / 'host.sqlite3')
    try:
        db.execute('INSERT OR REPLACE INTO observer_recoveries VALUES (?,?,?)', ('', 'broken', '{not json'))
        db.commit()
    finally:
        db.close()
    with pytest.raises(ValueError):
        read_operations_owed(root)  # as read_operations: the start fails on it, as it always has
