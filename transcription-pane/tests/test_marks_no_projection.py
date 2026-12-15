"""Unit 9 9g C1: the marks layer reads the engine store itself, per request, with no process-wide projection.

Every read in ``mark_document``, ``marks`` and the eight mark stores opens its own request-scoped ``MarkStore``
(``mark_document.read_marks``); none answers from a RAM snapshot, and no Hub is bound in this module at all, so a
read that still needed one could not answer. Each test seeds a private, migrated ``engine.sqlite3`` through
``_mark_store_fixture``; nothing here touches a live store, a Library file or a daemon.
"""
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _mark_store_fixture import scenario, seed_view, sql_rows  # noqa: E402  (also sets the pane and scripts paths)

import mark_document  # noqa: E402
import marks  # noqa: E402
from bookmarks import Bookmarks  # noqa: E402
from round_reads import RoundReads  # noqa: E402
from session_notes import SessionNotes  # noqa: E402
from showcase import Showcase  # noqa: E402
import view_roots  # noqa: E402
from view_roots import ViewRoots  # noqa: E402

PANE = Path(__file__).resolve().parents[1]
VIEW_ID = 'vw_0123456789abcdef'
VIEW = 'view:' + VIEW_ID
SESSION = 'claude:cc-11111111-2222-4333-8444-555555555555'
MODULES = ('mark_document', 'marks', 'bookmarks', 'showcase', 'session_notes', 'round_reads', 'item_stars',
           'view_roots')
PROJECTION_NAMES = ('hub_mark_projection', 'get_hub(', '.hub()', 'mark_snapshot', 'ready_snapshot',
                    'refresh_domain_sync')


@pytest.fixture
def store(tmp_path, monkeypatch):
    """The private, migrated engine store this test's adapters read."""
    return scenario(tmp_path, monkeypatch)[0]


def test_mark_document_reads_markstore_per_request(store):
    """The saved-view document answers from its own store row, and a restart reads it back from the store."""
    seed_view(store, view_id=VIEW_ID)
    document = mark_document.MarkDocument('view-saved', 'view_saved')
    reply = document.read()
    assert reply['kind'] == 'view-saved' and reply['revision'] == '0.0'
    assert reply['entries'][VIEW]['root_ref'] == '[ap:9VKC60]'
    written = document.write({VIEW: {'text': 'kept words', 'base': ''}}, marks.ViewSavedKind(document).check)
    assert written['entries'][VIEW]['note'] == 'kept words'
    restarted = mark_document.MarkDocument('view-saved', 'view_saved')
    assert restarted.read()['entries'][VIEW]['note'] == 'kept words'
    assert restarted.read()['revision'] == written['revision'] != '0.0'
    assert restarted.read(written['revision'])['unchanged'] is True


def test_every_pin_store_answers_the_rows_another_instance_wrote(store):
    """Each store reads the committed row and its own counter from one request-scoped read."""
    bookmarks, showcase = Bookmarks(clock=lambda: 12.5), Showcase(clock=lambda: 34.5)
    notes, reads, roots = SessionNotes(clock=lambda: 56.5), RoundReads(clock=lambda: 78.5), ViewRoots()
    assert bookmarks.all() == {} and showcase.snapshot() == {'pins': {}, 'revision': '0'}
    bookmarks.set('program:ABC123')
    showcase.set('program:ABC123')
    notes.save_note('session:' + SESSION, {'note': 'why it mattered'})
    reads.write(SESSION, {'item:' + SESSION + '@msg_a': True})
    roots.apply({'schemaVersion': 1, 'op': 'visit', 'root_kind': 'node', 'root_ref': '[ap:9VKC60]'})
    assert Bookmarks().get('program:ABC123') == {'pinned_at': 12.5}
    assert Showcase().all() == {'program:ABC123': {'pinned_at': 34.5}}
    note = SessionNotes().all()['session:cc-11111111-2222-4333-8444-555555555555']
    assert (note['pinned_at'], note['note']) == (56.5, 'why it mattered')
    assert RoundReads().read(SESSION)['reads'] == {'item:cc-11111111-2222-4333-8444-555555555555@msg_a': {'read': True, 'at': 78.5}}
    assert [card['root_ref'] for card in ViewRoots().read()['roots']] == ['[ap:9VKC60]']


def test_a_read_with_no_engine_store_names_the_store_it_could_not_open(tmp_path, monkeypatch):
    """A missing store is the named 502 read failure, never an empty document."""
    monkeypatch.setenv('OC_ENGINE_DIR', str(tmp_path / 'absent'))
    with pytest.raises(mark_document.ReadFailure) as caught:
        mark_document.MarkDocument('view-saved', 'view_saved').read()
    assert 'no engine store at' in str(caught.value)
    assert str(tmp_path / 'absent') in str(caught.value)


def test_describe_reports_a_failed_metadata_read_on_its_own_card(store):
    """One root's unreadable metadata is that root's own answer; the other roots still get theirs."""
    roots = ViewRoots()
    first = roots.apply({'schemaVersion': 1, 'op': 'visit', 'root_kind': 'node', 'root_ref': '[ap:ROOT01]'},
                        snapshot=False)['roots'][0]['key']
    second = roots.apply({'schemaVersion': 1, 'op': 'visit', 'root_kind': 'node', 'root_ref': '[ap:ROOT02]'},
                         snapshot=False)['roots'][0]['key']

    def metadata(kind, handle):
        if handle == '[ap:ROOT01]':
            raise RuntimeError('the daemon did not answer')
        return 'Second root', 'What it is'

    reply = roots.describe({'schemaVersion': 1, 'op': 'describe', 'keys': [first, second]}, metadata)
    cards = {card['key']: card for card in reply['roots']}
    assert cards[first]['metadataError'] == 'the daemon did not answer'
    assert cards[first]['rootTitle'] is None
    assert cards[second]['rootTitle'] == 'Second root'


def test_no_marks_module_names_a_projection():
    """The layer holds no reader of a process-wide mark copy (the store is the only source)."""
    for name in MODULES:
        source = (PANE / f'{name}.py').read_text(encoding='utf-8')
        for token in PROJECTION_NAMES:
            assert token not in source, f'{name}.py still names {token}'


def test_a_corrupt_recorded_limit_is_an_honest_read_error(store):
    """The recent-roots limit is the recorded value or the initial default, never a repair for corruption."""
    sql_rows(store, "UPDATE mark_meta SET value=? WHERE key='view_roots_limit'", ('lots',))
    with pytest.raises(mark_document.ReadFailure) as caught:
        view_roots.ViewRoots().read()
    assert "'lots'" in str(caught.value) and 'recent roots cannot be read' in str(caught.value)
    with pytest.raises(marks.MarkError) as refused:
        marks.ViewRootsKind(view_roots.ViewRoots()).read(None, None)
    assert (refused.value.code, refused.value.status) == (502, 'read-failure')
    sql_rows(store, "UPDATE mark_meta SET value='999' WHERE key='view_roots_limit'")
    with pytest.raises(mark_document.ReadFailure) as caught:
        view_roots.ViewRoots().read()
    assert '999' in str(caught.value)
    sql_rows(store, "DELETE FROM mark_meta WHERE key='view_roots_limit'")
    assert view_roots.ViewRoots().read()['limit'] == view_roots.DEFAULT_LIMIT
