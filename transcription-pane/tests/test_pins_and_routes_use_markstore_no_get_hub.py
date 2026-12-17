"""Veto [ap:Z75RJT]: the stars and pins kinds answer from MarkStore, never from a Hub read.

Unit 9 9g C1 covers the marks/pins stores and their kinds. The server's own ``/api/pins`` join is that leg's C5
edit and is not claimed here. No Hub is bound in this module, so a read that still needed one could not answer;
each test seeds a private, migrated ``engine.sqlite3`` through ``_mark_store_fixture``.
"""
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _mark_store_fixture import T0, scenario, seed_mark  # noqa: E402  (also sets the pane and scripts paths)

import marks  # noqa: E402
from bookmarks import Bookmarks  # noqa: E402
from oc_pins import SessionPins  # noqa: E402
from showcase import Showcase  # noqa: E402

PROGRAM = 'program:ABC123'
SESSION = 'session:claude:cc-11111111-2222-4333-8444-555555555555'


@pytest.fixture
def store(tmp_path, monkeypatch):
    return scenario(tmp_path, monkeypatch)[0]


def test_stars_kind_answers_the_store_rows_with_no_hub(store):
    """The stars document is the store's own active star and Keep rows under its own stars counter."""
    from engine.mark.addresses import to_canonical

    seed_mark(store, to_canonical(PROGRAM), 'star')
    seed_mark(store, to_canonical(PROGRAM), 'keep')
    seed_mark(store, to_canonical(SESSION), 'star')
    kind = marks.StarsKind(SessionPins())
    reply = kind.read(None, None)
    assert reply == {'schemaVersion': 1, 'kind': 'stars', 'revision': '0',
                     'entries': {PROGRAM: {'pinned_at': T0, 'mark': 'keep'},
                                 to_canonical(SESSION): {'pinned_at': T0}}}
    assert marks.StarsKind(SessionPins()).read(None, '0')['unchanged'] is True
    assert kind.read(None, 'stale')['entries'] == reply['entries']


def test_pin_kinds_write_one_transaction_and_read_it_back(store):
    """A promised batch through the bookmarks/showcase kinds is one mark transaction a fresh read sees."""
    bookmarks = marks.BookmarksKind(Bookmarks(clock=lambda: 5.5))
    reply = bookmarks.write(None, {'schemaVersion': 1, 'set': {PROGRAM: {}}})
    assert reply['entries'] == {PROGRAM: {'pinned_at': 5.5}} and reply['operation']['status'] == 'confirmed'
    assert marks.BookmarksKind(Bookmarks()).read(None, reply['revision'])['unchanged'] is True
    showcase = marks.ShowcaseKind(Showcase(clock=lambda: 6.5))
    assert showcase.write(None, {'schemaVersion': 1, 'set': {PROGRAM: {}}})['entries'] == {
        PROGRAM: {'pinned_at': 6.5}}
    assert showcase.write(None, {'schemaVersion': 1, 'set': {PROGRAM: None}})['entries'] == {}
    assert marks.ShowcaseKind(Showcase()).read(None, None)['entries'] == {}


def test_a_missing_mark_store_fails_closed_by_name(tmp_path, monkeypatch):
    """O4 removed the pre-migration gate; a missing engine store still fails closed by name (502 read-failure)."""
    from engine.mark import MarkStore

    assert not hasattr(MarkStore, 'require_migrated')
    missing_dir = tmp_path / 'absent-engine'
    monkeypatch.setenv('OC_ENGINE_DIR', str(missing_dir))
    with pytest.raises(marks.MarkError) as caught:
        marks.BookmarksKind(Bookmarks()).read(None, None)
    assert (caught.value.code, caught.value.status) == (502, 'read-failure')
    assert str(missing_dir) in str(caught.value)
