"""The marks layer's `item-tags` kind: colour-coded tags shared by the ★ list's permanent item keys and saved-view
root keys in one Library document, with a scratch Library and WSL lock home only."""
import scratch_settings  # Must precede every project import.
import http.client
import json
import os
from pathlib import Path
import sys
import tempfile
import threading
from http.server import ThreadingHTTPServer
import unittest
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / 'scripts'))
import marks
import mark_files
import server
from mark_document import MarkDocument
from oc_history_settings import load

SWARM, IDEA, GONE = 'tag:swarm01', 'tag:idea0002', 'tag:gone0003'
MESSAGE = 'item:claude:cc-3f2b8c14-9d5e-4a61-b7c3-0e8f6a1d2b45@msg_01ABC'
CALL = 'item:opencode:ses_fixture256abc@msg_2/call_9'
OTHER = 'item:opencode:ses_fixture256abc@msg_3'
VIEW, VIEW_SUBTREE, VIEW_DOCK = 'view:node:ap:ROOT01', 'view:subtree:hex:deadbeef', 'view:dock:ap:ABCDEF'
VIEW_PICK = 'view:pick:estate:bay7'
ROUTE = '/api/marks/item-tags'


class Clock:
    def __init__(self, now=1000.0):
        self.now = now

    def __call__(self):
        return self.now


class ScratchCase(unittest.TestCase):
    """An isolated Library/lock home (scratch_settings) and a clocked item-tags kind."""

    def setUp(self):
        folder = tempfile.TemporaryDirectory(dir='/tmp/opencode')
        self.addCleanup(folder.cleanup)
        self.tmp = tmp = Path(folder.name)
        config = tmp / 'history.json'
        config.write_text(json.dumps({name: str(tmp / value) for name, value in (
            ('library_dir', 'library'), ('lock_dir', 'locks'),
            ('archive_path', 'archive.sqlite3'), ('export_dir', 'exports'))}))
        patch = mock.patch.dict(os.environ, {'OC_SESSION_HISTORY_CONFIG': str(config)})
        patch.start()
        self.addCleanup(patch.stop)
        self.settings = load()
        self.clock = Clock()
        self.store = MarkDocument('item-tags', 'item_tags', clock=self.clock)
        self.kind = marks.ItemTagsKind(self.store)

    def write(self, changes, kind=None):
        return (kind or self.kind).write(None, {'schemaVersion': 1, 'set': changes})['entries']

    def entries(self, kind=None):
        return (kind or self.kind).read(None, None)['entries']


class Declaration(ScratchCase):
    def test_the_kind_its_paths_and_the_loader_entry(self):
        assert marks.KINDS['item-tags'] is marks.ItemTagsKind
        assert (self.kind.name, self.kind.mark, self.kind.forms) == ('item-tags', 'item_tags',
                                                                    frozenset({'item', 'view', 'tag'}))
        assert self.store.path == Path(self.settings.app_marks_dir) / 'item-tags.json'
        assert self.store.lock_path == Path(self.settings.lock_dir) / 'item-tags.json.lock'
        assert self.store.path.is_relative_to(self.tmp)  # a scratch Library: the production store is never touched
        assert self.entries() == {} and not self.store.path.exists()  # absent before the first write: honestly empty
        written = self.write({SWARM: {'name': 'Sample Swarm', 'color': 'blue'}, MESSAGE: {'add': ['swarm01']}})
        assert written == {SWARM: {'name': 'Sample Swarm', 'color': 'blue', 'created': 1000.0},
                           MESSAGE: {'tags': ['swarm01']}}
        assert json.loads(self.store.path.read_text()) == {'schemaVersion': 1, 'kind': 'item-tags', 'entries': written}
        assert [p.name for p in Path(self.settings.lock_dir).rglob('*') if p.is_file()] == ['item-tags.json.lock']
        assert not list(Path(self.settings.library_dir).rglob('*.lock'))

    def test_tags_never_touch_the_item_store(self):
        self.write({SWARM: {'name': 'Sample Swarm'}, MESSAGE: {'add': ['swarm01']}, CALL: {'add': ['swarm01']}})
        library = Path(self.settings.library_dir)
        assert sorted(p.relative_to(library).as_posix() for p in library.rglob('*') if p.is_file()) == [
            'app-marks/item-tags.json']  # one document: no item index, saved body or second store appears
        assert not Path(self.settings.item_favorites_dir).exists()

    def test_an_independent_instance_reads_the_same_document(self):
        self.write({SWARM: {'name': 'Sample Swarm', 'color': 'teal'}, MESSAGE: {'add': ['swarm01']}})
        fresh = marks.ItemTagsKind()  # what a restarted server makes: the loader's paths, the real clock
        assert fresh.read(None, None)['entries'] == {SWARM: {'name': 'Sample Swarm', 'color': 'teal', 'created': 1000.0},
                                                     MESSAGE: {'tags': ['swarm01']}}

    def test_the_entity_grammar_names_a_tag(self):
        assert marks.entity(SWARM) == 'tag' and marks.entity(MESSAGE) == 'item' and marks.entity(CALL) == 'item'
        for key in ('tag:', 'tag:abc', 'tag:UPPER01', 'tag:has space', 'tag:' + 'a' * 25, 'tag:swarm01/x', 'tags:swarm01'):
            with self.assertRaises(ValueError):
                marks.entity(key)


class Tags(ScratchCase):
    def test_a_rename_and_a_recolour_are_one_entry_and_keep_the_other_field(self):
        self.write({SWARM: {'name': 'Sample Swarm', 'color': 'blue'}, MESSAGE: {'add': ['swarm01']}, CALL: {'add': ['swarm01']}})
        self.clock.now = 2000.0
        assert self.write({SWARM: {'name': 'Swarm'}})[SWARM] == {'name': 'Swarm', 'color': 'blue', 'created': 1000.0}
        assert self.write({SWARM: {'color': 'pink'}})[SWARM] == {'name': 'Swarm', 'color': 'pink', 'created': 1000.0}
        entries = self.entries()
        assert entries[MESSAGE] == entries[CALL] == {'tags': ['swarm01']}  # no item was rewritten by either

    def test_two_devices_keep_each_others_tag_fields(self):
        phone = marks.ItemTagsKind(MarkDocument('item-tags', 'item_tags', clock=self.clock))
        self.write({SWARM: {'name': 'Sample Swarm', 'color': 'blue'}})
        self.write({SWARM: {'color': 'green'}}, phone)        # its fresh read saw the name
        assert self.write({SWARM: {'name': 'Swarm'}})[SWARM] == {'name': 'Swarm', 'color': 'green', 'created': 1000.0}

    def test_a_new_tag_defaults_to_grey_and_folds_its_whitespace(self):
        assert self.write({SWARM: {'name': '  Signal \t Swarm \n'}})[SWARM] == {
            'name': 'Sample Swarm', 'color': 'gray', 'created': 1000.0}

    def test_a_tag_written_back_whole_keeps_the_time_it_had(self):
        self.write({SWARM: {'name': 'Sample Swarm', 'color': 'blue'}})
        self.clock.now = 5000.0
        assert SWARM not in self.write({SWARM: None})
        assert self.write({SWARM: {'name': 'Sample Swarm', 'color': 'blue', 'created': 1000.0}})[SWARM]['created'] == 1000.0
        assert self.write({IDEA: {'name': 'Idea'}})[IDEA]['created'] == 5000.0  # a first write takes the server's time
        assert self.write({IDEA: {'name': 'Idea', 'created': 1.0}})[IDEA]['created'] == 5000.0  # and it then stands

    def test_malformed_tag_commands_are_refused_before_any_publication(self):
        self.write({SWARM: {'name': 'Sample Swarm', 'color': 'blue'}})
        before = self.store.path.read_bytes()
        for bad in ({}, {'name': ''}, {'name': '   '}, {'name': 'x' * 41}, {'name': 3}, {'name': 'a\x00b'},
                    {'color': 'mauve'}, {'color': 3}, {'created': 5.0}, {'name': 'ok', 'other': 1}, 'Signal', ['x'], 7):
            with self.assertRaises(marks.MarkError) as caught:
                self.write({SWARM: bad})
            assert caught.exception.code == 400, bad
        with self.assertRaises(marks.MarkError):
            self.write({IDEA: {'color': 'red'}})  # a new tag needs a name
        with self.assertRaises(marks.MarkError):
            self.write({IDEA: {'name': 'Idea'}, SWARM: {'color': 'mauve'}})  # one bad key refuses the whole set
        assert self.store.path.read_bytes() == before and IDEA not in self.entries()

    def test_every_palette_colour_is_accepted(self):
        for n, color in enumerate(marks.ItemTagsKind.COLORS):
            key = f'tag:colour{n:02d}'
            assert self.write({key: {'name': color, 'color': color}})[key]['color'] == color
        assert len(marks.ItemTagsKind.COLORS) == len(set(marks.ItemTagsKind.COLORS)) == 10


class Items(ScratchCase):
    def setUp(self):
        super().setUp()
        self.write({SWARM: {'name': 'Sample Swarm', 'color': 'blue'}, IDEA: {'name': 'Idea', 'color': 'amber'}})

    def test_add_and_remove_merge_into_the_fresh_entry(self):
        assert self.write({MESSAGE: {'add': ['swarm01']}})[MESSAGE] == {'tags': ['swarm01']}
        assert self.write({MESSAGE: {'add': ['idea0002', 'swarm01']}})[MESSAGE] == {'tags': ['swarm01', 'idea0002']}
        assert self.write({MESSAGE: {'remove': ['swarm01'], 'add': ['swarm01']}})[MESSAGE] == {'tags': ['idea0002', 'swarm01']}
        assert self.write({MESSAGE: {'remove': ['idea0002']}})[MESSAGE] == {'tags': ['swarm01']}
        assert self.write({MESSAGE: {'remove': ['nothere1']}})[MESSAGE] == {'tags': ['swarm01']}  # an absent id is no error

    def test_two_devices_tagging_one_item_keep_each_others_tags(self):
        phone = marks.ItemTagsKind(MarkDocument('item-tags', 'item_tags', clock=self.clock))
        self.write({MESSAGE: {'add': ['swarm01']}})
        self.write({MESSAGE: {'add': ['idea0002']}}, phone)   # its fresh locked read saw the desktop's tag
        assert self.entries()[MESSAGE] == {'tags': ['swarm01', 'idea0002']}
        self.write({MESSAGE: {'remove': ['swarm01']}})
        assert self.entries(phone)[MESSAGE] == {'tags': ['idea0002']}

    def test_an_item_left_with_no_tag_has_no_entry(self):
        self.write({MESSAGE: {'add': ['swarm01']}, CALL: {'add': ['idea0002']}})
        assert MESSAGE not in self.write({MESSAGE: {'remove': ['swarm01']}})
        assert CALL not in self.write({CALL: {'tags': []}})
        assert CALL not in self.write({CALL: {'remove': ['idea0002']}})  # removing from an untagged item writes nothing
        assert set(self.entries()) == {SWARM, IDEA}

    def test_tags_sets_the_list_whole_so_an_undo_restores_exactly(self):
        self.write({MESSAGE: {'add': ['swarm01', 'idea0002']}})
        before = self.entries()[MESSAGE]
        self.write({MESSAGE: {'add': ['other003'], 'remove': ['swarm01']}})
        assert self.write({MESSAGE: before})[MESSAGE] == {'tags': ['swarm01', 'idea0002']}
        assert MESSAGE not in self.write({MESSAGE: None})

    def test_an_id_no_tag_defines_is_stored_and_never_an_error(self):
        # The kind checks one entry at a time: a stale page naming a tag deleted elsewhere is not refused, and
        # readers ignore the id (item-tags.js), so no command can fail on another device's change.
        assert self.write({MESSAGE: {'add': ['gone0003']}})[MESSAGE] == {'tags': ['gone0003']}

    def test_malformed_item_commands_are_refused_before_any_publication(self):
        self.write({MESSAGE: {'add': ['swarm01']}})
        before = self.store.path.read_bytes()
        for bad in ({}, {'add': 'swarm01'}, {'add': ['UPPER01']}, {'add': ['ab']}, {'add': [3]}, {'remove': [None]},
                    {'add': ['swarm01'], 'tags': ['swarm01']}, {'tags': 'swarm01'}, {'tags': ['swarm01'], 'x': 1},
                    {'name': 'not a tag'}, ['swarm01'], 'swarm01'):
            with self.assertRaises(marks.MarkError) as caught:
                self.write({MESSAGE: bad})
            assert caught.exception.code == 400, bad
        assert self.store.path.read_bytes() == before

    def test_an_item_has_no_tag_count_cap_on_write_or_read(self):
        ids = [f'tag{n:05d}' for n in range(200)]
        assert self.write({MESSAGE: {'add': ids}})[MESSAGE] == {'tags': ids}
        assert self.write({MESSAGE: {'add': ['onemore1']}})[MESSAGE] == {'tags': ids + ['onemore1']}
        assert self.entries()[MESSAGE] == {'tags': ids + ['onemore1']}
        self.write({MESSAGE: {'remove': ids}})
        assert self.entries()[MESSAGE] == {'tags': ['onemore1']}

    def test_thousands_of_tagged_items_all_stay(self):
        keys = [f'item:opencode:ses_fixture256abc@msg_{n}' for n in range(3000)]
        for start in range(0, len(keys), 100):  # the client's chunks of 100 keys a POST
            body = {'schemaVersion': 1, 'set': {key: {'add': ['swarm01']} for key in keys[start:start + 100]}}
            self.kind.shard_of(body)
            self.kind.write(None, body)
        entries = self.entries()
        assert len(entries) == 3002 and all(entries[key] == {'tags': ['swarm01']} for key in keys)


class RemovingATag(ScratchCase):
    def setUp(self):
        super().setUp()
        self.write({SWARM: {'name': 'Sample Swarm', 'color': 'blue'}, IDEA: {'name': 'Idea', 'color': 'amber'},
                    MESSAGE: {'add': ['swarm01', 'idea0002']}, CALL: {'add': ['swarm01']}, OTHER: {'add': ['idea0002']}})

    def test_its_id_comes_off_every_item_in_one_publication(self):
        published = []
        real = mark_files.publish
        with mock.patch.object(mark_files, 'publish', side_effect=lambda *a, **k: (published.append(1), real(*a, **k))[1]):
            entries = self.write({SWARM: None})
        assert published == [1]
        assert entries == {IDEA: {'name': 'Idea', 'color': 'amber', 'created': 1000.0},
                           MESSAGE: {'tags': ['idea0002']}, OTHER: {'tags': ['idea0002']}}  # CALL has no entry left
        assert self.entries() == entries

    def test_an_item_the_same_request_names_keeps_its_own_command(self):
        entries = self.write({SWARM: None, CALL: {'add': ['idea0002']}})
        assert entries[CALL] == {'tags': ['swarm01', 'idea0002']}  # the leftover id is one no tag defines: ignored
        assert entries[MESSAGE] == {'tags': ['idea0002']}

    def test_removing_a_tag_that_is_not_there_changes_nothing(self):
        before = self.store.path.read_bytes()
        assert GONE not in self.write({GONE: None})
        assert self.store.path.read_bytes() == before

    def test_a_damaged_document_refuses_the_removal_and_is_never_read_as_empty(self):
        self.store.path.write_text('{"not": "this kind"')
        with self.assertRaises(marks.MarkError) as caught:
            self.write({SWARM: None})
        assert (caught.exception.code, caught.exception.status) == (502, 'read-failure')
        with self.assertRaises(marks.MarkError) as caught:
            self.kind.read(None, None)
        assert caught.exception.code == 502
        assert self.store.path.read_text() == '{"not": "this kind"'  # a read copies and replaces nothing


class Reading(ScratchCase):
    def test_a_read_keeps_only_canonical_entries(self):
        self.store.path.parent.mkdir(parents=True)
        good = {SWARM: {'name': 'Sample Swarm', 'color': 'blue', 'created': 1.0}, MESSAGE: {'tags': ['swarm01']}}
        bad = {'tag:idea0002': {'name': 'Idea', 'color': 'mauve', 'created': 1.0},
               'tag:gone0003': {'name': 'No time', 'color': 'red'},
               'tag:UPPER': {'name': 'Bad key', 'color': 'red', 'created': 1.0},
               CALL: {'tags': []}, OTHER: {'tags': ['swarm01'], 'extra': 1},
               'item:opencode:ses_fixture256abc@msg_9': {'tags': 'swarm01'},
               'program:K8FSEV': {'tags': ['swarm01']}, 'model:opencode/gpt': {'name': 'x', 'color': 'red', 'created': 1.0}}
        self.store.path.write_text(json.dumps({'schemaVersion': 1, 'kind': 'item-tags', 'entries': {**good, **bad}}))
        assert self.entries() == good

    def test_rev_answers_unchanged_until_a_write(self):
        first = self.kind.write(None, {'schemaVersion': 1, 'set': {SWARM: {'name': 'Sample Swarm'}}})
        assert self.kind.read(None, first['revision']) == {'schemaVersion': 1, 'kind': 'item-tags',
                                                           'revision': first['revision'], 'unchanged': True}
        assert self.kind.read(None, first['revision'], uncached=True)['entries'] == first['entries']

    def test_form_routing_and_body_schema(self):
        kind = self.kind
        assert kind.shard_of(marks.Query({})) is None and kind.shard_of(marks.Query({'rev': '1'})) is None
        with self.assertRaises(marks.MarkError):
            kind.shard_of(marks.Query({'key': MESSAGE}))
        assert kind.shard_of({'schemaVersion': 1, 'set': {SWARM: {'name': 'x'}, MESSAGE: {'add': ['swarm01']}, CALL: None}}) is None
        for bad in ({'schemaVersion': 2, 'set': {SWARM: {'name': 'x'}}},
                    {'schemaVersion': 1, 'set': {}},
                    {'schemaVersion': 1, 'set': {'program:K8FSEV': {'add': ['swarm01']}}},
                    {'schemaVersion': 1, 'set': {'session:opencode:ses_fixture256abc': {'add': ['swarm01']}}},
                    {'schemaVersion': 1, 'set': {'tag:NO': {'name': 'x'}}},
                    {'schemaVersion': 1, 'set': {'item:nope': {'add': ['swarm01']}}},
                    {'schemaVersion': 1, 'set': {SWARM: {'name': 'x'}}, 'key': SWARM}):
            with self.assertRaises(marks.MarkError) as caught:
                kind.shard_of(bad)
            assert caught.exception.code == 400, bad
        with self.assertRaises(marks.MarkError):
            kind.shard_of({'schemaVersion': 1, 'set': {f'tag:many{n:04d}': {'name': 'x'} for n in range(101)}})


class Views(ScratchCase):
    """Saved-view roots carry the same tag assignments and share the item definitions in the same document."""

    def setUp(self):
        super().setUp()
        self.write({SWARM: {'name': 'Sample Swarm', 'color': 'blue'}, IDEA: {'name': 'Idea', 'color': 'amber'}})

    def test_the_kind_accepts_every_view_root_form_and_refuses_the_rest_before_publication(self):
        for key in (VIEW, VIEW_SUBTREE, VIEW_DOCK, VIEW_PICK, 'view:pick:dock:abc', 'view:pick:group:g1',
                    'view:pick:parcel:p1'):
            assert marks.entity(key) == 'view', key
            assert self.kind.shard_of({'schemaVersion': 1, 'set': {key: {'add': ['swarm01']}}}) is None, key
        assert self.write({VIEW: {'add': ['swarm01']}, VIEW_PICK: {'add': ['idea0002']}}) == {
            VIEW: {'tags': ['swarm01']}, VIEW_PICK: {'tags': ['idea0002']},
            SWARM: {'name': 'Sample Swarm', 'color': 'blue', 'created': 1000.0},
            IDEA: {'name': 'Idea', 'color': 'amber', 'created': 1000.0}}
        before = self.store.path.read_bytes()
        for key in ('view:', 'view:node:ROOT01', 'view:node:ap:lower', 'view:node:ap:ROOT01/x',
                    'view:node:hex:DEADBEEF', 'view:pick:other:x', 'view:pick:dock:',
                    'view:pick:dock:abcdefghijklmnopq', 'views:node:ap:ROOT01', 'view:node:ap:ROOT01 '):
            with self.assertRaises(ValueError):
                marks.entity(key)
            with self.assertRaises(marks.MarkError) as caught:
                self.kind.shard_of({'schemaVersion': 1, 'set': {key: {'add': ['swarm01']}}})
            assert caught.exception.code == 400, key
        assert self.store.path.read_bytes() == before

    def test_a_read_keeps_canonical_view_entries_and_drops_malformed_ones(self):
        self.store.path.parent.mkdir(parents=True, exist_ok=True)
        good = {VIEW: {'tags': ['swarm01']}, VIEW_PICK: {'tags': ['swarm01', 'idea0002']},
                SWARM: {'name': 'Sample Swarm', 'color': 'blue', 'created': 1.0}}
        bad = {'view:node:ROOT01': {'tags': ['swarm01']}, 'view:pick:other:x': {'tags': ['swarm01']},
               VIEW_SUBTREE: {'tags': []}, VIEW_DOCK: {'tags': 'swarm01'}, MESSAGE: {'tags': ['UPPER01']}}
        self.store.path.write_text(json.dumps({'schemaVersion': 1, 'kind': 'item-tags',
                                               'entries': {**good, **bad}}))
        assert self.entries() == good

    def test_an_item_and_views_share_one_tag_and_one_delete_strips_both_forms(self):
        self.write({MESSAGE: {'add': ['swarm01']}, VIEW: {'add': ['swarm01']},
                    VIEW_PICK: {'add': ['swarm01', 'idea0002']}})
        assert self.entries()[MESSAGE] == self.entries()[VIEW] == {'tags': ['swarm01']}
        published = []
        real = mark_files.publish
        with mock.patch.object(mark_files, 'publish', side_effect=lambda *a, **k: (published.append(1), real(*a, **k))[1]):
            entries = self.write({SWARM: None})
        assert published == [1]  # the one locked publication strips the id from both assignment forms
        assert entries[VIEW_PICK] == {'tags': ['idea0002']}  # an unrelated id stays
        assert MESSAGE not in entries and VIEW not in entries
        assert entries[IDEA] == {'name': 'Idea', 'color': 'amber', 'created': 1000.0}
        assert self.entries() == entries

    def test_a_view_assignment_shares_the_item_definition_without_a_second_entry(self):
        self.write({MESSAGE: {'add': ['swarm01']}, VIEW: {'add': ['swarm01']}})
        entries = self.entries()
        assert entries[MESSAGE] == entries[VIEW] == {'tags': ['swarm01']}
        assert entries[SWARM] == {'name': 'Sample Swarm', 'color': 'blue', 'created': 1000.0}
        assert set(entries) == {SWARM, IDEA, MESSAGE, VIEW}
        self.clock.now = 2000.0
        assert self.write({SWARM: {'name': 'Swarm'}})[SWARM] == {'name': 'Swarm', 'color': 'blue', 'created': 1000.0}
        assert self.entries()[MESSAGE] == self.entries()[VIEW] == {'tags': ['swarm01']}

    def test_two_devices_tag_one_view_and_keep_each_others_tags(self):
        phone = marks.ItemTagsKind(MarkDocument('item-tags', 'item_tags', clock=self.clock))
        self.write({VIEW_PICK: {'add': ['swarm01']}})
        self.write({VIEW_PICK: {'add': ['idea0002']}}, phone)  # its fresh locked read saw the desktop's tag
        assert self.entries()[VIEW_PICK] == {'tags': ['swarm01', 'idea0002']}
        self.write({VIEW_PICK: {'remove': ['swarm01']}})
        assert self.entries(phone)[VIEW_PICK] == {'tags': ['idea0002']}

    def test_a_view_has_no_tag_count_cap_on_write_or_read(self):
        ids = [f'tag{n:05d}' for n in range(200)]
        assert self.write({VIEW: {'add': ids}})[VIEW] == {'tags': ids}
        assert self.write({VIEW: {'add': ['onemore1']}})[VIEW] == {'tags': ids + ['onemore1']}
        assert self.entries()[VIEW] == {'tags': ids + ['onemore1']}
        self.write({VIEW: {'remove': ids}})
        assert self.entries()[VIEW] == {'tags': ['onemore1']}


class SavedViewIndependence(ScratchCase):
    """A saved view's own document, note evidence and versions never change through its tags, or its star ops through them."""

    def setUp(self):
        super().setUp()
        self.views = marks.ViewSavedKind(MarkDocument('view-saved', 'view_saved', clock=self.clock))
        trail = [{'id': 1, 'root': True, 'kind': 'node', 'handle': '[ap:ROOT01]', 'how': 'node',
                  'name': 'Root one', 'from': 'outside'},
                 {'id': 2, 'handle': '[ap:LINKA1]', 'how': 'node', 'name': 'Link A'}]
        self.saved = self.views.write(None, {'schemaVersion': 1, 'set': {
            VIEW: {'entries': trail, 'cursor': 0, 'note': '# why', 'device': 'desktop'}}})
        self.saved = self.views.write(None, {'schemaVersion': 1, 'set': {
            VIEW: {'text': '# why with detail', 'base': '# why', 'operationId': 'view-tags-fixture-note'}}})
        self.view_entry = self.saved['entries'][VIEW]

    def view_bytes(self):
        return Path(self.settings.mark_path('view_saved')).read_bytes()

    def library_files(self):
        return {path: path.read_bytes() for path in Path(self.settings.library_dir).rglob('*') if path.is_file()}

    def test_tag_operations_leave_the_saved_view_document_and_its_versions_byte_identical(self):
        before, versions = self.library_files(), self.views.note_versions(VIEW)
        assert len(versions['versions']) >= 2  # actual retained note versions, not just an empty evidence folder
        revision = self.views.read(None, None)['revision']
        self.write({SWARM: {'name': 'Sample Swarm', 'color': 'blue'}})
        self.write({VIEW: {'add': ['swarm01']}})
        self.write({VIEW: {'remove': ['swarm01']}})
        self.write({VIEW: {'add': ['swarm01']}})
        self.write({SWARM: {'name': 'Swarm'}})
        self.write({SWARM: {'color': 'pink'}})
        self.write({SWARM: None})
        after = self.library_files()
        view_path = Path(self.settings.mark_path('view_saved'))
        assert after[view_path] == before[view_path]
        assert all(after[path] == data for path, data in before.items())  # exact note/version evidence bytes too
        assert self.views.read(None, revision)['unchanged'] is True
        assert self.views.read(None, None)['entries'] == self.saved['entries']
        assert self.views.note_versions(VIEW) == versions
        assert set(after) - set(before) == {Path(self.settings.mark_path('item_tags'))}
        assert VIEW not in self.entries()  # deleting the tag stripped the view assignment too

    def test_unstar_undo_and_save_again_keep_independent_tags(self):
        self.write({SWARM: {'name': 'Sample Swarm'}, IDEA: {'name': 'Idea'}})
        self.write({VIEW: {'add': ['swarm01']}})
        tags = self.entries()[VIEW]
        assert self.views.write(None, {'schemaVersion': 1, 'set': {VIEW: None}})['entries'] == {}
        assert self.entries()[VIEW] == tags  # an explicit unstar removes the saved view, never its tags
        back = self.views.write(None, {'schemaVersion': 1, 'set': {VIEW: {**self.view_entry, 'whole': True}}})
        assert back['entries'][VIEW] == self.view_entry
        assert self.entries()[VIEW] == tags
        self.clock.now = 3000.0
        # A deliberate Save again is a whole write, as the caller sends it; without whole, saved/noted would
        # select the established legacy note-only precedence and keep the old trail.
        resaved = self.views.write(None, {'schemaVersion': 1, 'set': {
            VIEW: {**self.view_entry, 'cursor': 1, 'note': 'later words', 'whole': True}}})
        assert resaved['entries'][VIEW]['saved'] == 3000.0 and resaved['entries'][VIEW]['note'] == 'later words'
        assert self.entries()[VIEW] == tags  # Save again keeps the assignment
        kept = self.view_bytes()
        self.write({SWARM: None})
        assert self.view_bytes() == kept  # and deleting the tag never changes the saved view
        assert VIEW not in self.entries()


class RegistryExposure(unittest.TestCase):
    def test_the_registry_makes_the_kind_from_the_loader(self):
        registry = marks.Registry()
        kind = registry.kind('item-tags')
        assert kind is registry.kind('item-tags') and isinstance(kind, marks.ItemTagsKind)
        assert kind.store.path == Path(load().mark_path('item_tags'))
        assert kind.store.lock_path == Path(load().mark_lock('item_tags'))


class Route(ScratchCase):
    def setUp(self):
        super().setUp()
        self.httpd = httpd = ThreadingHTTPServer(('127.0.0.1', 0), server.Handler)
        httpd.marks = marks.Registry()  # the server's own registry: item-tags is made on its first request
        thread = threading.Thread(target=httpd.serve_forever, daemon=True)
        thread.start()

        def stop():
            httpd.shutdown()
            httpd.server_close()
            thread.join()
        self.addCleanup(stop)

    def request(self, route=ROUTE, method='GET', data=None):
        payload = json.dumps(data).encode() if data is not None else None
        conn = http.client.HTTPConnection('127.0.0.1', self.httpd.server_address[1], timeout=15)
        conn.putrequest(method, route)
        if payload is not None:
            conn.putheader('Content-Type', 'application/json')
            conn.putheader('Content-Length', str(len(payload)))
        conn.endheaders(payload)
        reply = conn.getresponse()
        read = reply.read()
        conn.close()
        return reply.status, json.loads(read) if read else None

    def test_the_one_marks_route_serves_the_kind_its_schema_and_persistence(self):
        assert self.request() == (200, {'schemaVersion': 1, 'kind': 'item-tags', 'revision': '0', 'entries': {}})
        status, made = self.request(method='POST', data={'schemaVersion': 1, 'set': {
            SWARM: {'name': 'Sample Swarm', 'color': 'blue'}, MESSAGE: {'add': ['swarm01']}, CALL: {'add': ['swarm01']}}})
        assert status == 200 and made['kind'] == 'item-tags'
        assert made['entries'][MESSAGE] == made['entries'][CALL] == {'tags': ['swarm01']}
        assert made['entries'][SWARM]['name'] == 'Sample Swarm' and made['entries'][SWARM]['created'] > 0
        assert self.request(ROUTE + '?rev=' + made['revision'])[1]['unchanged'] is True
        assert self.request(ROUTE + '?uncached=1')[1]['entries'] == made['entries']
        status, renamed = self.request(method='POST', data={'schemaVersion': 1, 'set': {SWARM: {'name': 'Swarm'}}})
        assert status == 200 and renamed['entries'][SWARM]['name'] == 'Swarm' and renamed['entries'][MESSAGE] == {'tags': ['swarm01']}
        assert json.loads(Path(self.settings.mark_path('item_tags')).read_text())['kind'] == 'item-tags'
        for data in ({'schemaVersion': 1, 'set': {SWARM: {'color': 'mauve'}}},
                     {'schemaVersion': 1, 'set': {MESSAGE: {'add': 'swarm01'}}},
                     {'schemaVersion': 1, 'set': {'program:K8FSEV': {'add': ['swarm01']}}},
                     {'schemaVersion': 2, 'set': {SWARM: {'name': 'x'}}},
                     {'schemaVersion': 1, 'set': {}}):
            status, reply = self.request(method='POST', data=data)
            assert (status, reply['status']) == (400, 'schema'), data
        status, removed = self.request(method='POST', data={'schemaVersion': 1, 'set': {SWARM: None}})
        assert status == 200 and removed['entries'] == {}
        assert marks.ItemTagsKind().read(None, None)['entries'] == {}
        assert self.request(ROUTE + '?key=' + MESSAGE)[0] == 400   # no per-key query: the kind is read whole
        assert self.request('/api/item-tags')[0] == 404            # and there is no route of its own

    def test_an_older_chat_only_partial_post_preserves_view_entries_and_definitions(self):
        status, first = self.request(method='POST', data={'schemaVersion': 1, 'set': {
            SWARM: {'name': 'Sample Swarm', 'color': 'blue'}, IDEA: {'name': 'Idea', 'color': 'amber'},
            VIEW: {'add': ['swarm01']}, MESSAGE: {'add': ['idea0002']}}})
        assert status == 200
        # An older chat-only browser declares item: and tag: keys only. Exactly its commands: one item's add and
        # one definition's colour. It names no view and never sends a whole document.
        older = {'schemaVersion': 1, 'set': {MESSAGE: {'add': ['swarm01']}, SWARM: {'color': 'pink'}}}
        assert all(key.startswith(('item:', 'tag:')) for key in older['set'])
        status, reply = self.request(method='POST', data=older)
        assert status == 200
        assert reply['entries'][VIEW] == {'tags': ['swarm01']}
        assert reply['entries'][IDEA] == first['entries'][IDEA]
        assert reply['entries'][SWARM] == {'name': 'Sample Swarm', 'color': 'pink',
                                           'created': first['entries'][SWARM]['created']}
        assert reply['entries'][MESSAGE] == {'tags': ['idea0002', 'swarm01']}
        stored = json.loads(Path(self.settings.mark_path('item_tags')).read_text())['entries']
        assert stored[VIEW] == {'tags': ['swarm01']} == self.request()[1]['entries'][VIEW]


if __name__ == '__main__':
    unittest.main()
