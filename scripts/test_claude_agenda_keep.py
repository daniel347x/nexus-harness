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


def test_a_start_by_index_walks_only_unsettled_cards_and_what_the_agenda_names(tmp_path, monkeypatch):
    from claude_headless import host as host_module
    monkeypatch.setattr(host_module, 'START_BY_INDEX', True)  # off in leg 1 (host.START_BY_INDEX); proven here
    host = host_at(tmp_path)
    try:
        for _ in range(4):
            ended(host)  # finished: settled cards, never read by the next start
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
    finally:
        close(host)
