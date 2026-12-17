"""SessionPins over Room.marks with I-3 attested writes on private tmp_path stores.

Every read (`get`, `all`) goes strictly through paginated `Room.marks`; every write
attests a session caller (`OPENCODE_SESSION_ID` here) before committing inside
`MarkStore.batch()`. What survives is the accepted key grammar, key validation before
any write, program clear/re-star retention, Keep never inventing a star, fresh reads,
one-transaction batches and Undo that never overwrites a newer pin. The deleted
retained()/snapshot()/standing()/star_new_program() surfaces and the legacy JSON pin
file are not exercised because they are gone.
"""
import sqlite3

import pytest

from engine.mark import MarkStore
from engine.mark import schema as mark_schema
from engine.purge import schema as purge_schema
from engine.state import schema as state_schema
from engine.store import Store, Tx
from oc_pins import SessionPins


SESSION = 'session:claude:cc-01234567-89ab-cdef-0123-456789abcdef'
CLAUDE_SID = 'cc-01234567-89ab-cdef-0123-456789abcdef'
OPENCODE_SID = 'ses_12345678'
AGY_SID = 'agy-01234567-89ab-cdef-0123-456789abcdef'
ACTOR_SID = 'ses_actor0001'


def seed_session(store, sid, engine):
    with store.write('state') as tx:
        tx.execute(
            "INSERT INTO sessions (id, engine, role, holds_seat, covered_seq, close_on_done) "
            "VALUES (?, ?, 'primary', 0, 0, 0)",
            (sid, engine),
        )


def open_marks_store(path):
    store = Store.open(path, create=True)
    state_schema.ensure(store)
    mark_schema.ensure(store)
    purge_schema.ensure(store)
    for sid, engine in ((ACTOR_SID, 'opencode'), (CLAUDE_SID, 'claude'),
                        (OPENCODE_SID, 'opencode'), (AGY_SID, 'antigravity')):
        seed_session(store, sid, engine)
    return store


@pytest.fixture
def marks_store(tmp_path, monkeypatch):
    """One private migrated engine store with the attested actor and Room-visible session rows."""
    monkeypatch.setattr(Tx, 'event', lambda self, *a, **kw: None, raising=False)
    path = tmp_path / 'engine.sqlite3'
    store = open_marks_store(path)
    try:
        yield store, path, {'OPENCODE_SESSION_ID': ACTOR_SID}
    finally:
        store.close()


def mark_snapshot(path):
    """The exact mark rows a read-only or no-op call must leave untouched."""
    with sqlite3.connect(str(path)) as db:
        db.row_factory = sqlite3.Row
        return {table: [dict(row) for row in db.execute(f'SELECT * FROM {table} ORDER BY rowid')]
                for table in ('mark_marks', 'mark_tag_defs', 'mark_notes', 'mark_note_parts',
                              'mark_views', 'mark_history')}


def test_engine_store_default_and_set_unset(marks_store):
    store, path, env = marks_store
    pins = SessionPins(store=store, clock=lambda: 123.456)
    assert pins.all() == {}
    assert pins.set(SESSION, environ=env) is True
    assert pins.get(SESSION) == {'pinned_at': 123.456}
    assert pins.set(SESSION, False, environ=env) is False
    assert pins.get(SESSION) is None and pins.all() == {}


def test_contract_key_forms(marks_store):
    store, path, env = marks_store
    pins = SessionPins(store=store)
    keys = [SESSION, SESSION + '/agent-a9bc_123-xyz', 'session:opencode:ses_12345678', 'program:5CKYAT',
            'session:antigravity:agy-01234567-89ab-cdef-0123-456789abcdef']
    for key in keys:
        pins.set(key, environ=env)
    # Wire keys name an engine only when Room.session records that engine; an unrowed
    # subagent key stays engine-free rather than inferring 'claude' from its cc- prefix.
    assert set(pins.all()) == {
        SESSION,
        'session:' + CLAUDE_SID + '/agent-a9bc_123-xyz',
        'session:opencode:ses_12345678',
        'program:5CKYAT',
        'session:antigravity:agy-01234567-89ab-cdef-0123-456789abcdef',
    }


@pytest.mark.parametrize('key', ['', None, '5CKYAT', 'program:bad', 'program:abcdef',
                                'session:claude:cc-NOT-A-UUID', 'session:opencode:ses_',
                                'session:antigravity:agy-NOT-A-UUID',
                                'session:antigravity:agy-01234567-89ab-cdef-0123-456789abcdef/agent-x',
                                SESSION.upper(), SESSION + '/agent-'])
def test_bad_key_raises_before_writing(marks_store, key):
    store, path, env = marks_store
    pins = SessionPins(store=store)
    with pytest.raises(ValueError):
        pins.set(key, environ=env)
    assert pins.all() == {}


def test_all_returns_a_copy_and_every_call_reads_fresh(marks_store):
    store, path, env = marks_store
    pins = SessionPins(store=store, clock=lambda: 1)
    pins.set(SESSION, environ=env)
    data = pins.all()
    assert data == {SESSION: {'pinned_at': 1}}
    data[SESSION]['pinned_at'] = 99
    assert pins.get(SESSION) == {'pinned_at': 1}
    other = SessionPins(store=store, clock=lambda: 2)   # a second object sees the same store, immediately
    assert other.get(SESSION) == {'pinned_at': 1}


def test_no_cap_or_eviction(marks_store):
    store, path, env = marks_store
    pins = SessionPins(store=store, clock=lambda: 1)
    keys = [f'program:{n:06d}' for n in range(5000)]
    pins.apply_batch([(key, pins._set_change(key, True)) for key in keys], environ=env)
    assert len(pins.all()) == 5000
    assert pins.get('program:000000') == {'pinned_at': 1}


def test_set_merges_and_mark_removal_with_unstar(marks_store):
    store, path, env = marks_store
    pins = SessionPins(store=store, clock=lambda: 5)
    assert pins.set('program:5CKYAT', environ=env) is True
    assert pins.mark('program:5CKYAT', 'keep', environ=env) is True
    assert pins.get('program:5CKYAT') == {'pinned_at': 5, 'mark': 'keep'}
    pins.clock = lambda: 99
    assert pins.set('program:5CKYAT', environ=env) is True  # A repeated star keeps the exact entry.
    assert pins.get('program:5CKYAT') == {'pinned_at': 5, 'mark': 'keep'}
    assert pins.mark('program:5CKYAT', None, environ=env) is True
    assert pins.get('program:5CKYAT') == {'pinned_at': 5}
    pins.mark('program:5CKYAT', 'keep', environ=env)
    assert pins.set('program:5CKYAT', False, environ=env) is False
    assert pins.get('program:5CKYAT') is None and pins.all() == {}
    assert pins.set('program:5CKYAT', environ=env) is True
    assert pins.get('program:5CKYAT') == {'pinned_at': 5, 'mark': 'keep'}


def test_program_off_on_preserves_full_entry_across_instances(marks_store):
    store, path, env = marks_store
    key, other = 'program:5CKYAT', SESSION
    SessionPins(store=store, clock=lambda: 12.345).set(key, environ=env)
    SessionPins(store=store, clock=lambda: 12.345).mark(key, 'keep', environ=env)
    SessionPins(store=store, clock=lambda: 12.345).set(other, environ=env)
    entry = {'pinned_at': 12.345, 'mark': 'keep'}
    assert SessionPins(store=store).all() == {key: entry, other: {'pinned_at': 12.345}}
    for clear in (False, True):
        pins = SessionPins(store=store, clock=lambda: 9999)
        if clear:
            assert pins.remove_many([key, key], environ=env) == {key: entry}
        else:
            assert pins.set(key, False, environ=env) is False
        assert pins.get(key) is None
        assert key not in pins.all()
        before = mark_snapshot(path)
        assert pins.mark(key, 'keep', environ=env) is False
        assert pins.mark(key, None, environ=env) is False
        assert pins.set(key, False, environ=env) is False
        assert pins.remove_many([key], environ=env) == {}
        assert mark_snapshot(path) == before   # No hidden Keep edit or repeated-off write.
        assert SessionPins(store=store, clock=lambda: 9999).set(key, environ=env) is True
        assert SessionPins(store=store).all() == {key: entry, other: {'pinned_at': 12.345}}


def test_program_clear_restar_then_undo_keeps_newer_active_fields(marks_store):
    store, path, env = marks_store
    pins = SessionPins(store=store, clock=lambda: 1)
    original = {'pinned_at': 0.5, 'mark': 'keep'}
    pins.restore({'program:5CKYAT': original}, environ=env)
    removed = pins.remove_many(['program:5CKYAT'], environ=env)
    pins.clock = lambda: 99
    pins.set('program:5CKYAT', environ=env)
    assert pins.get('program:5CKYAT') == original
    pins.mark('program:5CKYAT', None, environ=env)  # A real edit after reactivation wins over old Undo.
    before = mark_snapshot(path)
    assert pins.restore(removed, environ=env) == {}
    assert mark_snapshot(path) == before
    assert pins.get('program:5CKYAT') == {'pinned_at': 0.5}


def test_legacy_wsl_stars_json_is_never_read_or_written(marks_store, tmp_path, monkeypatch):
    store, path, env = marks_store
    monkeypatch.setenv('HOME', str(tmp_path / 'home'))
    legacy = tmp_path / 'home' / '.local/state/opencode-companion/transcription-pane/session-pins.json'
    legacy.parent.mkdir(parents=True)
    legacy.write_bytes(b'{"schemaVersion":1,"pins":{"program:OLD001":{"pinned_at":1}}}')
    before = legacy.read_bytes()
    assert SessionPins(store=store).all() == {}
    assert legacy.read_bytes() == before


def test_session_unstar_still_discards_the_entry(marks_store):
    store, path, env = marks_store
    pins = SessionPins(store=store, clock=lambda: 1)
    pins.restore({SESSION: {'pinned_at': 0, 'mark': 'keep'}}, environ=env)
    pins.set(SESSION, False, environ=env)
    assert pins.all() == {}
    # Session clears are not retained: a re-star starts a new pin at the current clock.
    pins.set(SESSION, environ=env)
    assert pins.get(SESSION) == {'pinned_at': 1}


def test_mark_never_creates_a_star_and_validates_before_writing(marks_store):
    store, path, env = marks_store
    pins = SessionPins(store=store)
    assert pins.mark('program:5CKYAT', 'keep', environ=env) is False
    assert pins.mark('program:5CKYAT', None, environ=env) is False
    assert pins.get('program:5CKYAT') is None and pins.all() == {}
    with pytest.raises(ValueError):
        pins.mark('program:5CKYAT', 'maybe', environ=env)
    with pytest.raises(ValueError):
        pins.mark('not a key', 'keep', environ=env)
    assert pins.all() == {}


def test_remove_many_and_restore_round_trip(marks_store):
    store, path, env = marks_store
    pins = SessionPins(store=store, clock=lambda: 10)
    pins.set(SESSION, environ=env)
    pins.mark(SESSION, 'keep', environ=env)
    pins.set('program:5CKYAT', environ=env)
    pins.set('program:000000', environ=env)
    original = pins.all()
    removed = pins.remove_many([SESSION, 'program:5CKYAT', 'program:ZZZZZZ'], environ=env)
    assert removed == {SESSION: {'pinned_at': 10, 'mark': 'keep'},
                       'program:5CKYAT': {'pinned_at': 10}}
    assert pins.all() == {'program:000000': {'pinned_at': 10}}
    assert pins.restore(removed, environ=env) == removed
    assert pins.all() == original


def test_restore_never_overwrites_a_newer_pin(marks_store):
    store, path, env = marks_store
    pins = SessionPins(store=store, clock=lambda: 10)
    pins.set(SESSION, environ=env)
    pins.set('program:5CKYAT', environ=env)
    removed = pins.remove_many([SESSION, 'program:5CKYAT'], environ=env)
    pins.clock = lambda: 99
    pins.set(SESSION, environ=env)  # Re-starred and marked before the undo arrives.
    pins.mark(SESSION, 'keep', environ=env)
    assert pins.restore(removed, environ=env) == {'program:5CKYAT': {'pinned_at': 10}}
    assert pins.get(SESSION) == {'pinned_at': 99, 'mark': 'keep'}
    assert pins.get('program:5CKYAT') == {'pinned_at': 10}


def test_bulk_operations_validate_and_only_write_when_changed(marks_store):
    store, path, env = marks_store
    pins = SessionPins(store=store, clock=lambda: 3)
    pins.set(SESSION, environ=env)
    before = mark_snapshot(path)
    with pytest.raises(ValueError):
        pins.remove_many(['program:5CKYAT', 'not a key'], environ=env)
    assert mark_snapshot(path) == before
    for entries in ({'program:5CKYAT': {}}, {'program:5CKYAT': {'pinned_at': True}},
                    {'not a key': {'pinned_at': 1}}, []):
        with pytest.raises(ValueError):
            pins.restore(entries, environ=env)
    assert pins.all() == {SESSION: {'pinned_at': 3}}
    assert pins.remove_many(['program:5CKYAT'], environ=env) == {}
    assert pins.restore({}, environ=env) == {}
    assert mark_snapshot(path) == before


def seed_batch_store(store, env):
    pins = SessionPins(store=store, clock=lambda: 10)
    pins.set('program:AAAAAA', environ=env)
    pins.mark('program:AAAAAA', 'keep', environ=env)
    pins.set('program:BBBBBB', environ=env)
    pins.set('program:BBBBBB', False, environ=env)   # cleared: the whole entry survives for a re-star
    return pins


def test_apply_batch_answers_each_keys_prior_and_result_in_one_transaction(marks_store):
    store, path, env = marks_store
    pins = seed_batch_store(store, env)
    batch = pins.apply_batch([
        ('program:CCCCCC', pins._set_change('program:CCCCCC', True)),
        ('program:BBBBBB', pins._set_change('program:BBBBBB', True)),
        ('program:AAAAAA', pins._set_change('program:AAAAAA', False)),
        ('program:CCCCCC', pins._mark_change('program:CCCCCC', 'keep')),
    ], environ=env)
    assert batch['published'] is True
    assert batch['outcomes'] == [
        ('program:CCCCCC', None, {'pinned_at': 10}),
        ('program:BBBBBB', None, {'pinned_at': 10}),
        ('program:AAAAAA', {'pinned_at': 10, 'mark': 'keep'}, None),
        ('program:CCCCCC', {'pinned_at': 10}, {'pinned_at': 10, 'mark': 'keep'}),
    ]
    assert batch['entries'] == {'program:BBBBBB': {'pinned_at': 10},
                                'program:CCCCCC': {'pinned_at': 10, 'mark': 'keep'}}
    assert batch['revision'] is not None
    assert 'program:AAAAAA' not in pins.all()


def test_apply_batch_leaves_the_same_entries_as_the_same_changes_one_by_one(tmp_path, monkeypatch):
    monkeypatch.setattr(Tx, 'event', lambda self, *a, **kw: None, raising=False)
    one_store = open_marks_store(tmp_path / 'one.sqlite3')
    two_store = open_marks_store(tmp_path / 'two.sqlite3')
    try:
        env = {'OPENCODE_SESSION_ID': ACTOR_SID}
        one = SessionPins(store=one_store, clock=lambda: 10)
        for key, pinned in (('program:CCCCCC', True), ('program:BBBBBB', True), ('program:AAAAAA', False)):
            one.set(key, pinned, environ=env)
        two = SessionPins(store=two_store, clock=lambda: 10)
        two.apply_batch([('program:CCCCCC', two._set_change('program:CCCCCC', True)),
                         ('program:BBBBBB', two._set_change('program:BBBBBB', True)),
                         ('program:AAAAAA', two._set_change('program:AAAAAA', False))],
                        environ=env)
        assert two.all() == one.all()
        keys = ('program:CCCCCC', 'program:BBBBBB', 'program:AAAAAA')
        assert {key: two.get(key) for key in keys} == {key: one.get(key) for key in keys}
    finally:
        one_store.close()
        two_store.close()


def test_apply_batch_with_no_effect_keeps_the_active_entries(marks_store):
    """A re-star answers the same active entry while the store records the set."""
    store, path, env = marks_store
    pins = seed_batch_store(store, env)
    before = pins.all()
    batch = pins.apply_batch([('program:AAAAAA', pins._set_change('program:AAAAAA', True))], environ=env)
    assert batch['published'] is True
    assert batch['outcomes'] == [('program:AAAAAA', {'pinned_at': 10, 'mark': 'keep'},
                                  {'pinned_at': 10, 'mark': 'keep'})]
    assert batch['entries'] == {'program:AAAAAA': {'pinned_at': 10, 'mark': 'keep'}}
    assert pins.all() == before


def test_apply_batch_fails_closed_on_missing_mark_schema(tmp_path, monkeypatch):
    monkeypatch.setattr(Tx, 'event', lambda self, *a, **kw: None, raising=False)
    store = Store.open(tmp_path / 'uninitialized.sqlite3', create=True)
    try:
        state_schema.ensure(store)
        seed_session(store, ACTOR_SID, 'opencode')
        pins = SessionPins(store=store, clock=lambda: 10)
        with pytest.raises(sqlite3.OperationalError, match='no such table'):
            pins.apply_batch([('program:CCCCCC', pins._set_change('program:CCCCCC', True))],
                             environ={'OPENCODE_SESSION_ID': ACTOR_SID})
    finally:
        store.close()
