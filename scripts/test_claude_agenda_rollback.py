"""Line E · the agenda believes only what committed ([ap:NJTCZZ] item 2; Audit 1 F2).

The agenda remembers two things about its own work: the rowids it derived at their write point (a later repair need not
derive them again) and the position it last derived through. Both must describe committed rows only. A journal
transaction that rolls back gives its rowids back to SQLite, and the detached restart writer (``restart_state.journal``,
its own connection) may commit an operation under one of them; a catch-up or rebuild that fails must leave the position
where it committed. Otherwise a pending transition is skipped as already derived, the position moves past it, and the
start admission, which reads only the agenda's entries and the rows past its position, no longer refuses the start that
the full read refuses. Both sync modes: a rollback reaches the agenda through the store's two funnels in either.
"""
import json
import os
import sqlite3
import uuid

import pytest

from claude_headless import agenda as agenda_module, catalog, syncer
from claude_headless.host import Host
from claude_headless.host_start import start_admission
from claude_headless.restart_state import journal, physical_pending, read_operations, read_operations_owed
from claude_headless.store import Store
from test_claude_catalog_v1 import Clock, MONO, NOW, auth, builder
from test_claude_hygiene_admission import PENDING, RELEASED, operation


@pytest.fixture(params=['inline', 'group'])
def sync(request):
    previous = syncer.start_override(request.param)
    yield request.param
    syncer.start_override(previous)


def written(root, n=2):
    store = Store(root)
    try:
        with store.batch():
            for index in range(n):
                sid = str(uuid.UUID(int=index + 1, version=4))
                store.put('sessions', sid, {
                    'native_uuid': sid, 'execution_id': 'cc-' + sid, 'generation': 1, 'state': 'exited',
                    'owner': 'gone', 'role': 'worker', 'labels': {'title': f'fixture {index}'},
                    'pending_message_uuids': [], 'session_directory_missing': True,
                    'first_launched_at': NOW - 1000, 'last_activity_at': NOW - 10})
    finally:
        store.db.close()


def open_host(root):
    return Host(root, root.parent / 'agenda.sock', launch_builder=builder, auth_check=auth, clock=Clock(NOW),
                monotonic=Clock(MONO))


def close(host):
    host.store.db.close()
    os.close(host.host_lock)


def started(root):
    written(root)
    host = open_host(root)
    assert host.catalog.run_pending(budget=60)
    host.agenda.due(NOW)
    return host


def foreign(root, rid, transition):
    """Another process's write (no agenda hook): it takes whatever rowid SQLite hands out now."""
    db = sqlite3.connect(root / 'host.sqlite3')
    try:
        rowid = db.execute('INSERT OR REPLACE INTO observer_recoveries VALUES (?,?,?)',
                           ('', rid, json.dumps(operation(rid, transition)))).lastrowid
        db.commit()
    finally:
        db.close()
    return rowid


def committed_position(root):
    db = sqlite3.connect(f'file:{root / "host.sqlite3"}?mode=ro', uri=True)
    try:
        row = db.execute("SELECT value FROM meta WHERE key='agenda_through'").fetchone()
        return json.loads(row[0])['observer_recoveries'] if row else None
    finally:
        db.close()


def admission(root):
    """What the start admission judges (the owed read) beside what the full read would judge, and its verdict."""
    owed = [row['operation_id'] for row in read_operations_owed(root) if physical_pending(row)]
    full = [row['operation_id'] for row in read_operations(root) if physical_pending(row)]
    try:
        with start_admission(root):
            verdict = None
    except RuntimeError as error:
        verdict = str(error)
    return owed, full, verdict


def refused(root, operation_ids):
    owed, full, verdict = admission(root)
    assert owed == full == operation_ids, (owed, full)
    assert verdict is not None and verdict.startswith('unfinished physical transition ' + operation_ids[0]), verdict


def deferred_constraint(db):
    """A COMMIT that fails: a deferred foreign key, violated inside the transaction it is planted in."""
    db.execute('PRAGMA foreign_keys=ON')
    db.execute('CREATE TEMP TABLE IF NOT EXISTS fk_parent(id INTEGER PRIMARY KEY)')
    db.execute('CREATE TEMP TABLE IF NOT EXISTS fk_child(pid INTEGER REFERENCES fk_parent(id) '
               'DEFERRABLE INITIALLY DEFERRED)')
    return lambda: db.execute('INSERT INTO temp.fk_child VALUES (1)')


# ------------------------------------------------------------------------------------- rolled-back write-point rowids

@pytest.mark.parametrize('how', ['raise', 'commit'])
def test_a_rolled_back_journal_rowid_never_hides_another_writers_transition(tmp_path, sync, how):
    """Audit 1's one-row case: the host's batch rolls back (``raise``: an error inside it; ``commit``: its COMMIT
    fails after the commit loop wrote a record and its card), a raw foreign write reuses the journal row's rowid, and
    the host catches up."""
    root = tmp_path / 'state'
    host = started(root)
    closed = False
    try:
        sid = str(uuid.UUID(int=1, version=4))
        committed = host.store.get('sessions', sid)
        violate = deferred_constraint(host.store.db) if how == 'commit' else None
        with pytest.raises(RuntimeError if how == 'raise' else sqlite3.IntegrityError):
            with host.store.batch():
                host.store.put('sessions', sid, dict(committed, labels={'title': 'never committed'}))
                host.store.put('observer_recoveries', '', operation('rolled back', PENDING), 'rolled back')
                if violate is None:
                    raise RuntimeError('roll back the journal transaction')
                violate()
        assert host.store.get('observer_recoveries', '', 'rolled back') is None
        # The Catalog's rollback handling ran beside the agenda's: the card is the committed record's.
        assert catalog.session(host.store.db, id='cc-' + sid)['row'] == catalog.rules.card_of(committed)
        reused = foreign(root, 'external restart', PENDING)
        host.agenda.due(NOW)
        assert committed_position(root) >= reused  # the catch-up moved past the reused rowid ...
        close(host)
        closed = True
        refused(root, ['external restart'])  # ... and derived it: the start still refuses, as the full read does
    finally:
        if not closed:
            close(host)


def test_the_detached_restart_writer_is_never_hidden_by_rolled_back_host_rowids(tmp_path, sync):
    """Audit 1's production-API case: ObserverRecovery.admit_transition and transition_update on the host's connection
    (rolled back), then on the detached restart writer's own connection (committed) under the same rowids."""
    root = tmp_path / 'state'
    host = started(root)
    request = {'kind': 'restart', 'mode': 'warm', 'account': None, 'notify': False,
               'namespace': {'state_root': str(root), 'socket_path': str(root.parent / 'agenda.sock')},
               'manager': {'policy': 'none'}}
    recipe = {'old_host': {}}
    rolled_back, external = str(uuid.uuid4()), str(uuid.uuid4())
    closed = False
    try:
        with pytest.raises(RuntimeError, match='roll back'):
            with host.store.batch():
                host.observer_recovery.admit_transition(rolled_back, request, recipe)
                host.observer_recovery.transition_update(rolled_back, fields={'host_stop_intended': True})
                raise RuntimeError('roll back the host journal batch')
        assert host.observer_recovery.read(rolled_back) is None
        with journal(root) as owner:
            owner.admit_transition(external, request, recipe)
            row = owner.transition_update(external, fields={'host_stop_intended': True})
        assert physical_pending(row)
        host.agenda.due(NOW)
        assert [rid for _, rid, _ in host.agenda.entries('transition')] == [external]
        close(host)
        closed = True
        refused(root, [external])  # the pending operation the public start read selects, refused as the full read
        with pytest.raises(RuntimeError, match='unfinished physical transition ' + external):
            open_host(root)  # and a real start refuses it
    finally:
        if not closed:
            close(host)


def test_an_unbatched_journal_write_whose_commit_fails_leaves_no_trusted_rowid(tmp_path, sync, monkeypatch):
    """The second funnel: Store.put's own commit fails (here a deferred constraint at COMMIT); the store reports it."""
    root = tmp_path / 'state'
    host = started(root)
    closed = False
    try:
        violate = deferred_constraint(host.store.db)
        keep = host.agenda.keep

        def keep_then_violate(*args, **kwargs):
            keep(*args, **kwargs)
            violate()
        monkeypatch.setattr(host.agenda, 'keep', keep_then_violate)
        with pytest.raises(sqlite3.IntegrityError):
            host.store.put('observer_recoveries', '', operation('failed commit', PENDING), 'failed commit')
        monkeypatch.undo()
        host.store.db.rollback()  # the abandoned write is gone, as SQLite itself leaves it after an I/O error at COMMIT
        assert host.store.get('observer_recoveries', '', 'failed commit') is None
        foreign(root, 'external restart', PENDING)
        host.agenda.due(NOW)
        close(host)
        closed = True
        refused(root, ['external restart'])
    finally:
        if not closed:
            close(host)


# ------------------------------------------------------------------------------------ rolled-back catch-up position

@pytest.mark.parametrize('fault', ['inside', 'commit'])
def test_a_rolled_back_catch_up_leaves_the_position_where_it_committed(tmp_path, sync, monkeypatch, fault):
    """``inside``: the catch-up runs inside a batch that then rolls back; ``commit``: the catch-up's own COMMIT fails.
    Either way the next catch-up derives the same rows again, and a later successful one cannot move the committed
    position past a row nobody derived."""
    root = tmp_path / 'state'
    host = started(root)
    closed = False
    try:
        position = committed_position(root)
        foreign(root, 'released', RELEASED['refused'])
        foreign(root, 'pending', PENDING)
        if fault == 'inside':
            with pytest.raises(RuntimeError, match='roll back'):
                with host.store.batch():
                    host.agenda.due(NOW)  # derives both rows and writes its position in the outer transaction
                    raise RuntimeError('roll back the catch-up with its batch')
        else:
            violate, write = deferred_constraint(host.store.db), host.agenda.write

            def write_then_violate(*args):
                write(*args)
                violate()
            monkeypatch.setattr(host.agenda, 'write', write_then_violate)
            with pytest.raises(sqlite3.IntegrityError):
                host.agenda.due(NOW)  # its own batch: derives both rows, writes its position, COMMIT fails
            monkeypatch.undo()
        assert committed_position(root) == position
        foreign(root, 'later', RELEASED['cancelled'])
        host.agenda.due(NOW)  # recovered: derives every row past the committed position, the rolled-back two included
        assert sorted(rid for _, rid, _ in host.agenda.entries('transition')) == ['pending']
        close(host)
        closed = True
        refused(root, ['pending'])
    finally:
        if not closed:
            close(host)


def test_a_rolled_back_rebuild_is_owed_again(tmp_path, sync, monkeypatch):
    """A failed agenda write makes a rebuild owed; when that rebuild's COMMIT fails (after it derived every row and
    wrote its position), the rebuild is still owed: its position and its reset of the remembered rowids are never
    taken on, so nothing it would have derived is lost."""
    root = tmp_path / 'state'
    host = started(root)
    closed = False
    try:
        derive = agenda_module.derive
        monkeypatch.setattr(agenda_module, 'derive', lambda table, body: (_ for _ in ()).throw(
            RuntimeError('derivation bug (planted)')))
        host.store.put('observer_recoveries', '', operation('underived', PENDING), 'underived')  # still commits
        monkeypatch.setattr(agenda_module, 'derive', derive)
        assert host.observer_recovery.read('underived') is not None
        violate, remember = deferred_constraint(host.store.db), host.agenda.remember

        def remember_then_violate(heads):
            remember(heads)
            violate()
        monkeypatch.setattr(host.agenda, 'remember', remember_then_violate)
        with pytest.raises(sqlite3.IntegrityError):
            host.agenda.due(NOW)  # the owed rebuild: every row derived, its position written, then its COMMIT fails
        monkeypatch.undo()
        foreign(root, 'later', RELEASED['ready'])
        host.agenda.due(NOW)  # the rebuild again, this time committed
        assert sorted(rid for _, rid, _ in host.agenda.entries('transition')) == ['underived']
        incremental = sorted(tuple(row) for row in host.store.db.execute('SELECT * FROM agenda'))
        host.agenda.rebuild()
        assert sorted(tuple(row) for row in host.store.db.execute('SELECT * FROM agenda')) == incremental
        close(host)
        closed = True
        refused(root, ['underived'])
    finally:
        if not closed:
            close(host)


# --------------------------------------------------------------------------------- nothing changes when it commits

def test_a_committed_write_point_row_is_not_derived_again_and_gains_no_commit(tmp_path, sync):
    """Where nothing rolls back the agenda writes exactly what it wrote before: one commit for an unbatched journal
    write, and the next catch-up moves the position without deriving that row again."""
    root = tmp_path / 'state'
    host = started(root)
    try:
        statements = []
        host.store.db.set_trace_callback(statements.append)
        host.store.put('observer_recoveries', '', operation('own', PENDING), 'own')
        assert sum(text.strip().upper() == 'COMMIT' for text in statements) == 1
        statements.clear()
        host.agenda.due(NOW)
        host.store.db.set_trace_callback(None)
        writes = [text for text in statements if text.lstrip().upper().startswith(('INSERT', 'DELETE', 'UPDATE'))]
        assert len(writes) == 1 and 'INTO meta' in writes[0], writes  # the position, and no entry derived again
        assert [rid for _, rid, _ in host.agenda.entries('transition')] == ['own']
    finally:
        close(host)
