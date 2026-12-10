"""SessionPins over the engine mark store: every accepted key, retention, Keep and Undo.

The W5-A cut-over moved the star store from Library JSON/body/recovery documents into
`engine.sqlite3` (`mark_marks(kind='star'|'keep')`). What survives is the behaviour this file
tests: the accepted program/session key forms, validation before any write, retention of whole
program entries on clear, Keep never inventing a star, fresh reads, one-transaction batches and
Undo that never overwrites a newer pin. The deleted storage's own mechanics (JSON replacement,
sidecar locks, mtime caches, damaged-document preservation, lineage, copy failures) are gone
with it and their tests were retired in P6.
"""
import json
from pathlib import Path

import pytest

import oc_pins
from oc_pins import SessionPins, star_new_program


SESSION = 'session:claude:cc-01234567-89ab-cdef-0123-456789abcdef'


def seed_mark_store(when=10.0):
    """This test's own migrated engine mark store; the fixture admission production never uses."""
    from engine.mark import MarkStore, schema
    from engine.store import Store
    with Store.open() as store:
        schema.ensure(store)
        return MarkStore(store, clock=lambda: when).mark_migrated_for_test(ts=when)


def unmigrate_mark_store():
    """Drop the marker the one-time import records: every live mark path must fail closed."""
    from engine.store import Store
    with Store.open() as store:
        with store.write('mark') as tx:
            tx.execute("DELETE FROM mark_meta WHERE key='migrated_at'")


def mark_snapshot():
    """The exact mark rows a read-only call must leave untouched."""
    import sqlite3
    from engine.store import default_path
    with sqlite3.connect(default_path()) as db:
        db.row_factory = sqlite3.Row
        return {table: [dict(row) for row in db.execute(f'SELECT * FROM {table} ORDER BY rowid')]
                for table in ('mark_marks', 'mark_tag_defs', 'mark_notes', 'mark_note_parts',
                              'mark_views', 'mark_history')}


@pytest.fixture(autouse=True)
def _mark_store(tmp_path, monkeypatch):
    """Every test in this module gets its own migrated private store (OC_ENGINE_DIR)."""
    seed_mark_store()


def test_engine_store_default_and_set_unset():
    pins = SessionPins(clock=lambda: 123.456)
    assert pins.path is None and pins.all() == {}
    assert pins.set(SESSION) is True
    assert pins.get(SESSION) == {'pinned_at': 123.456}
    assert pins.set(SESSION, False) is False
    assert pins.get(SESSION) is None and pins.all() == {}


@pytest.mark.parametrize('key', [SESSION, SESSION + '/agent-a9bc_123-xyz',
                               'session:opencode:ses_12345678', 'program:5CKYAT',
                               'session:antigravity:agy-01234567-89ab-cdef-0123-456789abcdef'])
def test_contract_key_forms(key):
    pins = SessionPins()
    pins.set(key)
    assert key in pins.all()


@pytest.mark.parametrize('key', ['', None, '5CKYAT', 'program:bad', 'program:abcdef',
                                'session:claude:cc-NOT-A-UUID', 'session:opencode:ses_',
                                'session:antigravity:agy-NOT-A-UUID',
                                'session:antigravity:agy-01234567-89ab-cdef-0123-456789abcdef/agent-x',
                                SESSION.upper(), SESSION + '/agent-'])
def test_bad_key_raises_before_writing(key):
    pins = SessionPins()
    with pytest.raises(ValueError):
        pins.set(key)
    assert pins.all() == {}


def test_all_returns_a_copy_and_every_call_reads_fresh():
    pins = SessionPins(clock=lambda: 1)
    pins.set(SESSION)
    data = pins.all()
    data[SESSION]['pinned_at'] = 99
    assert pins.get(SESSION) == {'pinned_at': 1}
    other = SessionPins(clock=lambda: 2)   # a second object sees the same store, immediately
    assert other.get(SESSION) == {'pinned_at': 1}


def test_no_cap_or_eviction():
    pins = SessionPins(clock=lambda: 1)
    keys = [f'program:{n:06d}' for n in range(5000)]
    pins.apply_batch([(key, pins._set_change(key, True)) for key in keys])
    assert len(pins.all()) == 5000
    assert pins.get('program:000000') == {'pinned_at': 1}


def test_birth_star_uses_one_store_and_retains_existing_timestamp(monkeypatch, capsys):
    pins = SessionPins(clock=lambda: 17)
    monkeypatch.setattr(oc_pins, 'SessionPins', lambda: pins)
    pins.set(SESSION)
    star_new_program('[ap:5CKYAT]')
    assert capsys.readouterr().out == '★ starred [ap:5CKYAT] (Favorite programs)\n'
    before = mark_snapshot()
    pins.clock = lambda: 99
    star_new_program('[ap:5CKYAT]')
    assert capsys.readouterr().out == '★ already starred [ap:5CKYAT] (Favorite programs)\n'
    assert mark_snapshot() == before
    assert pins.all() == {SESSION: {'pinned_at': 17}, 'program:5CKYAT': {'pinned_at': 17}}


def test_birth_dry_run_never_opens_store(monkeypatch, capsys):
    def forbidden():
        raise AssertionError('dry run opened the store')
    monkeypatch.setattr(oc_pins, 'SessionPins', forbidden)
    star_new_program('[ap:‹ROOT›]', dry_run=True)
    assert capsys.readouterr().out == '★ would star [ap:‹ROOT›] (Favorite programs)\n'


@pytest.mark.parametrize('failure', ['construct', 'write'])
def test_birth_store_failure_is_one_warning_and_never_raises(monkeypatch, capsys, failure):
    def broken(*args, **kwargs):
        raise PermissionError('not writable\nmore detail')
    if failure == 'construct':
        monkeypatch.setattr(oc_pins, 'SessionPins', broken)
    else:
        pins = SessionPins()
        monkeypatch.setattr(oc_pins, 'SessionPins', lambda: pins)
        monkeypatch.setattr(pins, 'set', broken)
    star_new_program('[ap:5CKYAT]')
    out = capsys.readouterr().out
    assert len(out.splitlines()) == 1 and out.count('⚠️') == 1
    assert 'program [ap:5CKYAT] was not starred' in out and 'PermissionError: not writable more detail' in out


@pytest.mark.parametrize('program', ['[ap:bad]', 'session:opencode:ses_abc', 'program:5CKYAT', 'no AP-ID'])
def test_birth_helper_never_creates_other_pin_kinds(monkeypatch, capsys, program):
    pins = SessionPins()
    monkeypatch.setattr(oc_pins, 'SessionPins', lambda: pins)
    star_new_program(program)
    assert 'was not starred' in capsys.readouterr().out
    assert pins.all() == {}


def test_set_merges_and_mark_removal_with_unstar():
    pins = SessionPins(clock=lambda: 5)
    assert pins.set('program:5CKYAT') is True
    assert pins.mark('program:5CKYAT', 'keep') is True
    assert pins.get('program:5CKYAT') == {'pinned_at': 5, 'mark': 'keep'}
    pins.clock = lambda: 99
    assert pins.set('program:5CKYAT') is True  # A repeated star keeps the exact entry.
    assert pins.get('program:5CKYAT') == {'pinned_at': 5, 'mark': 'keep'}
    assert pins.mark('program:5CKYAT', None) is True
    assert pins.get('program:5CKYAT') == {'pinned_at': 5}
    pins.mark('program:5CKYAT', 'keep')
    assert pins.set('program:5CKYAT', False) is False
    assert pins.get('program:5CKYAT') is None and pins.all() == {}
    assert pins.set('program:5CKYAT') is True
    assert pins.get('program:5CKYAT') == {'pinned_at': 5, 'mark': 'keep'}


@pytest.mark.parametrize('clear', [False, True])
def test_program_off_on_preserves_full_entry_across_instances(clear):
    key = 'program:5CKYAT'
    other = SESSION
    SessionPins(clock=lambda: 12.345).set(key)
    SessionPins(clock=lambda: 12.345).mark(key, 'keep')
    SessionPins(clock=lambda: 12.345).set(other)
    entry = {'pinned_at': 12.345, 'mark': 'keep'}
    assert SessionPins().all() == {key: entry, other: {'pinned_at': 12.345}}
    for cycle in range(3):
        pins = SessionPins(clock=lambda: 9999)
        if clear:
            assert pins.remove_many([key, key]) == {key: entry}
        else:
            assert pins.set(key, False) is False
        assert pins.get(key) is None
        assert SessionPins().retained() == {key: entry}
        before = mark_snapshot()
        assert pins.mark(key, 'keep') is False
        assert pins.mark(key, None) is False
        assert pins.set(key, False) is False
        assert pins.remove_many([key]) == {}
        assert mark_snapshot() == before   # No hidden Keep edit or repeated-off write.
        assert SessionPins(clock=lambda: 9999).set(key) is True
        assert SessionPins().all() == {key: entry, other: {'pinned_at': 12.345}}
        assert SessionPins().retained() == {}


def test_retained_program_entries_survive_fresh_writes():
    first, second = SessionPins(clock=lambda: 1), SessionPins(clock=lambda: 2)
    first.set('program:FIRST1')
    first.mark('program:FIRST1', 'keep')
    original = first.get('program:FIRST1')
    second.set('program:SECOND')
    first.set('program:FIRST1', False)
    assert second.retained() == {'program:FIRST1': original}
    assert first.all() == {'program:SECOND': {'pinned_at': 2}}
    first.set('program:FIRST1')
    assert first.all() == {'program:FIRST1': original, 'program:SECOND': {'pinned_at': 2}}


def test_retained_records_are_not_stars_to_readers():
    pins = SessionPins(clock=lambda: 1)
    pins.set('program:5CKYAT')
    pins.mark('program:5CKYAT', 'keep')
    pins.set(SESSION)
    pins.set('program:5CKYAT', False)
    assert pins.retained() == {'program:5CKYAT': {'pinned_at': 1, 'mark': 'keep'}}
    assert pins.all() == {SESSION: {'pinned_at': 1}}


def test_program_clear_restar_then_undo_keeps_newer_active_fields():
    pins = SessionPins(clock=lambda: 1)
    original = {'pinned_at': 0.5, 'mark': 'keep'}
    pins.restore({'program:5CKYAT': original})
    removed = pins.remove_many(['program:5CKYAT'])
    pins.clock = lambda: 99
    pins.set('program:5CKYAT')
    assert pins.get('program:5CKYAT') == original
    pins.mark('program:5CKYAT', None)  # A real edit after reactivation wins over old Undo.
    before = mark_snapshot()
    assert pins.restore(removed) == {}
    assert mark_snapshot() == before
    assert pins.get('program:5CKYAT') == {'pinned_at': 0.5}


def test_standing_is_fresh_and_fails_closed_unmigrated():
    from engine.mark import MarkMigrationPendingError
    from engine.store import default_path
    pins = SessionPins(clock=lambda: 10)
    assert pins.standing() == {'state': 'ok', 'pins': {}, 'path': str(default_path().resolve()), 'detail': ''}
    pins.set('program:ABC123')
    assert pins.standing()['pins'] == {'program:ABC123': {'pinned_at': 10}}
    assert SessionPins().standing()['pins'] == pins.standing()['pins']   # a fresh store read
    unmigrate_mark_store()
    with pytest.raises(MarkMigrationPendingError):
        pins.standing()


def test_p7_legacy_wsl_stars_are_never_used_even_at_birth(tmp_path, monkeypatch):
    monkeypatch.setenv('HOME', str(tmp_path / 'home'))
    legacy = Path.home() / '.local/state/opencode-companion/transcription-pane/session-pins.json'
    legacy.parent.mkdir(parents=True)
    legacy.write_bytes(b'{"schemaVersion":1,"pins":{"program:OLD001":{"pinned_at":1}}}')
    before = legacy.read_bytes()
    pins = SessionPins()
    assert pins.all() == {}
    star_new_program('[ap:NEW001]')
    assert set(pins.all()) == {'program:NEW001'}
    assert legacy.read_bytes() == before


def test_session_unstar_still_discards_the_entry():
    pins = SessionPins(clock=lambda: 1)
    pins.restore({SESSION: {'pinned_at': 0, 'mark': 'keep'}})
    pins.set(SESSION, False)
    assert pins.all() == {} and pins.retained() == {}
    pins.set(SESSION)
    assert pins.get(SESSION) == {'pinned_at': 1}


def test_mark_never_creates_a_star_and_validates_before_writing():
    pins = SessionPins()
    assert pins.mark('program:5CKYAT', 'keep') is False
    assert pins.mark('program:5CKYAT', None) is False
    assert pins.get('program:5CKYAT') is None and pins.all() == {}
    with pytest.raises(ValueError):
        pins.mark('program:5CKYAT', 'maybe')
    with pytest.raises(ValueError):
        pins.mark('not a key', 'keep')
    assert pins.all() == {}


def test_remove_many_and_restore_round_trip():
    pins = SessionPins(clock=lambda: 10)
    pins.set(SESSION)
    pins.mark(SESSION, 'keep')
    pins.set('program:5CKYAT')
    pins.set('program:000000')
    original = pins.all()
    removed = pins.remove_many([SESSION, 'program:5CKYAT', 'program:ZZZZZZ'])
    assert removed == {SESSION: {'pinned_at': 10, 'mark': 'keep'},
                       'program:5CKYAT': {'pinned_at': 10}}
    assert pins.all() == {'program:000000': {'pinned_at': 10}}
    assert pins.restore(removed) == removed
    assert pins.all() == original


def test_restore_never_overwrites_a_newer_pin():
    pins = SessionPins(clock=lambda: 10)
    pins.set(SESSION)
    pins.set('program:5CKYAT')
    removed = pins.remove_many([SESSION, 'program:5CKYAT'])
    pins.clock = lambda: 99
    pins.set(SESSION)  # Re-starred and marked before the undo arrives.
    pins.mark(SESSION, 'keep')
    assert pins.restore(removed) == {'program:5CKYAT': {'pinned_at': 10}}
    assert pins.get(SESSION) == {'pinned_at': 99, 'mark': 'keep'}
    assert pins.get('program:5CKYAT') == {'pinned_at': 10}


def test_bulk_operations_validate_and_only_write_when_changed():
    pins = SessionPins(clock=lambda: 3)
    pins.set(SESSION)
    before = pins.snapshot()
    with pytest.raises(ValueError):
        pins.remove_many(['program:5CKYAT', 'not a key'])
    assert pins.snapshot() == before
    for entries in ({'program:5CKYAT': {}}, {'program:5CKYAT': {'pinned_at': True}},
                    {'not a key': {'pinned_at': 1}}, []):
        with pytest.raises(ValueError):
            pins.restore(entries)
    assert pins.all() == {SESSION: {'pinned_at': 3}}
    assert pins.remove_many(['program:5CKYAT']) == {}
    assert pins.restore({}) == {}
    assert pins.snapshot() == before


def seed_batch_store():
    pins = SessionPins(clock=lambda: 10)
    pins.set('program:AAAAAA')
    pins.mark('program:AAAAAA', 'keep')
    pins.set('program:BBBBBB')
    pins.set('program:BBBBBB', False)   # retained: the whole entry survives the clear
    return pins


def test_apply_batch_answers_each_keys_prior_and_result_in_one_transaction():
    pins = seed_batch_store()
    batch = pins.apply_batch([
        ('program:CCCCCC', pins._set_change('program:CCCCCC', True)),
        ('program:BBBBBB', pins._set_change('program:BBBBBB', True)),
        ('program:AAAAAA', pins._set_change('program:AAAAAA', False)),
        ('program:CCCCCC', pins._mark_change('program:CCCCCC', 'keep')),
    ])
    assert batch['published'] is True
    assert batch['outcomes'] == [
        ('program:CCCCCC', None, {'pinned_at': 10}),
        ('program:BBBBBB', None, {'pinned_at': 10}),
        ('program:AAAAAA', {'pinned_at': 10, 'mark': 'keep'}, None),
        ('program:CCCCCC', {'pinned_at': 10}, {'pinned_at': 10, 'mark': 'keep'}),
    ]
    assert batch['entries'] == {'program:BBBBBB': {'pinned_at': 10},
                                'program:CCCCCC': {'pinned_at': 10, 'mark': 'keep'}}
    assert batch['revision'] == pins.snapshot()['revision']
    assert pins.retained()['program:AAAAAA'] == {'pinned_at': 10, 'mark': 'keep'}


def test_apply_batch_leaves_the_same_entries_as_the_same_changes_one_by_one(monkeypatch, tmp_path):
    monkeypatch.setenv('OC_ENGINE_DIR', str(tmp_path / 'one'))
    one = SessionPins(clock=lambda: 10)
    seed_mark_store()
    for key, pinned in (('program:CCCCCC', True), ('program:BBBBBB', True), ('program:AAAAAA', False)):
        one.set(key, pinned)
    sequential = (one.all(), one.retained())
    monkeypatch.setenv('OC_ENGINE_DIR', str(tmp_path / 'two'))
    two = SessionPins(clock=lambda: 10)
    seed_mark_store()
    two.apply_batch([('program:CCCCCC', two._set_change('program:CCCCCC', True)),
                     ('program:BBBBBB', two._set_change('program:BBBBBB', True)),
                     ('program:AAAAAA', two._set_change('program:AAAAAA', False))])
    assert (two.all(), two.retained()) == sequential


def test_apply_batch_with_no_effect_keeps_the_active_entries():
    """A re-star answers the same entry; the store records the set (a new version and revision) but
    no caller-visible entry changes."""
    pins = seed_batch_store()
    before = pins.all()
    batch = pins.apply_batch([('program:AAAAAA', pins._set_change('program:AAAAAA', True))])
    assert batch['published'] is True
    assert batch['outcomes'] == [('program:AAAAAA', {'pinned_at': 10, 'mark': 'keep'},
                                  {'pinned_at': 10, 'mark': 'keep'})]
    assert batch['entries'] == {'program:AAAAAA': {'pinned_at': 10, 'mark': 'keep'}}
    assert pins.all() == before


def test_apply_batch_fails_closed_on_an_unmigrated_store():
    from engine.mark import MarkMigrationPendingError
    pins = seed_batch_store()
    unmigrate_mark_store()
    with pytest.raises(MarkMigrationPendingError):
        pins.apply_batch([('program:CCCCCC', pins._set_change('program:CCCCCC', True))])
