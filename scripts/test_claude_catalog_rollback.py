"""Line A · a background card transaction that rolls back is never believed done ([ap:NJTCZZ] item 1; Audit 1 F1).

The Catalog's background passes (a first build, a repair after another writer, a restage, a stale card's repair) run in
steps, each one transaction on the core's connection. Whatever fails inside a step (a later row, a finished pass's
facts, the COMMIT itself) rolls back every card that step wrote, so the step's progress must roll back with them: the
pass keeps its position and its place in the queue, and a stale marker stays until its repair commits. After the fault
clears, every rolled-back card is written again; the public answers equal the committed records; nothing is announced
ready, and no restart vouches for a card, before it is there. Both sync modes, since the step commits on the core's
connection in either. Fault plants go through the Catalog object; the answers come from the Catalog's public questions
(no test reads ``cards``).
"""
import json
import os
import sqlite3
import uuid

import pytest

from claude_headless import catalog, syncer
from claude_headless.host import Host
from claude_headless.store import Store
from test_claude_catalog_v1 import Clock, MONO, NOW, auth, builder

KINDS = ('build', 'repair', 'restage', 'stale')
N = 3


@pytest.fixture(params=['inline', 'group'])
def sync(request):
    previous = syncer.start_override(request.param)
    yield request.param
    syncer.start_override(previous)


def record(index, title='fixture'):
    sid = str(uuid.UUID(int=index + 1, version=4))
    return {'native_uuid': sid, 'execution_id': 'cc-' + sid, 'generation': 1, 'state': 'exited', 'owner': 'gone',
            'role': 'worker', 'labels': {'title': f'{title} {index}'}, 'pending_message_uuids': [],
            'session_directory_missing': True, 'first_launched_at': NOW - 1000, 'last_activity_at': NOW - 10}


def written(root):
    """N committed records, written by a bare store (no hooks), as before any card exists."""
    store = Store(root)
    try:
        with store.batch():
            for index in range(N):
                store.put('sessions', record(index)['native_uuid'], record(index))
    finally:
        store.db.close()
    return [record(index)['native_uuid'] for index in range(N)]


def open_host(root):
    return Host(root, root.parent / 'rollback.sock', launch_builder=builder, auth_check=auth, clock=Clock(NOW),
                monotonic=Clock(MONO))


def close(host):
    host.store.db.close()
    os.close(host.host_lock)


def other_writer(root, sql, rows):
    db = sqlite3.connect(root / 'host.sqlite3')
    try:
        db.executemany(sql, rows)
        db.commit()
    finally:
        db.close()


def owed(kind, root, monkeypatch):
    """A host owing one background pass of ``kind`` over the N committed records: (host, sids)."""
    sids = written(root)
    host = open_host(root)
    if kind == 'build':
        return host, sids
    assert host.catalog.run_pending(budget=60)
    if kind == 'repair':  # another writer (yesterday's host: no hooks) rewrote every record: new rowids
        close(host)
        other_writer(root, 'INSERT OR REPLACE INTO sessions(sid,record) VALUES (?,?)',
                     [(sid, json.dumps(record(i, 'rewritten'))) for i, sid in enumerate(sids)])
        host = open_host(root)
    elif kind == 'restage':  # rewritten in place, as Store.migrate does (rowids kept): only a restage restages them
        other_writer(root, 'UPDATE sessions SET record=? WHERE sid=?',
                     [(json.dumps(record(i, 'migrated')), sid) for i, sid in enumerate(sids)])
        host.catalog.rebuild(all=True)
    else:  # each record's own card write failed: the record committed, its card is stale
        stage = host.catalog.stage_record
        monkeypatch.setattr(host.catalog, 'stage_record', lambda *args, **kwargs: (_ for _ in ()).throw(
            sqlite3.OperationalError('disk I/O error (planted)')))
        for i, sid in enumerate(sids):
            host.store.put('sessions', sid, record(i, 'changed'))
        monkeypatch.setattr(host.catalog, 'stage_record', stage)
    return host, sids


def queue(host):
    state = host.catalog.health()['catalog_state']
    return state['work'], state['stale']


def answers(host):
    """The cards as the Catalog's public questions answer them, by id."""
    from claude_headless.catalog.questions import CURRENCY
    rows = catalog.inventory(host.store.db, by='all', purpose='maintenance')['rows']
    assert all(row['card1']['format'] == 'card/1' for row in rows)  # H2.1-wire's additive stored form
    return {row['id']: {key: value for key, value in row.items()
                       if key not in {*CURRENCY, 'card1', 'writer'}} for row in rows}


def expected(host, sids):
    """Each committed record's card, from the record (the one rule)."""
    return {'cc-' + sid: catalog.rules.card_of(host.store.get('sessions', sid)) for sid in sids}


def plant(host, monkeypatch, fault, last):
    """One failure inside the next step's transaction: ``row`` (the last record's restage raises before its card is
    written), ``finish`` (the pass finished its last row and wrote its facts, then fails), or ``commit`` (the step's
    COMMIT itself fails: a deferred constraint planted beside the last card)."""
    fired = []
    if fault == 'commit':
        db = host.store.db
        db.execute('PRAGMA foreign_keys=ON')  # outside any transaction
        db.execute('CREATE TEMP TABLE fk_parent(id INTEGER PRIMARY KEY)')
        db.execute('CREATE TEMP TABLE fk_child(pid INTEGER REFERENCES fk_parent(id) DEFERRABLE INITIALLY DEFERRED)')
    if fault == 'finish':
        finish = host.catalog.finish

        def failing_finish(work):
            finish(work)
            if not fired:
                fired.append(fault)
                raise sqlite3.OperationalError('disk I/O error (planted after the last row)')
        monkeypatch.setattr(host.catalog, 'finish', failing_finish)
        return fired
    restage = host.catalog.restage_row

    def failing_restage(rowid, sid, raw):
        if sid != last or fired:
            return restage(rowid, sid, raw)
        fired.append(fault)
        if fault == 'row':
            raise sqlite3.OperationalError('disk I/O error (planted)')
        restage(rowid, sid, raw)
        host.store.db.execute('INSERT INTO temp.fk_child VALUES (1)')  # the COMMIT will refuse the transaction
    monkeypatch.setattr(host.catalog, 'restage_row', failing_restage)
    return fired


CASES = [(kind, fault) for kind in KINDS for fault in ('row', 'finish', 'commit')
         if not (kind == 'stale' and fault == 'finish')]  # a stale repair has no finished-pass facts


@pytest.mark.parametrize('kind,fault', CASES)
def test_a_rolled_back_background_step_keeps_its_work_and_every_card_is_written_again(tmp_path, monkeypatch, sync,
                                                                                    kind, fault):
    root = tmp_path / 'state'
    host, sids = owed(kind, root, monkeypatch)
    try:
        before = queue(host)
        work, stale = before
        assert (stale == N) if kind == 'stale' else ([w['kind'] for w in work] == [kind]), before
        was_ready = host.catalog.ready
        fired = plant(host, monkeypatch, fault, sids[-1])
        assert host.catalog.step(budget=60) is False and fired == [fault]
        # Nothing the rollback undid is believed: the pass keeps its position and its place, every marker stays,
        # and nothing that was not ready is announced ready.
        assert queue(host) == before
        assert host.catalog.ready is was_ready
        if kind != 'restage':  # a restage runs while the cards answer; every other pass holds readiness back
            assert not was_ready and 'catalog' not in host.catalog.health()
        # The fault has cleared: the next steps write every card that rolled back, then announce.
        assert host.catalog.run_pending(budget=60)
        assert queue(host) == ([], 0)
        assert answers(host) == expected(host, sids)
        assert 'catalog' in host.catalog.health()
        # A restart vouches for exactly what committed.
        close(host)
        host = open_host(root)
        assert host.catalog.run_pending(budget=60)
        assert answers(host) == expected(host, sids)
    finally:
        close(host)
