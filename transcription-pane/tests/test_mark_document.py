"""The marks layer's saved-view document (mark_document.MarkDocument) on the migrated engine store.

Every test seeds a private, migrated ``engine.sqlite3`` through ``_mark_store_fixture``: a saved view is one
``mark_views`` row plus its ``mark_notes('view_saved')`` note, exact versions are ``mark_history``, and there
is no Library JSON document, lock file or recovery folder behind the document.
"""
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _mark_store_fixture import Clock, scenario, seed_view, sql_rows  # noqa: E402

import marks  # noqa: E402  (the fixture put the pane and scripts paths in place)
import note_saves  # noqa: E402
from mark_document import MarkDocument  # noqa: E402

VIEW_ID = 'vw_0123456789abcdef'
KEY = 'view:' + VIEW_ID
OTHER = 'view:vw_fedcba9876543210'
ROOT = {'root_kind': 'node', 'root_ref': '[ap:ROOT01]', 'renderSpec': {'root': '[ap:ROOT01]'}, 'whole': True}


def wire(reply):
    """A write reply's document half: the same envelope a GET answers."""
    return {key: value for key, value in reply.items() if key not in note_saves.RESULT_FIELDS}


def descriptor(entry, **changes):
    """The typed descriptor fields of one read entry, ready to be saved back whole."""
    keys = ('view_id', 'root_kind', 'root_ref', 'rootKind', 'rootRef', 'renderSpec', 'rootTitle',
            'rootDescription', 'note', 'device')
    return {**{key: entry[key] for key in keys if key in entry}, 'whole': True, **changes}


@pytest.fixture
def document(tmp_path, monkeypatch):
    path, _settings = scenario(tmp_path, monkeypatch)
    clock = Clock()
    store = MarkDocument('view-saved', 'view_saved', clock=lambda: clock.now)
    kind = marks.ViewSavedKind(store)
    return path, store, kind


def test_absent_reads_empty_and_writes_nothing(document):
    path, store, _kind = document
    assert store.read() == {'schemaVersion': 1, 'kind': 'view-saved', 'revision': '0.0', 'entries': {}}
    assert store.read('0.0')['unchanged'] is True and store.read('0.0')['revision'] == '0.0'
    assert sql_rows(path, 'SELECT * FROM mark_views') == []


def test_write_replaces_values_null_removes_and_rev_answers_unchanged(document):
    path, store, kind = document
    seed_view(path, ref='[ap:ROOT01]', view_id=VIEW_ID)
    first = store.write({KEY: {'text': 'one', 'base': '', 'operationId': 'first'}}, kind.check)
    assert first['entries'][KEY]['note'] == 'one'
    assert first['entries'][KEY]['view_id'] == VIEW_ID
    assert store.read() == wire(first)
    assert store.read(first['revision'])['unchanged'] is True
    store.clock = lambda: 2000.0
    second = store.write({KEY: {'text': 'three', 'base': 'one', 'operationId': 'second'}}, kind.check)
    assert second['entries'][KEY]['note'] == 'three'
    assert second['revision'] != first['revision']
    assert store.read() == wire(second)
    assert MarkDocument('view-saved', 'view_saved').read()['entries'] == second['entries']  # A restarted server.
    assert store.write({KEY: None}, kind.check)['entries'] == {}  # null removes it from the document
    assert store.read()['entries'] == {}


def test_a_descriptor_save_stamps_its_own_times(document):
    path, store, kind = document
    seed_view(path, ref='[ap:ROOT01]', view_id=VIEW_ID)
    first = store.write({KEY: {**ROOT, 'device': 'phone', 'rootTitle': 'Root one'}}, kind.check)
    entry = first['entries'][KEY]
    assert (entry['root_kind'], entry['root_ref'], entry['rootTitle'], entry['device']) == (
        'node', '[ap:ROOT01]', 'Root one', 'phone')
    assert entry['saved'] == 1000.0 and 'noted' not in entry
    store.clock = lambda: 2000.0
    second = store.write({KEY: descriptor(entry, rootTitle='Root renamed', note='a kept note')}, kind.check)
    assert second['entries'][KEY]['saved'] == 2000.0
    assert second['entries'][KEY]['rootTitle'] == 'Root renamed'


def test_a_refused_value_writes_nothing(document):
    path, store, kind = document
    seed_view(path, ref='[ap:ROOT01]', view_id=VIEW_ID)
    store.write({KEY: {'text': 'kept words', 'base': ''}}, kind.check)
    before = store.read()
    with pytest.raises(ValueError):
        store.write({OTHER: {**ROOT, 'root_kind': 'not-a-root-kind'}, KEY: {'text': 'must not land', 'base': 'kept words'}}, kind.check)
    assert store.read() == before
    assert len(sql_rows(path, 'SELECT * FROM mark_views')) == 1  # the refused write created no view row


def test_a_descriptor_note_goes_through_the_saved_note_adapter(document):
    path, store, kind = document
    seed_view(path, ref='[ap:ROOT01]', view_id=VIEW_ID)
    first = store.write({KEY: {**ROOT, 'note': 'opened words', 'device': 'phone'}}, kind.check)
    assert first['entries'][KEY]['note'] == 'opened words'
    cached = first['entries'][KEY]
    store.clock = lambda: 2000.0
    later = store.write({KEY: descriptor(cached, rootTitle='Later name')}, kind.check)
    assert later['entries'][KEY]['saved'] == 2000.0 and later['entries'][KEY]['note'] == 'opened words'
    store.clock = lambda: 3000.0
    saved = store.write({KEY: {'text': 'captured note', 'base': 'opened words', 'operationId': 'note'}}, kind.check)
    assert saved['entries'][KEY]['note'] == 'captured note' and saved['entries'][KEY]['noted'] == 3000.0
    assert saved['entries'][KEY]['saved'] == 2000.0  # A note save never moves the saved time.
    assert {'opened words', 'captured note'} <= {v['text'] for v in store.note_versions(KEY)['versions']}


def test_entity_grammar_forms():
    session = 'claude:cc-11111111-2222-4333-8444-555555555555'
    for key, form in (('program:K8FSEV', 'program'), ('session:' + session, 'session'),
                      ('session:opencode:ses_abcdefgh', 'session'), (f'item:{session}@msg_1', 'item'),
                      (f'item:{session}@msg_1/toolu_1', 'item'), ('view:vw_0123456789abcdef', 'view'),
                      ('view:vw_fedcba9876543210', 'view'), ('model:openai/gpt-6.1-sol', 'model'),
                      ('tag:tag001', 'tag')):
        assert marks.entity(key) == form, key
    for key in ('program:k8fsev', 'session:claude:cc-nope', 'item:nope@msg', 'item:x@msg',
                'view:node:ap:ROOT01', 'view:dock:hex:3f3754e2', 'view:pick:group:1x9z', 'view:pick:spec:abc',
                'view:', 'node:ap:ROOT01', 'view:vw_0123456789abcdef ', 'x' * 600, None, 3):
        with pytest.raises(ValueError):
            marks.entity(key)
