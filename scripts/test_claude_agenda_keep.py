"""Line E · the agenda (contract rev 1 [ap:HHYXMF] §9) and the start by index.

The agenda is kept where a journal row is written, in the row's own transaction; rows another writer wrote are found
by rowid at the next ``due``; a dropped table is rebuilt, and the incremental agenda equals the rebuilt one. The card's
``settled`` is ``rules.start_settled`` (the record-only half of ``finished_at_start``), and a start whose Catalog serves
walks only the unsettled cards and what the agenda names.
"""
import asyncio
import json
import sqlite3
import uuid

from claude_headless import agenda as agenda_module
from claude_headless.catalog import rules
from test_claude_forget import ended
from test_claude_rows_backfill import close, host_at


def entries(host):
    return sorted(tuple(row) for row in host.store.db.execute('SELECT kind, sid, rid, due_at FROM agenda'))


def test_derive_names_only_what_the_clock_or_a_start_owes():
    d = agenda_module.derive
    assert d('recoveries', {'status': 'scheduled', 'due_at': 9e9}) == {'recovery': 0.0}  # acted on at once, as today
    assert d('recoveries', {'status': 'claimed'}) == d('recoveries', None) == {'recovery': None}  # the start's
    assert all(d('recoveries', {'status': status}) == {} for status in ('completed', 'blocked', 'cancelled'))
    assert d('quota_checks', {'status': 'scheduled', 'due_at': 5, 'next_attempt_at': 7}) == {'quota_episode': 7.0}
    assert d('quota_checks', {'status': 'sent', 'due_at': 5}) == {}
    assert d('quota_checks', {'status': 'pending_switch', 'due_at': None}) == {}
    assert d('quota_checks', {'status': 'cancelled_by_operator', 'due_at': None}) == {}  # no Send was ever admitted
    assert d('quota_checks', {'status': 'cancelled_by_operator', 'submission': {'x': 1},
                              'delivery_status': 'sending'}) == {'quota_episode': 0.0}
    assert d('quota_checks', {'status': 'deferred_by_operator', 'submission': {'x': 1}, 'delivery_status': 'sent'}) == {}
    assert d('observer_recoveries', {'publication': {'status': 'pending', 'last_attempt_at': 100}}) == {
        'observer_publish': 130.0}
    assert d('observer_recoveries', {'publication_enabled': False, 'publication': {'status': 'pending'}}) == {}
    assert d('observer_recoveries', {'publication': {'status': 'confirmed'}, 'conductor_notices': {
        'P': {'status': 'due', 'next_attempt_at': 40}, 'Q': {'status': 'sent'}}}) == {'notice': 40.0}
    assert d('watch_coverage', {'session': 'cc-w', 'phase': 'armed'}) == {'watch': 0.0}
    assert d('watch_coverage', {'session': 'cc-w', 'phase': 'closed'}) == d('watch_coverage', {'health': 'ok'}) == {}


def test_start_settled_is_the_record_half_of_finished_at_start(tmp_path):
    plain = {'owner': 'gone', 'state': 'exited', 'native_uuid': 'x', 'execution_id': 'cc-x', 'generation': 1}
    assert rules.start_settled(plain) is True
    for change in ({'owner': 'unknown'}, {'state': 'ownership_unknown'}, {'pending_message_uuids': ['m']},
                   {'pending_recovery': 'r'}, {'background_tasks': {'t': {}}}, {'primary_turn_open': True},
                   {'state': 'launch_failed', 'process_witness': {'pid': 1}}, {'reconstruction_error': 'x'},
                   {'quota_halt': {'generation': 1, 'status': 'halted'}}):
        assert rules.start_settled({**plain, **change}) is False, change
    assert rules.start_settled({**plain, 'quota_halt': {'generation': 1, 'status': 'closed'}}) is True
    assert rules.start_settled({**plain, 'state': None, 'labels': 'not a dict'}) is False  # unreadable: walk it
    host = host_at(tmp_path)
    try:
        record = ended(host)
        assert host.finished_at_start(record, set(), set())
        assert not host.finished_at_start(record, {record['native_uuid']}, set())  # an open recovery or input
        assert not host.finished_at_start(record, set(), {(record['execution_id'], 1)})  # an armed watch
    finally:
        close(host)


def test_the_agenda_is_kept_at_the_write_point_repaired_by_rowid_and_rebuilt_when_dropped(tmp_path):
    host = host_at(tmp_path)
    try:
        sid = str(uuid.uuid4())
        recovery = {'status': 'scheduled', 'execution_id': 'cc-' + sid, 'recovery_id': 'r1'}
        host.store.put('recoveries', sid, recovery, 'r1')
        assert entries(host) == [('recovery', sid, 'r1', 0.0)]  # the row and its entry, one commit
        assert [entry[:3] for entry in host.agenda.due(1.0)] == [('recovery', sid, 'r1')]
        host.store.put('recoveries', sid, {**recovery, 'status': 'completed'}, 'r1')
        assert entries(host) == []
        # Another writer (its own connection, no agenda): found by rowid at the next due().
        other = sqlite3.connect(host.root / 'host.sqlite3')
        other.execute("INSERT OR REPLACE INTO quota_checks VALUES ('', 'e1', ?)",
                      (json.dumps({'episode_id': 'e1', 'status': 'scheduled', 'due_at': 5}),))
        other.commit()
        other.close()
        assert host.agenda.due(10.0) == [('quota_episode', '', 'e1', 5.0)]
        assert host.agenda.due(4.0) == []
        # Dropped while running: the journal write still commits, and the next due() rebuilds from the journal.
        host.store.db.execute('DROP TABLE agenda')
        host.store.db.commit()
        watch = {'session': 'cc-w', 'phase': 'armed', 'conversation': 'cc-w', 'generation': 1}
        host.store.put('watch_coverage', '', watch, 'watch:cc-w')
        assert host.store.get('watch_coverage', '', 'watch:cc-w') == watch
        assert ('watch', '', 'watch:cc-w', 0.0) in host.agenda.due(10.0)
        incremental = entries(host)
        host.agenda.rebuild()
        assert entries(host) == incremental == [('quota_episode', '', 'e1', 5.0), ('watch', '', 'watch:cc-w', 0.0)]
        # A row the agenda names but that is gone owes nothing: the pass that meets it cancels its entry.
        host.store.db.execute("DELETE FROM quota_checks WHERE rid='e1'")
        host.store.db.commit()
        host.supervisor.quota_wake.tick(10.0)
        assert entries(host) == [('watch', '', 'watch:cc-w', 0.0)]
        close(host)
        db = sqlite3.connect(tmp_path / 'state' / 'host.sqlite3')
        db.execute('DROP TABLE agenda')
        db.commit()
        db.close()
        host = host_at(tmp_path)  # a dropped table is rebuilt at the next start
        assert entries(host) == [('watch', '', 'watch:cc-w', 0.0)]
        assert asyncio.run(host.dispatch({'method': 'health', 'params': {}}))['agenda'] == 1
    finally:
        close(host)


def test_a_start_by_index_walks_only_unsettled_cards_and_what_the_agenda_names(tmp_path):
    host = host_at(tmp_path)
    try:
        settled = [ended(host)['native_uuid'] for _ in range(4)]  # finished: settled cards, never read by a start
        unproved = ended(host, owner='unknown', state='ownership_unknown')
        named = ended(host)
        host.store.put('watch_coverage', '', {'session': 'cc-p', 'phase': 'armed', 'conversation': named['execution_id'],
                                              'generation': 1}, 'watch:cc-p')
        assert host.catalog.serving()
        assert sorted(host.cards_where("state='ownership_unknown'")) == [unproved['native_uuid']]
        close(host)
        host = host_at(tmp_path)
        startup = host.load_health()['startup']
        # Walked: the unsettled card and the record the armed watch names; the four settled cards are never read.
        assert (startup['walk'], startup['reconstructed'], startup['finished_skipped']) == ('index', 2, 0), startup
        assert host.store.get('sessions', unproved['native_uuid'])['owner'] == 'gone'  # walked: proved gone
        host.store.older_writer = True  # an older writer's start is never by index
        assert host.walk_at_start(host.unsettled_at_start()) is None
        host.store.older_writer = False
        close(host)
        # The third start: the second rewrote both walked records, one with no card change; its card followed the
        # record's rowid ([ap:BQKQDF] 95 (ii)), so the Catalog serves at once and nothing is owed (the watch closed).
        host = host_at(tmp_path)
        startup = host.load_health()['startup']
        assert host.catalog.serving() and host.catalog.unverified() == []
        assert (startup['walk'], startup['reconstructed'], startup['finished_skipped']) == ('index', 0, 0), startup
        close(host)
        # Another writer (no hooks: yesterday's host) rewrites a settled record: the next start reads exactly that one,
        # by the Catalog's pending repair range (95 (i)), judges it finished, and reads no other record.
        other = sqlite3.connect(tmp_path / 'state' / 'host.sqlite3')
        text = other.execute('SELECT record FROM sessions WHERE sid=?', (settled[0],)).fetchone()[0]
        other.execute('INSERT OR REPLACE INTO sessions VALUES (?,?)', (settled[0], text))
        other.commit()
        other.close()
        host = host_at(tmp_path)
        startup = host.load_health()['startup']
        assert not host.catalog.serving()  # its repair is pending: the cards cannot vouch for that record yet
        assert (startup['walk'], startup['reconstructed'], startup['finished_skipped']) == ('index', 0, 1), startup
        host.catalog.run_pending(budget=60)
        assert host.catalog.serving() and host.catalog.unverified() == []
    finally:
        close(host)


def test_the_retirement_kind_names_only_retirements_in_flight_and_the_start_reads_no_other_observation(tmp_path,
                                                                                                    monkeypatch):
    d = agenda_module.derive
    assert all(d('observations', {'retirement': {'phase': phase}}) == {'retirement': None}
               for phase in agenda_module.RETIREMENT_PHASES)
    for body in ({'retirement': {'phase': 'owner_exited'}}, {'retirement': None}, {'status': 'armed'}, None):
        assert d('observations', body) == {}, body
    host = host_at(tmp_path)
    try:
        def observation(oid, phase=None):
            row = {'observation_id': oid, 'owner': {'session': 'cc-' + str(uuid.uuid4()), 'generation': 1},
                   'status': 'armed'}
            if phase:
                row['retirement'] = {'phase': phase, 'operation_id': 'op'}
            host.store.put('observations', '', row, oid)
            return row
        for n in range(50):
            observation(f'plain-{n}')  # the history the start never reads
        observation('flying', 'shutdown_issued')
        observation('done', 'intended')
        observation('done', 'owner_exited')  # its retirement ended: the entry leaves with it
        assert [e for e in entries(host) if e[0] == 'retirement'] == [('retirement', '', 'flying', None)]
        assert host.agenda.due(9e9) == []  # owed to the start, never to a clock pass
        # Another writer's in-flight row is found by rowid; a dropped table is rebuilt from $.retirement.phase alone.
        other = sqlite3.connect(tmp_path / 'state' / 'host.sqlite3')
        other.execute("INSERT OR REPLACE INTO observations VALUES ('', 'foreign', ?)", (json.dumps(
            {'observation_id': 'foreign', 'owner': {'session': 'cc-' + str(uuid.uuid4()), 'generation': 1},
             'retirement': {'phase': 'frozen'}}),))
        other.execute("INSERT OR REPLACE INTO observations VALUES ('', 'broken', 'not json')")
        other.commit()
        other.close()
        assert sorted(rid for sid, rid, _ in host.agenda.entries('retirement')) == ['flying', 'foreign']
        incremental = entries(host)
        host.agenda.rebuild()
        assert entries(host) == incremental
        # recover_frozen_retirements reads the entries' rows by key and no other observation.
        read = []
        monkeypatch.setattr(host.store, 'records', lambda table, *a, **k: (_ for _ in ()).throw(
            AssertionError('a whole-table read: ' + table)) if table == 'observations' else [])
        original_get = host.store.get
        monkeypatch.setattr(host.store, 'get', lambda table, sid, key=None: (
            read.append(key) if table == 'observations' else None) or original_get(table, sid, key))
        assert sorted(row['observation_id'] for row in host.observations.in_flight_retirements()) == ['flying', 'foreign']
        host.observations.recover_frozen_retirements()  # no frozen owner process to finish: nothing is signalled
        assert set(read) <= {'flying', 'foreign'}
    finally:
        close(host)
