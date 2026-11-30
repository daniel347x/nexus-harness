"""Line E · the readers that copied every record or every observation, converted to cards, exact gets and live sessions
(leg 1's §9.2): ``WatchCoordination.read_directory``, ``QuotaWake.current_manager``, ``ObservationLedger.inventory``'s
ownership chains, ``pending_wake_observations`` and ``switch_inventory``. Each answers as the record cache did, and
while the Catalog serves it reads neither the record cache nor the whole observations table.
"""
import asyncio
import base64
import json
import sys
import types
import uuid

import pytest

from claude_headless.observations import Owners, identity, ownership
from test_claude_forget import ended
from test_claude_rows_backfill import close, host_at


def no_cache(host, monkeypatch):
    """Plant: the record cache (every record) must not be read."""
    monkeypatch.setattr(host.store, 'cached_sessions', lambda: (_ for _ in ()).throw(
        AssertionError('the record cache was read')))


def no_observation_scan(host, monkeypatch):
    original = host.store.records

    def records(table, sid=None, where=None):
        if table == 'observations' and where is None:
            raise AssertionError('every observation was read')
        return original(table, sid, where)
    monkeypatch.setattr(host.store, 'records', records)


@pytest.fixture
def host(tmp_path):
    opened = host_at(tmp_path)
    yield opened
    close(opened)


def managers_and_workers(host):
    old = ended(host, role='Manager', first_launched_at=10, last_input_at=50)
    new = ended(host, role='Manager', first_launched_at=20, last_input_at=90)
    quiet = ended(host, role='Manager', first_launched_at=95)  # no input: its launch counts
    for _ in range(5):
        ended(host, role='worker', last_input_at=99)
    return old, new, quiet


def test_current_manager_chooses_among_the_managers_alone_as_the_cache_did(host, monkeypatch):
    _old, _new, quiet = managers_and_workers(host)
    from engine.seats import Seats   # the primary is elected once, by Seats (spec D0GOY0 §12.4)
    Seats.open().hand_over("primary", to=quiet["execution_id"], title="Manager-Session-341", tell=False)
    wake = host.supervisor.quota_wake
    serving = {"on": False}
    monkeypatch.setattr(host.catalog, 'serving', lambda: serving["on"])  # item 89's window: the record cache, as before
    expected = wake.current_manager()
    serving["on"] = True
    assert host.catalog.serving()
    no_cache(host, monkeypatch)
    assert wake.current_manager() == expected and expected['first_launched_at'] == 95


def test_read_directory_hands_read_conversations_the_managers_alone(host, monkeypatch):
    managers = {r['native_uuid'] for r in managers_and_workers(host)}
    seen = {}
    fake = types.SimpleNamespace(
        read_pages=lambda: asyncio.sleep(0, result=(1, [])),
        read_conversations=lambda records: seen.setdefault('records', records) and ({}, {'claude': True}, []),
        assemble=lambda newest, pages, convs, ok, extra, notes=None, inbox=None: {'conversations': convs})
    monkeypatch.setitem(sys.modules, 'oc_managers', fake)
    monkeypatch.setattr('claude_headless.watch_coordination.read_inbox', lambda: None)
    host.launch_builder = None  # read_directory refuses a stand-in host; the records it hands over are under test
    no_cache(host, monkeypatch)
    asyncio.run(host.supervisor.watch.read_directory())
    assert {r['native_uuid'] for r in seen['records']} == managers
    assert all(r['role'] == 'Manager' for r in seen['records'])


def test_an_ownership_chain_is_read_by_key_as_the_cache_map_answered(host, monkeypatch):
    root = ended(host, role='conductor')
    middle = ended(host, role='worker', parent=root['execution_id'])
    leaf = ended(host, role='helper', labels={'parent_seat': middle['execution_id']})
    stray = ended(host, role='helper', parent='cc-' + str(uuid.uuid4()))  # a parent no record holds
    foreign = ended(host, role='helper', parent='ses_opencode')
    cache = {r['execution_id']: r for _, r, _ in host.store.cached_sessions()}
    no_cache(host, monkeypatch)
    for record in (root, middle, leaf, stray, foreign):
        assert ownership(record, Owners(host)) == ownership(record, cache)
    chain, problem = ownership(leaf, Owners(host))
    assert [link['session'] for link in chain] == [leaf['execution_id'], middle['execution_id'], root['execution_id']]
    assert problem is None


def wake_session(host, task, run, *, frame=True):
    """A live-like session whose last background task ended naturally (native_wake_cursor at its terminal frame)."""
    record = ended(host, owner='host', state='ready')
    sid = record['native_uuid']
    data = json.dumps({'type': 'system', 'subtype': 'task_notification', 'task_id': task, 'run_id': run,
                       'status': 'completed'}).encode()
    if frame:
        (host.root / sid / 'g000001' / 'stdout.bin').write_bytes(data)
    cursor = host.store.event(sid, 1, 'fixture', stream='stdout', offset=0, length=len(data))
    record['native_wake_cursor'] = cursor
    return types.SimpleNamespace(record=record, generation=1), cursor


def observation(host, session, task, run, cursor, **extra):
    oid = identity('claude', session.record['execution_id'], session.generation, task, run)
    row = {'observation_id': oid, 'owner': {'session': session.record['execution_id'], 'generation': 1,
                                            'task_id': task, 'run_id': run},
           'detachable': True, 'terminal_evidence': [{'status': 'completed', 'cursor': cursor, 'run_id': run}], **extra}
    host.store.put('observations', '', row, oid)
    return row


def test_a_pending_wake_reads_its_one_observation_by_key(host, monkeypatch):
    session, cursor = wake_session(host, 't1', 'r1')
    mine = observation(host, session, 't1', 'r1', cursor)
    observation(host, session, 't2', 'r2', cursor + 'x')  # another task run of the same session: not the wake's
    other, other_cursor = wake_session(host, 't1', 'r1')
    observation(host, other, 't1', 'r1', other_cursor)
    for n in range(20):
        host.store.put('observations', '', {'observation_id': f'h{n}', 'owner': {'session': 'cc-x', 'generation': 1}},
                       f'h{n}')
    ledger = host.observations
    expected = [row for row in host.store.records('observations') if row['owner']['session'] == session.record[
        'execution_id'] and row.get('detachable') and any(t['cursor'] == cursor for t in row['terminal_evidence'])]
    no_observation_scan(host, monkeypatch)
    assert ledger.pending_wake_observations(session) == expected == [mine]
    session.record['pending_message_uuids'] = ['m']  # an input awaits its result: no observer wake, as before
    assert ledger.pending_wake_observations(session) == []


def test_a_pending_wake_whose_frame_cannot_be_read_scans_as_before(host, monkeypatch):
    session, cursor = wake_session(host, 't1', 'r1', frame=False)  # the event names bytes the file does not hold
    mine = observation(host, session, 't1', 'r1', cursor)
    assert host.observations.wake_task(cursor) is None
    assert host.observations.pending_wake_observations(session) == [mine]


def test_switch_inventory_finds_every_stored_owner_not_gone_by_the_unsettled_cards(host, monkeypatch):
    for _ in range(6):
        ended(host)  # settled: never read
    unknown = ended(host, owner='unknown', state='ownership_unknown', pending_message_uuids=['m1'])
    draining = ended(host, owner='draining', state='exited_draining', background_tasks={'t': {}})
    ended(host, owner='unknown', state='ownership_unknown')  # no hold: not a blocker
    ledger = host.observations
    monkeypatch.setattr(host.catalog, 'serving', lambda: False)  # the record cache, as before
    expected = ledger.switch_inventory()
    monkeypatch.undo()
    assert {b['execution_id'] for b in expected['blockers']} >= {unknown['execution_id'], draining['execution_id']}
    no_cache(host, monkeypatch)
    no_observation_scan(host, monkeypatch)
    assert ledger.switch_inventory() == expected
