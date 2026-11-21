"""☆ item favorites: the key grammar, the readers' stamping, the store in the Library folder and /api/item-stars.

Everything runs in scratch folders (a scratch settings file for the server's import, an injected ItemStars and fake
readers), so the real Manager Library on E:, the real pin store and every live reader are never touched.
"""
import scratch_settings
import hashlib
import http.client
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch
from http.server import ThreadingHTTPServer
from urllib.parse import parse_qs, urlencode

import pytest

_SCRATCH = tempfile.mkdtemp(prefix='item-stars-')
_PREVIOUS_CONFIG = os.environ.get('OC_SESSION_HISTORY_CONFIG')
_CONFIG = Path(_SCRATCH) / 'history.json'
_CONFIG.write_text(json.dumps({'library_dir': str(Path(_SCRATCH) / 'library'),
                               'lock_dir': str(Path(_SCRATCH) / 'locks'),
                               'archive_path': str(Path(_SCRATCH) / 'archive.sqlite3'),
                               'export_dir': str(Path(_SCRATCH) / 'exports')}), encoding='utf-8')
os.environ['OC_SESSION_HISTORY_CONFIG'] = str(_CONFIG)
try:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    sys.path.insert(0, str(Path(__file__).resolve().parents[2] / 'scripts'))
    import server  # noqa: E402
    import item_keys  # noqa: E402
    from item_stars import CaptureError, ItemStars, capture_item  # noqa: E402
    from opencode_conversation import Message, build_rows  # noqa: E402
    from claude_reader import ReaderError  # noqa: E402
finally:
    if _PREVIOUS_CONFIG is None:
        os.environ.pop('OC_SESSION_HISTORY_CONFIG', None)
    else:
        os.environ['OC_SESSION_HISTORY_CONFIG'] = _PREVIOUS_CONFIG


def tearDownModule():
    shutil.rmtree(_SCRATCH, ignore_errors=True)


UUID = '11111111-2222-4333-8444-555555555555'
CLAUDE = 'claude:cc-' + UUID
SID = 'ses_abcdef123456'
OC = 'opencode:' + SID


def oc_message(data):
    return Message(data, json.dumps(data, separators=(',', ':')))


def oc_conversation():
    """An OpenCode conversation: a user message, a two-text-part assistant step with one tool, a streaming step."""
    return [oc_message({'id': 'msg_user1', 'type': 'user', 'text': 'Please check the build', 'time': {'created': 1000}}),
            oc_message({'id': 'msg_step1', 'type': 'assistant', 'finish': 'tool-calls', 'time': {'created': 2000, 'completed': 3000},
                        'content': [{'type': 'text', 'text': 'First part.'},
                                    {'type': 'tool', 'id': 'prt_tool1', 'name': 'shell',
                                     'state': {'status': 'completed', 'input': {'command': 'make'}, 'output': 'ok'}},
                                    {'type': 'text', 'text': 'Second part.'}]}),
            oc_message({'id': 'msg_step2', 'type': 'assistant', 'time': {'created': 4000},
                        'content': [{'type': 'text', 'text': 'still writing'},
                                    {'type': 'tool', 'id': 'prt_tool2', 'name': 'read',
                                     'state': {'status': 'streaming', 'input': {}}}]})]


class Keys(unittest.TestCase):
    def test_grammar_builds_parses_and_refuses(self):
        self.assertEqual(item_keys.message_key(CLAUDE, 'msg_01AbC'), 'item:' + CLAUDE + '@msg_01AbC')
        self.assertEqual(item_keys.call_key(OC, 'msg_x', 'prt_y'), 'item:' + OC + '@msg_x/prt_y')
        agent = item_keys.claude_session('cc-' + UUID, 'a1b2')
        self.assertEqual(agent, CLAUDE + '/agent-a1b2')
        self.assertEqual(item_keys.parse('item:' + agent + '@' + UUID + '/toolu_1'), (agent, UUID, 'toolu_1'))
        for bad in (None, '', 'item:' + CLAUDE, 'item:claude:cc-nope@m', 'item:' + OC + '@m/c/d', 'session:' + CLAUDE,
                    'item:' + OC + '@m@n', 'item:' + OC + '@has space'):
            self.assertFalse(item_keys.valid(bad), bad)
        self.assertIsNone(item_keys.message_key(CLAUDE, None))
        self.assertIsNone(item_keys.claude_session('not-a-uuid'))

    def test_stamp_row_follows_the_settled_identity_rule(self):
        row = {'kind': 'assistant', 'text': 'hello', 'partial': False,
               'calls': [{'id': 'toolu_a', 'status': 'stored'}, {'id': 'toolu_b', 'status': 'not-final-fragment'}]}
        item_keys.stamp_row(row, CLAUDE, 'msg_1')
        self.assertEqual(row['star'], {'key': 'item:' + CLAUDE + '@msg_1'})
        self.assertEqual(row['calls'][0]['star'], {'key': 'item:' + CLAUDE + '@msg_1/toolu_a'})
        self.assertNotIn('star', row['calls'][1])  # input still streaming
        for unstarrable in ({'kind': 'assistant', 'text': 'x', 'partial': True}, {'kind': 'assistant', 'text': '  '},
                            {'kind': 'task', 'text': 'x'}, {'kind': 'assistant', 'text': 'x', 'isMeta': True},
                            {'kind': 'result', 'text': 'x'}):
            item_keys.stamp_row(unstarrable, CLAUDE, 'msg_1')
            self.assertNotIn('star', unstarrable)
        oversize = item_keys.stamp_row({'kind': 'user', 'text': None, 'textBytes': 9 << 20}, CLAUDE, UUID)
        self.assertEqual(oversize['star']['key'], 'item:' + CLAUDE + '@' + UUID)
        self.assertNotIn('star', item_keys.stamp_row({'kind': 'assistant', 'text': 'x'}, None, 'msg_1'))

    def test_refs_ride_every_star_on_a_page_and_round_trip(self):
        page = {'events': [{'seq': 4, 'star': {'key': 'k1'}, 'calls': [{'star': {'key': 'k2'}}, {}]}, {'seq': 5}],
                'eventUpdates': [{'seq': 2, 'star': {'key': 'k3'}}]}
        item_keys.stamp_refs(page, 'claude', ['sref', 'cref'])
        ref = page['events'][0]['star']['ref']
        self.assertEqual(page['events'][0]['calls'][0]['star']['ref'], ref)
        self.assertEqual(item_keys.read_ref(ref), ('claude', ['sref', 'cref'], 4))
        self.assertEqual(item_keys.read_ref(page['eventUpdates'][0]['star']['ref'])[2], 2)
        for bad in ('x', 'r1.!!', item_keys.make_ref('elsewhere', ['a'], 1), item_keys.make_ref('opencode', [], 1)):
            with self.assertRaises(ValueError):
                item_keys.read_ref(bad)


class OpenCodeRows(unittest.TestCase):
    def test_build_rows_stamps_messages_text_parts_and_settled_calls(self):
        rows = build_rows(SID, oc_conversation())
        user = rows[0]
        self.assertEqual(user['star']['key'], 'item:' + OC + '@msg_user1')
        self.assertEqual(item_keys.read_ref(user['star']['ref']), ('opencode', [SID], 0))  # ses_ id + position
        text_parts = [r for r in rows if r['kind'] == 'assistant' and r['text'] in ('First part.', 'Second part.')]
        self.assertEqual({r['star']['key'] for r in text_parts}, {'item:' + OC + '@msg_step1'})  # one star per message
        tool_row = next(r for r in rows if r['calls'] and r['calls'][0]['id'] == 'prt_tool1')
        self.assertNotIn('star', tool_row)
        self.assertEqual(tool_row['calls'][0]['star']['key'], 'item:' + OC + '@msg_step1/prt_tool1')
        self.assertEqual(item_keys.read_ref(tool_row['calls'][0]['star']['ref'])[2], tool_row['seq'])
        streaming = next(r for r in rows if r['text'] == 'still writing')
        self.assertTrue(streaming['partial'])
        self.assertNotIn('star', streaming)
        running = next(r for r in rows if r['calls'] and r['calls'][0]['id'] == 'prt_tool2')
        self.assertNotIn('star', running['calls'][0])  # its input is still streaming


class HistoryRows(unittest.TestCase):
    def test_archived_rows_carry_stars_only_from_archived_native_ids(self):
        import types
        from urllib.parse import urlencode
        import history_fixture as fx
        from history_archive import HistoryArchive
        root = Path(tempfile.mkdtemp(prefix='item-history-'))
        self.addCleanup(shutil.rmtree, root, True)
        path = root / 'archive.sqlite3'
        archive = fx.Archive(path)
        turns = [fx.user(0, 1_792_000_000_000, 'old turn, archived before ids'),
                 {**fx.user(1, 1_792_000_001_000, 'please look'), 'id': UUID},
                 {**fx.assistant(2, 1_792_000_002_000, 'looked', tools=[{**fx.tool('Read', {'file_path': '/x'}), 'id': 'toolu_01'},
                                                                     fx.tool('Bash', {'command': 'ls'})]), 'id': 'msg_01'}]
        archive.add(CLAUDE, turns=turns, source=fx.host_record(UUID))
        archive.close()
        reader = HistoryArchive(settings=lambda: types.SimpleNamespace(archive_path=str(path)))
        page = reader.route('/api/history/events', urlencode({'key': CLAUDE, 'fromSeq': 0}))
        rows = page['events']
        self.assertNotIn('star', rows[0])
        self.assertEqual(rows[1]['star']['key'], 'item:' + CLAUDE + '@' + UUID)
        self.assertEqual(rows[2]['star']['key'], 'item:' + CLAUDE + '@msg_01')
        self.assertEqual(rows[2]['calls'][0]['star']['key'], 'item:' + CLAUDE + '@msg_01/toolu_01')
        self.assertNotIn('star', rows[2]['calls'][1])
        self.assertEqual(item_keys.read_ref(rows[2]['star']['ref']), ('history', [CLAUDE], 2))


class Store(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp(prefix='item-store-'))
        self.addCleanup(shutil.rmtree, self.root, True)
        self.clock = iter(range(1000, 2000))
        self.store = ItemStars(self.root / 'library' / 'item-favorites', self.root / 'state' / 'item-favorites.lock',
                               clock=lambda: next(self.clock))
        self.key = 'item:' + OC + '@msg_user1'
        self.captures = 0

    def capture(self, text='whole text'):
        def run():
            self.captures += 1
            return ({'kind': 'message', 'role': 'user', 'excerpt': text[:200], 'availability': 'full', 'session': OC},
                    {'schemaVersion': 1, 'key': self.key, 'kind': 'message', 'text': text})
        return run

    def test_i1_default_lock_comes_from_the_loader(self):
        from oc_history_settings import load
        settings = load()
        self.assertEqual(ItemStars().lock_path, Path(settings.item_favorites_lock))
        self.assertEqual(ItemStars(self.root / 'other').lock_path, Path(settings.item_favorites_lock))

    def test_i2_unreadable_index_raises_and_changes_no_bytes(self):
        self.store.star(self.key, self.capture())
        before = self.store.index_path.read_bytes()
        bodies = {p.name: p.read_bytes() for p in self.store.bodies.iterdir()}
        read_text = Path.read_text

        def denied(path, *args, **kwargs):
            if path == self.store.index_path:
                raise PermissionError('denied')
            return read_text(path, *args, **kwargs)

        with patch.object(Path, 'read_text', denied):
            for operation in (lambda: self.store.star(self.key, self.capture()), lambda: self.store.unstar(self.key),
                              lambda: self.store.note(self.key, 'Changed'), lambda: self.store.unstar(self.key, delete_note=True)):
                self.store._stamp = None
                with self.assertRaises(PermissionError):
                    operation()
        self.assertEqual(self.store.index_path.read_bytes(), before)
        self.assertEqual({p.name: p.read_bytes() for p in self.store.bodies.iterdir()}, bodies)

    def test_i3_unparseable_index_is_preserved_then_starts_empty(self):
        self.store.star(self.key, self.capture())
        bodies = {p.name: p.read_bytes() for p in self.store.bodies.iterdir()}
        self.store.index_path.write_bytes(b'{broken')
        self.store._stamp = None
        self.key = 'item:' + OC + '@msg_new'
        self.store.star(self.key, self.capture('New'))
        saved = list(self.store.folder.glob('index.json.unreadable-*'))
        self.assertEqual(len(saved), 1)
        self.assertEqual(saved[0].read_bytes(), b'{broken')
        self.assertEqual(set(self.store.all()), {self.key})
        for name, body in bodies.items():
            self.assertEqual((self.store.bodies / name).read_bytes(), body)

    def test_u03_wrong_roots_are_preserved_without_changing_saved_bodies(self):
        self.store.star(self.key, self.capture())
        bodies = {p.name: p.read_bytes() for p in self.store.bodies.iterdir()}
        for n, damaged in enumerate((b'[]', b'null', b'"saved note words"')):
            self.store.index_path.write_bytes(damaged)
            self.store._stamp = None
            self.assertEqual(self.store.all(), {})  # Legacy display parsing never mutates a wrong root.
            self.key = 'item:' + OC + '@msg_new' + str(n)
            self.store.star(self.key, self.capture('new words'))
            copies = list(self.store.folder.glob('index.json.unreadable-*'))
            self.assertIn(damaged, [p.read_bytes() for p in copies])
        for name, body in bodies.items():
            self.assertEqual((self.store.bodies / name).read_bytes(), body)

    def test_u03_failed_preservation_never_publishes_index_or_body(self):
        self.store.star(self.key, self.capture())
        bodies = {p.name: p.read_bytes() for p in self.store.bodies.iterdir()}
        read_bytes = Path.read_bytes
        for damaged in (b'{recoverable note words\xff', b'["wrong root words"]'):
            for failure in (PermissionError, FileNotFoundError):
                self.store.index_path.write_bytes(damaged)
                self.store._stamp = None
                def denied(target):
                    if target == self.store.index_path:
                        raise failure('copy source unavailable')
                    return read_bytes(target)
                with self.subTest(damaged=damaged, failure=failure), patch.object(Path, 'read_bytes', denied):
                    with self.assertRaises(failure):
                        self.store.star(self.key, self.capture('must not publish'))
                self.assertEqual(self.store.index_path.read_bytes(), damaged)
                self.assertEqual({p.name: p.read_bytes() for p in self.store.bodies.iterdir()}, bodies)
                self.assertEqual(list(self.store.folder.glob('index.json.unreadable-*')), [])

    def test_star_saves_body_read_back_and_is_idempotent(self):
        entry, how = self.store.star(self.key, self.capture('x' * 50000))
        self.assertEqual(how, 'captured')
        self.assertEqual(self.store.body(self.key)['text'], 'x' * 50000)  # whole, never cropped
        self.assertTrue((self.root / 'library' / 'item-favorites' / 'bodies' / entry['body']['file']).is_file())
        self.assertTrue((self.root / 'state' / 'item-favorites.lock').is_file())
        again, how = self.store.star(self.key, self.capture('changed'))
        self.assertEqual((how, again), ('existing', entry))
        self.assertEqual(self.captures, 1)
        self.assertEqual(self.store.body(self.key)['text'], 'x' * 50000)  # the first evidence is kept

    def test_unstar_is_lossless_and_restar_restores_exactly(self):
        entry, _ = self.store.star(self.key, self.capture())
        self.assertTrue(self.store.note(self.key, 'waiting on Dan'))
        noted = self.store.all()[self.key]
        self.assertTrue(self.store.unstar(self.key))
        self.assertEqual(self.store.all(), {})
        self.assertEqual(self.store.get(self.key), (noted, 'retained'))
        self.assertEqual(self.store.body(self.key)['text'], 'whole text')
        restored, how = self.store.star(self.key, self.capture('never read'))
        self.assertEqual((how, restored), ('restored', noted))
        self.assertEqual(restored['pinned_at'], entry['pinned_at'])
        self.assertEqual(self.captures, 1)
        self.assertFalse(self.store.unstar('item:' + OC + '@msg_other'))

    def test_failed_capture_writes_nothing_and_notes_need_a_star(self):
        def boom():
            raise CaptureError(409, 'changed', 'gone')
        with self.assertRaises(CaptureError):
            self.store.star(self.key, boom)
        self.assertFalse((self.root / 'library' / 'item-favorites' / 'index.json').exists())
        self.assertFalse(self.store.note(self.key, 'x'))
        self.assertFalse(self.store.note(self.key, 'two\nlines'))  # a key never saved still needs its star first
        self.assertFalse((self.root / 'library' / 'item-favorites' / 'index.json').exists())
        with self.assertRaises(ValueError):
            self.store.star('session:' + OC, self.capture())

    def test_combined_unstar_clears_note_in_one_publication_and_keeps_exact_evidence(self):
        self.store.star(self.key, self.capture('whole saved evidence'))
        self.store.note(self.key, 'first line\nsecond line')
        original = self.store.get(self.key)[0]
        bodies = {p.name: p.read_bytes() for p in self.store.bodies.iterdir()}
        with patch.object(self.store, '_publish', wraps=self.store._publish) as publish:
            self.assertTrue(self.store.unstar(self.key, delete_note=True))
        self.assertEqual(publish.call_count, 1)
        self.assertEqual(publish.call_args.args[0], self.store.index_path)
        expected = {k: v for k, v in original.items() if k not in ('note', 'noted')}
        self.assertEqual(self.store.get(self.key), (expected, 'retained'))
        self.assertEqual(self.store.all(), {})
        self.assertEqual(self.store.retained_notes(), {})
        self.assertEqual(self.store.retained_noted(), {})
        self.assertEqual({p.name: p.read_bytes() for p in self.store.bodies.iterdir()}, bodies)
        self.assertIn(original['note'], {v['text'] for v in self.store.note_versions(self.key)['versions']})
        self.assertEqual(self.store.star(self.key, self.capture('never recapture')), (expected, 'restored'))
        self.assertEqual(self.captures, 1)

    def test_combined_unstar_also_clears_retained_note_and_is_idempotent(self):
        self.store.star(self.key, self.capture())
        self.store.note(self.key, 'retained task')
        self.store.unstar(self.key)
        self.assertTrue(self.store.unstar(self.key, delete_note=True))
        before = self.store.index_path.read_bytes()
        with patch.object(self.store, '_publish', wraps=self.store._publish) as publish:
            self.assertFalse(self.store.unstar(self.key, delete_note=True))
            self.assertFalse(self.store.unstar('item:' + OC + '@msg_other', delete_note=True))
        publish.assert_not_called()
        self.assertEqual(self.store.index_path.read_bytes(), before)

    def test_combined_unstar_publication_failure_keeps_both_and_other_entries(self):
        self.store.star(self.key, self.capture())
        self.store.note(self.key, 'do not lose on failure')
        other = 'item:' + OC + '@msg_other'
        self.store.star(other, self.capture('other saved body'))
        self.store.note(other, 'unrelated note')
        before = self.store.index_path.read_bytes()
        with patch.object(self.store, '_publish', side_effect=OSError('fixture cannot publish')):
            with self.assertRaises(OSError):
                self.store.unstar(self.key, delete_note=True)
        self.assertEqual(self.store.index_path.read_bytes(), before)
        self.assertEqual(self.store.all()[self.key]['note'], 'do not lose on failure')
        self.assertEqual(self.store.all()[other]['note'], 'unrelated note')

    def test_a_note_is_multi_line_and_outlives_the_star(self):
        self.store.star(self.key, self.capture())
        self.assertTrue(self.store.note(self.key, '  first line\r\nsecond line\rthird  \n'))
        self.assertEqual(self.store.all()[self.key]['note'], 'first line\nsecond line\nthird')
        self.assertEqual(self.store.retained_notes(), {})
        self.assertTrue(self.store.unstar(self.key))
        # A retained entry's note stays editable and is listed for the page; re-star brings back the latest one.
        self.assertEqual(self.store.retained_notes(), {self.key: 'first line\nsecond line\nthird'})
        self.assertTrue(self.store.note(self.key, 'why it mattered\n\nlater thoughts'))
        self.assertEqual(self.store.get(self.key)[1], 'retained')
        self.assertEqual(self.store.retained_notes(), {self.key: 'why it mattered\n\nlater thoughts'})
        restored, how = self.store.star(self.key, self.capture('never read'))
        self.assertEqual((how, restored['note']), ('restored', 'why it mattered\n\nlater thoughts'))
        self.assertEqual(self.captures, 1)
        self.store.unstar(self.key)
        # The retained entry that carries a note, whole (the ★ list's 📝 group), and noted: when its text last changed.
        entry = self.store.get(self.key)[0]
        self.assertEqual(self.store.retained_noted(), {self.key: entry})
        self.assertGreater(entry['noted'], entry['pinned_at'])
        before = entry['noted']
        self.assertTrue(self.store.note(self.key, 'why it mattered\n\nlater thoughts'))  # unchanged text: nothing written
        self.assertEqual(self.store.get(self.key)[0]['noted'], before)
        self.assertTrue(self.store.note(self.key, 'a newer thought'))
        self.assertGreater(self.store.get(self.key)[0]['noted'], before)
        self.assertTrue(self.store.note(self.key, '   '))  # clearing a retained note
        self.assertNotIn('note', self.store.get(self.key)[0])
        self.assertNotIn('noted', self.store.get(self.key)[0])
        self.assertEqual(self.store.retained_notes(), {})
        self.assertEqual(self.store.retained_noted(), {})
        self.assertTrue(self.store.note(self.key, 'x' * 16000))
        with self.assertRaises(ValueError):
            self.store.note(self.key, 'x' * 16001)
        with self.assertRaises(ValueError):
            self.store.note(self.key, None)

    def test_unknown_files_are_ignored_and_a_changed_body_is_refused(self):
        entry, _ = self.store.star(self.key, self.capture())
        bodies = self.root / 'library' / 'item-favorites' / 'bodies'
        (bodies / 'notes.sync-conflict.txt').write_text('syncthing')
        self.assertEqual(list(self.store.all()), [self.key])
        (bodies / entry['body']['file']).write_text('{"tampered": true}')
        with self.assertRaises(CaptureError):
            self.store.body(self.key)


def page_of(rows, source='opencode', epoch='oc_epoch'):
    return {'events': rows, 'source': source, 'fileEpoch': epoch}


class Capture(unittest.TestCase):
    def reader(self, backend='opencode', address=None):
        rows = build_rows(SID, oc_conversation())
        address = address or [SID]
        pages = []

        def read_page(b, a, start):
            pages.append(start)
            self.assertEqual((b, a), (backend, address))
            return item_keys.stamp_refs(page_of([dict(r, calls=[dict(c) for c in r['calls']]) for r in rows[start:start + 100]]),
                                        backend, address)

        snapshots = []

        def read_snapshot(b, a, page, call):
            snapshots.append(call['callRef'])
            return {'input': '{"command":"make"}', 'output': 'ok', 'status': 'stored', 'inputBytes': 18, 'outputBytes': 2,
                    'diff': None, 'inputFinal': True}
        return rows, read_page, read_snapshot, pages, snapshots

    def test_a_message_is_saved_whole_from_every_row_carrying_its_key(self):
        rows, read_page, read_snapshot, pages, _ = self.reader()
        second = next(r for r in rows if r['text'] == 'Second part.')
        ref = item_keys.make_ref('opencode', [SID], second['seq'])
        fields, body = capture_item(second['star']['key'], ref, read_page, read_snapshot, label={'title': 'T', 'program': 'nope'})
        self.assertEqual(body['text'], 'First part.\n\nSecond part.')
        self.assertEqual((body['parts'], fields['availability'], fields['role']), (2, 'full', 'assistant'))
        self.assertEqual(fields['label'], {'title': 'T'})  # a malformed program core is dropped
        self.assertEqual(pages, [0])

    def test_a_call_is_its_whole_snapshot_and_a_moved_key_fails(self):
        rows, read_page, read_snapshot, _, snapshots = self.reader()
        tool_row = next(r for r in rows if r['calls'] and r['calls'][0]['id'] == 'prt_tool1')
        key = tool_row['calls'][0]['star']['key']
        fields, body = capture_item(key, item_keys.make_ref('opencode', [SID], tool_row['seq']), read_page, read_snapshot)
        self.assertEqual((body['input'], body['output'], fields['tool'], fields['availability']),
                         ('{"command":"make"}', 'ok', 'shell', 'full'))
        self.assertEqual(snapshots, [tool_row['calls'][0]['callRef']])
        # A ref past the end is a hint. The key is still in this reader, so the star is that call, not a failure and not a neighbour.
        moved, moved_body = capture_item(key, item_keys.make_ref('opencode', [SID], len(rows)), read_page, read_snapshot)
        self.assertEqual(moved_body['input'], '{"command":"make"}')
        self.assertEqual(moved['seq'], tool_row['seq'])
        with self.assertRaises(CaptureError):
            capture_item('item:' + OC + '@msg_gone', item_keys.make_ref('opencode', [SID], 0), read_page, read_snapshot)

    def test_an_oversize_call_keeps_its_row_facts_labelled(self):
        rows, read_page, _, _, _ = self.reader()
        tool_row = next(r for r in rows if r['calls'] and r['calls'][0]['id'] == 'prt_tool1')

        def too_big(*_):
            raise CaptureError(413, 'body-limit', 'exceeds 8 MiB')
        fields, body = capture_item(tool_row['calls'][0]['star']['key'], item_keys.make_ref('opencode', [SID], tool_row['seq']),
                                    read_page, too_big)
        self.assertEqual((fields['availability'], body['name']), ('oversize', 'shell'))
        self.assertNotIn('input', body)


class Routes(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp(prefix='item-routes-'))
        self.addCleanup(shutil.rmtree, self.root, True)
        self.store = ItemStars(self.root / 'library' / 'item-favorites', self.root / 'state' / 'item-favorites.lock')
        rows = build_rows(SID, oc_conversation())
        test = self

        class OpenCode:
            def events(self, *, id, fromSeq=None, fileEpoch=None, cursor=None):
                test.assertEqual(id, SID)
                start = int(cursor) if cursor else fromSeq or 0
                test.reads.append(('opencode', start))
                chosen = [dict(r, calls=[dict(c) for c in r['calls']]) for r in rows[start:start + 100]]
                more = start + len(chosen) < len(rows)
                return item_keys.stamp_refs({**page_of(chosen), 'hasMore': more,
                                            'nextCursor': str(start + len(chosen)) if more else None}, 'opencode', [id])

            def snapshot(self, *, id, callRef, fileEpoch):
                return {'input': 'in', 'output': 'out', 'status': 'stored', 'inputFinal': True}

            def _metadata(self, sid):
                if sid != SID:
                    raise ReaderError(404, 'missing', 'gone')
                return {'id': sid}, 10

        class Archive:
            """Route stays for History event pages. Key-only resolve asks sessions(keys=), as HistoryArchive does."""

            def __init__(self):
                self.session_calls = []
                self.route_calls = []

            def route(self, path, query):
                self.route_calls.append((path, query))
                return {'claude': [], 'opencode': [], 'missing': ['x']}

            def sessions(self, unit=None, keys=None):
                self.session_calls.append(list(keys or []))
                return {'claude': [], 'opencode': [], 'missing': list(keys or [])}

        self.rows = rows
        self.reads = []
        self.archive = Archive()
        self.httpd = ThreadingHTTPServer(('127.0.0.1', 0), server.Handler)
        self.httpd.item_stars, self.httpd.opencode_conversation, self.httpd.history_archive = self.store, OpenCode(), self.archive
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()
        self.addCleanup(self.httpd.server_close)
        self.addCleanup(self.httpd.shutdown)

    def request(self, path, method='GET', body=None, content_type='application/json'):
        connection = http.client.HTTPConnection('127.0.0.1', self.httpd.server_address[1], timeout=10)
        headers = {'Content-Type': content_type} if body is not None else {}
        connection.request(method, path, body=json.dumps(body) if body is not None else None, headers=headers)
        response = connection.getresponse()
        data = response.read()
        connection.close()
        return response.status, json.loads(data) if data else None

    def star_of(self, text):
        page = item_keys.stamp_refs(page_of([dict(r) for r in self.rows]), 'opencode', [SID])
        return next(r for r in page['events'] if r['text'] == text)['star']

    def save_position(self, key, backend, seq):
        self.store.star(key, lambda: ({'session': item_keys.parse(key)[0], 'kind': 'message', 'backend': backend, 'seq': seq},
                                     {'schemaVersion': 1, 'key': key, 'kind': 'message', 'text': 'saved whole'}))

    def resolve_in(self, key, backend, address):
        return self.request('/api/item-stars/resolve?' + urlencode(
            {'key': key, 'reader': json.dumps({'backend': backend, 'address': address})}))

    def fill_rows(self, key, position, total=750, call=False):
        self.rows[:] = [{'seq': n, 'kind': 'assistant', 'text': 'neighbour ' + str(n), 'calls': []} for n in range(total)]
        holder = self.rows[position]
        if call:
            holder = {'id': 'prt_target', 'status': 'stored'}
            self.rows[position]['calls'] = [holder]
        holder['star'] = {'key': key}

    def test_resolve_finds_a_key_earlier_than_its_saved_position(self):
        key = 'item:' + OC + '@msg_earlier'
        self.save_position(key, 'opencode', 643)
        self.fill_rows(key, 30)
        before = self.store.index_path.read_bytes()
        code, where = self.resolve_in(key, 'opencode', [SID])
        self.assertEqual((code, where['available'], where['seq'], where['complete']), (200, True, 30, True))
        self.assertEqual(self.reads, [('opencode', 0)])
        self.assertEqual(self.store.index_path.read_bytes(), before)

    def test_resolve_finds_a_call_later_by_more_than_four_pages(self):
        key = 'item:' + OC + '@msg_later/prt_target'
        self.save_position(key, 'opencode', 2)
        self.fill_rows(key, 643, call=True)
        code, where = self.resolve_in(key, 'opencode', [SID])
        self.assertEqual((code, where['seq'], where['fileEpoch']), (200, 643, 'oc_epoch'))
        self.assertEqual(self.reads, [('opencode', n) for n in range(0, 700, 100)])

    def test_resolve_live_star_in_history_uses_historys_own_position(self):
        import types
        import history_fixture as fx
        from history_archive import HistoryArchive
        for session, backend in ((CLAUDE, 'claude'), (OC, 'opencode')):
            with self.subTest(backend=backend):
                key = 'item:' + session + '@msg_report'
                self.save_position(key, backend, 443)
                path = self.root / (backend + '.sqlite3')
                archive = fx.Archive(path)
                turns = [{**fx.user(n, 1_792_000_000_000 + n, 'turn ' + str(n)),
                          'id': 'msg_report' if n == 230 else 'msg_' + str(n)} for n in range(550)]
                archive.add(session, turns=turns, source=fx.host_record(UUID) if backend == 'claude' else None)
                archive.close()
                self.httpd.history_archive = HistoryArchive(settings=lambda: types.SimpleNamespace(archive_path=str(path)))
                code, where = self.resolve_in(key, 'history', [session])
                self.assertEqual((code, where['seq'], where['available']), (200, 230, True), where)
                self.assertEqual(self.store.get(key)[0]['seq'], 443)  # evidence is never rewritten

    def test_resolve_missing_key_exhausts_the_conversation_not_a_neighbour(self):
        key = 'item:' + OC + '@msg_missing'
        self.save_position(key, 'history', 443)
        self.fill_rows('item:' + OC + '@msg_other', 230)
        code, where = self.resolve_in(key, 'opencode', [SID])
        self.assertEqual((code, where['seq'], where['available'], where['complete']), (200, None, True, True))
        self.assertEqual(self.reads, [('opencode', n) for n in range(0, 800, 100)])
        self.assertEqual(self.store.body(key)['text'], 'saved whole')

    def test_resolve_claude_host_native_and_subagent_readers_and_cold_index(self):
        test = self
        for source, agent in (('host', ''), ('native', ''), ('native', '/agent-a1b2')):
            with self.subTest(source=source, agent=agent):
                key = 'item:' + CLAUDE + agent + '@msg_native/toolu_target'
                pages = []

                class Claude:
                    def _inventory_call(self, method, **params):
                        return []

                    def events(self, **params):
                        pages.append(params)
                        if len(pages) == 1:
                            return {'events': [], 'status': 'indexing'}
                        start = int(params.get('cursor') or params.get('fromSeq') or 0)
                        test.assertEqual((params['sessionRef'], params['scopeRef']), (source, 'main'))
                        rows = [{'seq': n, 'kind': 'assistant', 'calls': [{'star': {'key': key}}] if n == 643 else []}
                                for n in range(start, min(start + 100, 750))]
                        return {'events': rows, 'source': source, 'fileEpoch': 'c_epoch', 'status': 'complete',
                                'hasMore': start < 650, 'nextCursor': str(start + 100) if start < 650 else None}

                self.httpd.claude_reader = Claude()
                code, where = self.resolve_in(key, 'claude', [source, 'main'])
                self.assertEqual((code, where['seq'], where['available']), (200, 643, True), where)
                self.assertEqual(len(pages), 8)  # cold read plus all seven pages, not five attempts

    def test_resolve_trimmed_claude_tombstone_is_not_live_even_before_pruned_at(self):
        class Claude:
            def _inventory_call(self, method, **params):
                return [{'execution_id': 'cc-' + UUID, 'archived': {'at': 1793400000000, 'key': CLAUDE, 'by': 'forget'}}]

            def events(self, **params):
                raise AssertionError('never open a tombstone as a live conversation')

        class Archive:
            def __init__(self):
                self.session_calls = []
                self.route_calls = []

            def _rows(self):
                return {'claude': [{'sessionRef': 'h_session', 'scopes': [{'scopeRef': 'h_main'}],
                                    'title': 'kept copy', 'archived': {'key': CLAUDE, 'prunedAt': None}}],
                        'opencode': []}

            def route(self, path, query):
                self.route_calls.append((path, query))
                return self._rows()

            def sessions(self, unit=None, keys=None):
                self.session_calls.append(list(keys or []))
                return self._rows()

        archive = Archive()
        self.httpd.claude_reader, self.httpd.history_archive = Claude(), archive
        key = 'item:' + CLAUDE + '@msg_report'
        code, where = self.request('/api/item-stars/resolve?' + urlencode({'key': key}))
        self.assertEqual((code, where['live'], where['trimmed'], where['history']['key']), (200, None, True, CLAUDE))
        self.assertEqual(where['history']['program'], None)
        self.assertNotIn('manager', where['history'])
        self.assertEqual(archive.session_calls, [[CLAUDE]])
        self.assertEqual(archive.route_calls, [])
        code, where = self.resolve_in(key, 'claude', ['old_host_handle', 'main'])
        self.assertEqual((code, where['available'], where['seq'], where['trimmed']), (200, False, None, True))

    def test_resolve_history_projects_recorded_role_and_program_not_a_send_claim(self):
        class Archive:
            def __init__(self):
                self.session_calls = []
                self.route_calls = []

            def _rows(self):
                return {'claude': [], 'opencode': [{
                    'id': 'ses_mgr000000001', 'sessionRef': 'h_oc', 'scopes': [{'scopeRef': 'h_main'}],
                    'title': 'Manager-Session-9', 'kind': 'manager', 'role': 'Manager', 'manager': True,
                    'fileEpoch': 'h_epoch', 'program': 'AB12CD', 'lineage': {'program': 'SHOULD'},
                    'archived': {'key': 'opencode:ses_mgr000000001'}}]}

            def route(self, path, query):
                self.route_calls.append((path, query))
                return self._rows()

            def sessions(self, unit=None, keys=None):
                self.session_calls.append(list(keys or []))
                return self._rows()

        archive = Archive()
        self.httpd.history_archive = archive
        code, where = self.request('/api/item-stars/resolve?' + urlencode({'key': 'item:opencode:ses_mgr000000001@msg_1'}))
        self.assertEqual(code, 200)
        self.assertEqual(where['history'], {
            'key': 'opencode:ses_mgr000000001', 'sessionRef': 'h_oc', 'scopeRef': 'h_main',
            'fileEpoch': 'h_epoch', 'title': 'Manager-Session-9', 'program': 'AB12CD', 'role': 'Manager',
            'displayRole': None, 'roleSource': None, 'kind': 'manager', 'ocRole': None,
            'archivedBackend': 'opencode'})
        self.assertNotIn('manager', where['history'])
        self.assertEqual(archive.session_calls, [['opencode:ses_mgr000000001']])
        self.assertEqual(archive.route_calls, [])

    def test_resolve_history_asks_sessions_keys_not_route(self):
        """Key-only resolve reads HistoryArchive.sessions(keys=), the binding copy's surface, not route()."""
        archive = self.httpd.history_archive
        self.assertTrue(callable(getattr(archive, 'sessions', None)))
        code, where = self.request('/api/item-stars/resolve?' + urlencode({'key': 'item:' + OC + '@msg_absent'}))
        self.assertEqual(code, 200, where)
        self.assertIsNone(where['history'])
        self.assertEqual(archive.session_calls, [[OC]])
        self.assertEqual(archive.route_calls, [])

    def test_resolve_destination_schema_and_unavailable_reader(self):
        key = 'item:' + OC + '@msg_gone'
        for reader in ({'backend': 'claude', 'address': ['only_one']}, {'backend': 'elsewhere', 'address': [SID]},
                       {'backend': 'opencode', 'address': SID}, {'backend': 'opencode', 'address': None}):
            with self.subTest(reader=reader):
                code, _ = self.request('/api/item-stars/resolve?' + urlencode({'key': key, 'reader': json.dumps(reader)}))
                self.assertEqual(code, 400)

        def unavailable(**params):
            raise ReaderError(404, 'missing', 'conversation removed')
        self.httpd.opencode_conversation.events = unavailable
        code, where = self.resolve_in(key, 'opencode', [SID])
        self.assertEqual((code, where['available'], where['seq'], where['status']), (200, False, None, 'missing'))

    def test_star_unstar_note_and_reads(self):
        self.assertEqual(self.request('/api/item-stars'), (200, {'schemaVersion': 1, 'revision': '0', 'stars': {}, 'retainedNotes': {},
                                                                 'retainedNoted': {}}))
        star = self.star_of('Please check the build')
        code, reply = self.request('/api/item-stars', 'POST', {'schemaVersion': 1, **star, 'starred': True,
                                                               'label': {'title': 'Worker', 'role': 'Quick worker'}})
        self.assertEqual(code, 200, reply)
        self.assertEqual((reply['saved'], list(reply['stars'])), ('captured', [star['key']]))
        self.assertEqual(reply['entry']['label'], {'title': 'Worker', 'role': 'Quick worker'})
        code, saved = self.request('/api/item-stars?key=' + star['key'])
        self.assertEqual((code, saved['body']['text'], saved['starred']), (200, 'Please check the build', True))
        revision = reply['revision']
        self.assertEqual(self.request('/api/item-stars?rev=' + revision)[1], {'schemaVersion': 1, 'revision': revision, 'unchanged': True})
        self.assertEqual(self.request('/api/item-stars', 'POST', {'schemaVersion': 1, 'key': star['key'], 'note': 'later'})[1]['entry']['note'], 'later')
        code, reply = self.request('/api/item-stars', 'POST', {'schemaVersion': 1, 'key': star['key'], 'starred': False})
        self.assertEqual((code, reply['stars'], reply['entry']), (200, {}, None))
        self.assertEqual(self.request('/api/item-stars', 'POST', {'schemaVersion': 1, **star, 'starred': True})[1]['saved'], 'restored')
        # The ★ list's Star again carries no ref: a retained star comes back exactly (note and first evidence), never re-read.
        pinned = self.store.get(star['key'])[0]['pinned_at']
        self.request('/api/item-stars', 'POST', {'schemaVersion': 1, 'key': star['key'], 'starred': False})
        code, reply = self.request('/api/item-stars', 'POST', {'schemaVersion': 1, 'key': star['key'], 'starred': True})
        self.assertEqual((code, reply['saved'], reply['entry']['pinned_at'], reply['entry']['note']), (200, 'restored', pinned, 'later'))
        # Unstarred, its note is still edited (multi-line) and the index replies list it, so the page can show it.
        self.request('/api/item-stars', 'POST', {'schemaVersion': 1, 'key': star['key'], 'starred': False})
        code, reply = self.request('/api/item-stars', 'POST', {'schemaVersion': 1, 'key': star['key'], 'note': 'line one\nline two'})
        self.assertEqual((code, reply['stars'], reply['retainedNotes'], reply['entry']['note']),
                         (200, {}, {star['key']: 'line one\nline two'}, 'line one\nline two'))
        self.assertEqual(self.request('/api/item-stars')[1]['retainedNotes'], {star['key']: 'line one\nline two'})
        # Additively, the noted retained entry whole (the ★ list's 📝 group): who, excerpt, where and when, never its body.
        noted = self.request('/api/item-stars')[1]['retainedNoted']
        self.assertEqual(list(noted), [star['key']])
        self.assertEqual((noted[star['key']]['note'], noted[star['key']]['excerpt'], noted[star['key']]['label']),
                         ('line one\nline two', 'Please check the build', {'title': 'Worker', 'role': 'Quick worker'}))
        self.assertEqual(reply['retainedNoted'], noted)
        self.assertNotIn('text', noted[star['key']])
        long_note = 'é' * 16000  # the whole limit in a two-byte script fits the body bound
        self.assertEqual(self.request('/api/item-stars', 'POST', {'schemaVersion': 1, 'key': star['key'], 'note': long_note})[0], 200)
        code, reply = self.request('/api/item-stars', 'POST', {'schemaVersion': 1, 'key': 'item:' + OC + '@msg_never', 'note': 'x'})
        self.assertEqual((code, reply['status']), (404, 'missing'))
        self.request('/api/item-stars', 'POST', {'schemaVersion': 1, 'key': star['key'], 'starred': True})
        code, where = self.request('/api/item-stars/resolve?key=' + star['key'])
        self.assertEqual((code, where['live'], where['history'], where['session']), (200, {'backend': 'opencode', 'id': SID}, None, OC))
        self.assertEqual(self.archive.session_calls, [[OC]])
        self.assertEqual(self.archive.route_calls, [])

    def test_combined_unstar_and_note_route_uses_the_one_store_change(self):
        star = self.star_of('Please check the build')
        self.request('/api/item-stars', 'POST', {'schemaVersion': 1, **star, 'starred': True})
        self.request('/api/item-stars', 'POST', {'schemaVersion': 1, 'key': star['key'], 'note': 'task\nwith detail'})
        original = self.store.get(star['key'])[0]
        body = self.store.body(star['key'])
        with patch.object(self.store, '_publish', wraps=self.store._publish) as publish:
            code, reply = self.request('/api/item-stars', 'POST', {'schemaVersion': 1, 'key': star['key'], 'starred': False, 'note': ''})
        self.assertEqual((code, reply['entry'], reply['stars'], reply['retainedNotes'], reply['retainedNoted']), (200, None, {}, {}, {}))
        self.assertEqual(publish.call_count, 1)
        self.assertEqual(self.store.get(star['key']), ({k: v for k, v in original.items() if k not in ('note', 'noted')}, 'retained'))
        self.assertEqual(self.store.body(star['key']), body)
        self.assertEqual(self.reads, [('opencode', 0)])  # no recapture or per-entry lookup
        self.request('/api/item-stars', 'POST', {'schemaVersion': 1, 'key': star['key'], 'note': 'retained task'})
        self.assertEqual(self.request('/api/item-stars', 'POST', {'schemaVersion': 1, 'key': star['key'], 'starred': False, 'note': ''})[0], 200)
        self.assertEqual(self.store.retained_notes(), {})

    def test_combined_route_failure_or_invalid_note_never_partially_unstars(self):
        star = self.star_of('Please check the build')
        self.request('/api/item-stars', 'POST', {'schemaVersion': 1, **star, 'starred': True})
        self.store.note(star['key'], 'keep it')
        before = self.store.index_path.read_bytes()
        for note in ('not empty', None, False):
            self.assertEqual(self.request('/api/item-stars', 'POST', {'schemaVersion': 1, 'key': star['key'], 'starred': False, 'note': note})[0], 400)
        with patch.object(self.store, '_publish', side_effect=OSError('fixture write failure')):
            code, reply = self.request('/api/item-stars', 'POST', {'schemaVersion': 1, 'key': star['key'], 'starred': False, 'note': ''})
        self.assertEqual((code, reply['status']), (502, 'read-failure'))
        self.assertEqual(self.store.index_path.read_bytes(), before)
        self.assertEqual(self.store.all()[star['key']]['note'], 'keep it')

    def test_refusals_keep_the_store_untouched(self):
        star = self.star_of('Please check the build')
        # A star with no ref restores only: a key never saved is 404, and nothing is read or written.
        cases = [('/api/item-stars', 'POST', {'schemaVersion': 1, 'key': star['key'], 'starred': True}, 404),
                 ('/api/item-stars', 'POST', {'schemaVersion': 2, **star, 'starred': True}, 400),
                 ('/api/item-stars', 'POST', {'schemaVersion': 1, 'key': 'session:' + OC, 'ref': star['ref'], 'starred': True}, 400),
                 ('/api/item-stars?x=1', 'GET', None, 400), ('/api/item-stars?key=nope', 'GET', None, 400),
                 ('/api/item-stars?key=' + star['key'], 'GET', None, 404),
                 ('/api/item-stars/resolve', 'POST', {'schemaVersion': 1}, 405), ('/api/item-stars', 'DELETE', None, 405)]
        for path, method, body, expected in cases:
            self.assertEqual(self.request(path, method, body)[0], expected, (path, method, body))
        self.assertEqual(self.request('/api/item-stars', 'POST', {'schemaVersion': 1, **star, 'starred': True}, 'text/plain')[0], 403)
        self.assertEqual(self.request('/api/item-stars', 'OPTIONS')[0], 403)
        gone = {'key': 'item:' + OC + '@msg_rewritten', 'ref': star['ref']}
        code, reply = self.request('/api/item-stars', 'POST', {'schemaVersion': 1, **gone, 'starred': True})
        self.assertEqual((code, reply['status']), (409, 'changed'))
        self.assertEqual(self.store.all(), {})
        self.assertFalse(self.store.index_path.exists())

    def test_tool_call_capture_through_the_route(self):
        tool_row = next(r for r in item_keys.stamp_refs(page_of([dict(r, calls=[dict(c) for c in r['calls']]) for r in self.rows]),
                                                       'opencode', [SID])['events'] if r['calls'] and r['calls'][0]['id'] == 'prt_tool1')
        star = tool_row['calls'][0]['star']
        code, reply = self.request('/api/item-stars', 'POST', {'schemaVersion': 1, **star, 'starred': True})
        self.assertEqual((code, reply['entry']['kind'], reply['entry']['tool']), (200, 'call', 'shell'), reply)
        self.assertEqual(self.store.body(star['key'])['output'], 'out')

    # ---- a ☆ on a 📦 History tool row: the whole call from the live copy while one exists, else the labelled preview
    def history_star(self, key):
        """A History page holding one preview-only call under `key`, and the star a History row would send."""
        class Archive:
            def route(self, path, query):
                return {'events': [{'seq': 3, 'kind': 'assistant', 'calls': [{'id': 'prt_tool1', 'name': 'shell', 'status': 'stored',
                                    'previewData': {'schemaVersion': 1, 'text': 'make'}, 'star': {'key': key}}]}], 'fileEpoch': 'h_epoch'}
        self.httpd.history_archive = Archive()
        return {'key': key, 'ref': item_keys.make_ref('history', [item_keys.parse(key)[0]], 3)}

    def oc_call_key(self):
        return next(r for r in build_rows(SID, oc_conversation()) if r['calls'] and r['calls'][0]['id'] == 'prt_tool1')['calls'][0]['star']['key']

    def test_a_call_starred_from_history_saves_the_live_copys_whole_call(self):
        star = self.history_star(self.oc_call_key())
        code, reply = self.request('/api/item-stars', 'POST', {'schemaVersion': 1, **star, 'starred': True})
        self.assertEqual((code, reply['saved'], reply['entry']['availability'], reply['entry']['excerpt']), (200, 'captured', 'full', 'in'), reply)
        saved = self.store.body(star['key'])
        self.assertEqual((saved['input'], saved['output'], saved['name']), ('in', 'out', 'shell'))

    def test_a_call_starred_from_history_with_no_live_copy_keeps_its_labelled_preview(self):
        def gone(**params):
            raise ReaderError(404, 'missing', 'trimmed')
        star = self.history_star(self.oc_call_key())
        self.httpd.opencode_conversation.events = gone
        code, reply = self.request('/api/item-stars', 'POST', {'schemaVersion': 1, **star, 'starred': True})
        self.assertEqual((code, reply['saved'], reply['entry']['availability']), (200, 'captured', 'preview'), reply)
        saved = self.store.body(star['key'])
        self.assertEqual(saved['previewData'], {'schemaVersion': 1, 'text': 'make'})
        self.assertNotIn('input', saved)

    def test_a_call_the_live_copy_no_longer_holds_keeps_its_preview_never_a_neighbour(self):
        star = self.history_star('item:' + OC + '@msg_rewritten/prt_gone')
        code, reply = self.request('/api/item-stars', 'POST', {'schemaVersion': 1, **star, 'starred': True})
        self.assertEqual((code, reply['entry']['availability']), (200, 'preview'), reply)
        self.assertNotIn('output', self.store.body(star['key']))

    def test_a_claude_call_starred_from_history_reads_its_transcript_or_keeps_the_preview(self):
        key = 'item:' + CLAUDE + '/agent-a1b2@msg_native/toolu_target'
        test = self

        class Claude:
            address = ['native_session', 'agent_scope']

            def live_address(self, uuid, agent):
                test.assertEqual((uuid, agent), (UUID, 'a1b2'))
                return self.address

            def events(self, **params):
                test.assertEqual((params['sessionRef'], params['scopeRef']), tuple(self.address))
                return {'events': [{'seq': 7, 'kind': 'assistant', 'calls': [{'callRef': 'call_ref', 'star': {'key': key}}]}],
                        'fileEpoch': 'c_epoch', 'status': 'complete', 'hasMore': False}

            def snapshot(self, callRef, fileEpoch):
                test.assertEqual((callRef, fileEpoch), ('call_ref', 'c_epoch'))
                return {'input': 'whole input', 'output': 'whole output', 'status': 'stored', 'inputFinal': True}

        self.httpd.claude_reader = Claude()
        star = self.history_star(key)
        code, reply = self.request('/api/item-stars', 'POST', {'schemaVersion': 1, **star, 'starred': True})
        self.assertEqual((code, reply['entry']['availability']), (200, 'full'), reply)
        self.assertEqual(self.store.body(key)['output'], 'whole output')
        # A later star of the same conversation's other call, its transcript gone (trimmed): the preview, labelled.
        Claude.address = None
        other = key.replace('toolu_target', 'toolu_other')
        star = self.history_star(other)
        code, reply = self.request('/api/item-stars', 'POST', {'schemaVersion': 1, **star, 'starred': True})
        self.assertEqual((code, reply['entry']['availability']), (200, 'preview'), reply)

    def test_an_interleaved_step_across_the_page_saves_both_parts(self):
        """Scenario A: 98 user rows, then [text, tool, text]. The tool is seq 99; the second text opens the next page."""
        users = [oc_message({'id': 'msg_u%04d' % n, 'type': 'user', 'text': 'user turn %d' % n,
                             'time': {'created': 1000 + n}}) for n in range(98)]
        step = oc_message({'id': 'msg_step', 'type': 'assistant', 'finish': 'tool-calls',
                           'time': {'created': 5000, 'completed': 6000},
                           'content': [{'type': 'text', 'text': 'First part.'},
                                       {'type': 'tool', 'id': 'prt_tool1', 'name': 'shell',
                                        'state': {'status': 'completed', 'input': {'command': 'make'}, 'output': 'ok'}},
                                       {'type': 'text', 'text': 'Second part.'}]})
        later = [oc_message({'id': 'msg_a%04d' % n, 'type': 'user', 'text': 'later %d' % n,
                             'time': {'created': 9000 + n}}) for n in range(40)]
        self.rows[:] = build_rows(SID, users + [step] + later)
        key = 'item:' + OC + '@msg_step'
        self.assertEqual([row['seq'] for row in self.rows if (row.get('star') or {}).get('key') == key], [98, 100])
        self.assertEqual(self.rows[99]['calls'][0]['star']['key'], key + '/prt_tool1')
        self.assertNotIn('star', self.rows[99])

        def reply_whole(tap):
            code, data = self.request('/api/item-stars/note-context?' + urlencode({
                'key': key, 'ref': item_keys.make_ref('opencode', [SID], tap), 'subject': 'whole',
                'historyMode': 'budgeted', 'budgetBytes': '51200'}))
            self.assertEqual(code, 200, data)
            self.assertIn('First part.', data['item'])
            self.assertIn('Second part.', data['item'])
            self.assertNotIn('Second part.', data.get('after') or '')
            self.assertEqual(data['completeness'], 'full')
            self.assertEqual(data['availability'], 'full')
            self.assertEqual(self.store.all(), {})

        reply_whole(100)
        reply_whole(98)

        def captured(tap):
            code, reply = self.request('/api/item-stars', 'POST', {
                'schemaVersion': 1, 'key': key, 'ref': item_keys.make_ref('opencode', [SID], tap), 'starred': True})
            self.assertEqual(code, 200, reply)
            body = self.store.body(key)
            self.assertEqual(body['text'], 'First part.\n\nSecond part.')
            self.assertEqual(body['parts'], 2)
            self.assertEqual(self.store.all()[key]['completeness'], 'full')
            self.assertEqual(self.store.all()[key]['availability'], 'full')

        captured(100)
        fresh = ItemStars(self.root / 'library' / 'item-favorites-b', self.root / 'state' / 'item-favorites-b.lock')
        self.httpd.item_stars = fresh
        self.store = fresh
        captured(98)


class U18ItemKind(unittest.TestCase):
    """U18: one item-favorites kind, strict index reads, hash-exact body recovery.

    These assertions fail on the pre-fix store: KINDS has no item kind, a damaged index
    reads as empty, and a missing or hash-bad body never searches its own preserved copy.
    """

    def setUp(self):
        self.root = Path(tempfile.mkdtemp(prefix='item-u18-'))
        self.addCleanup(shutil.rmtree, self.root, True)
        self.store = ItemStars(self.root / 'library' / 'item-favorites', self.root / 'state' / 'item-favorites.lock',
                                clock=lambda: 1000)
        self.key = 'item:' + OC + '@msg_user1'

    def capture(self, text='exact first evidence'):
        def run():
            return ({'kind': 'message', 'role': 'user', 'excerpt': text[:200], 'availability': 'full', 'session': OC},
                    {'schemaVersion': 1, 'key': self.key, 'kind': 'message', 'text': text})
        return run

    def test_u18_registry_declares_item_favorites(self):
        import marks
        self.assertIn('item-favorites', marks.KINDS)
        self.assertEqual(marks.KINDS['item-favorites'].name, 'item-favorites')

    def test_u18_malformed_index_is_unavailable_not_empty(self):
        self.store.star(self.key, self.capture())
        self.store.index_path.write_text('[1, 2]', encoding='utf-8')
        self.store._stamp = None
        with self.assertRaises(OSError):
            self.store.snapshot()
        self.store.index_path.write_text('{"schemaVersion": 1, "stars": []}', encoding='utf-8')
        self.store._stamp = None
        with self.assertRaises(OSError):
            self.store.snapshot()

    def test_u18_absent_index_snapshot_is_empty(self):
        revision, stars, notes, noted = self.store.snapshot()
        self.assertEqual((stars, notes, noted), ({}, {}, {}))
        self.assertEqual(revision, '0')

    def test_u18_hash_exact_restore_from_the_preserved_copy(self):
        self.store.star(self.key, self.capture('exact words'))
        entry, _ = self.store.get(self.key)
        path = self.store.bodies / entry['body']['file']
        good = path.read_bytes()
        recorded = entry['body']['sha256']
        preserved = path.parent / (path.name + '.unreadable-u18-fixture')
        preserved.write_bytes(good)
        path.write_bytes(b'{"damaged":true}')
        body = self.store.body(self.key)
        self.assertEqual(body['text'], 'exact words')
        self.assertEqual(hashlib.sha256(path.read_bytes()).hexdigest(), recorded)
        aside = [p for p in path.parent.glob(path.name + '.unreadable-*') if p != preserved]
        self.assertTrue(aside, 'the damaged canonical bytes are preserved before restore')
        self.assertEqual(self.store.get(self.key)[0]['body']['sha256'], recorded)

    def test_u18_no_hash_match_stays_unavailable_and_writes_nothing(self):
        self.store.star(self.key, self.capture('keep this hash'))
        entry, _ = self.store.get(self.key)
        path = self.store.bodies / entry['body']['file']
        recorded = entry['body']['sha256']
        index_before = self.store.index_path.read_bytes()
        (path.parent / (path.name + '.unreadable-wrong')).write_bytes(b'{"text":"a newer live copy"}')
        path.write_bytes(b'{"text":"damaged"}')
        with self.assertRaises(CaptureError) as caught:
            self.store.body(self.key)
        self.assertIn('saved copy unavailable', str(caught.exception))
        self.assertEqual(self.store.index_path.read_bytes(), index_before)
        self.assertNotEqual(hashlib.sha256(path.read_bytes()).hexdigest(), recorded)


class Wo1FirstBody(unittest.TestCase):
    """WO-1: a damaged-index ☆ press must not destroy an existing saved body.

    Not a Store subclass: pytest would collect Store's tests again under this name.
    The two cases are split so each fails on its own before the fix. Together they pin
    end-state items 1, 2 and 4. The healthy case is the item-5 guard and passes before the fix.
    """

    FIRST_SHA = '752feef7940869f23bf1713dc8fb7871c2df44d0a32f44c4996788ddd5b9f54a'
    NEWER_SHA = '172cb4b4712da12c2650635394d40bd3fe9460387a97ad74737dea5bc299f5c8'

    def setUp(self):
        self.root = Path(tempfile.mkdtemp(prefix='item-wo1-'))
        self.addCleanup(shutil.rmtree, self.root, True)
        self.clock = iter(range(1000, 2000))
        self.store = ItemStars(self.root / 'library' / 'item-favorites', self.root / 'state' / 'item-favorites.lock',
                               clock=lambda: next(self.clock))
        self.key = 'item:' + OC + '@msg_user1'
        self.captures = 0

    def capture(self, text='whole text'):
        def run():
            self.captures += 1
            return ({'kind': 'message', 'role': 'user', 'excerpt': text[:200], 'availability': 'full', 'session': OC},
                    {'schemaVersion': 1, 'key': self.key, 'kind': 'message', 'text': text})
        return run

    def _fresh(self, name):
        root = self.root / name
        return ItemStars(root / 'library' / 'item-favorites', root / 'state' / 'item-favorites.lock',
                         clock=lambda: next(self.clock))

    def _seed_retained(self, store):
        entry, how = store.star(self.key, self.capture('exact words'))
        self.assertEqual(how, 'captured')
        path = store.bodies / entry['body']['file']
        first = path.read_bytes()
        self.assertEqual(path.name, hashlib.sha256(self.key.encode('utf-8')).hexdigest() + '.json')
        self.assertEqual(len(first), 106)
        self.assertEqual(hashlib.sha256(first).hexdigest(), self.FIRST_SHA)
        self.assertEqual(first, json.dumps(
            {'schemaVersion': 1, 'key': self.key, 'kind': 'message', 'text': 'exact words'},
            ensure_ascii=False, separators=(',', ':')).encode())
        self.assertTrue(store.unstar(self.key))
        self.assertEqual(store.get(self.key)[1], 'retained')
        return path, first, store.index_path.read_bytes()

    def _damage(self, store, retained):
        damaged = retained + b'\n{broken'
        store.index_path.write_bytes(damaged)
        store._stamp = None
        return damaged

    def test_wo1_damaged_index_capture_keeps_and_restores_the_first_body(self):
        store = self._fresh('overwrite')
        path, first, retained = self._seed_retained(store)
        damaged = self._damage(store, retained)
        entry, how = store.star(self.key, self.capture('newer live words'))
        self.assertEqual(how, 'captured')
        self.assertEqual(set(store.all()), {self.key})
        self.assertEqual(entry['body']['sha256'], self.NEWER_SHA)
        self.assertEqual(entry['body']['bytes'], 111)
        copies = list(store.bodies.glob(path.name + '.unreadable-*'))
        self.assertEqual(len(copies), 1)
        self.assertEqual(copies[0].read_bytes(), first)
        self.assertEqual(hashlib.sha256(path.read_bytes()).hexdigest(), self.NEWER_SHA)
        self.assertIn(damaged, [p.read_bytes() for p in store.folder.glob('index.json.unreadable-*')])
        self.assertIn(self.key, json.loads(store.index_path.read_text(encoding='utf-8'))['stars'])
        store.index_path.write_bytes(retained)
        store._stamp = None
        self.assertEqual(store.body(self.key)['text'], 'exact words')
        self.assertEqual(hashlib.sha256(path.read_bytes()).hexdigest(), self.FIRST_SHA)
        self.assertTrue(any(hashlib.sha256(p.read_bytes()).hexdigest() == self.FIRST_SHA
                            for p in store.bodies.glob(path.name + '.unreadable-*')))

    def test_wo1_failed_body_copy_leaves_the_first_body_and_index(self):
        import item_stars
        store = self._fresh('failed-copy')
        path, first, retained = self._seed_retained(store)
        damaged = self._damage(store, retained)
        real = item_stars.mark_files.preserve_unreadable

        def wrapped(target):
            if Path(target).parent == store.bodies:
                raise OSError('body preservation failed')
            return real(target)

        with patch('item_stars.mark_files.preserve_unreadable', wrapped):
            with self.assertRaises(OSError):
                store.star(self.key, self.capture('newer live words'))
        self.assertEqual(path.read_bytes(), first)
        self.assertEqual(len(path.read_bytes()), 106)
        self.assertEqual(hashlib.sha256(path.read_bytes()).hexdigest(), self.FIRST_SHA)
        self.assertEqual(store.index_path.read_bytes(), damaged)
        self.assertEqual(list(store.bodies.glob(path.name + '.unreadable-*')), [])
        # _change still copies the damaged index before the body step. That copy is not a publication.
        self.assertIn(damaged, [p.read_bytes() for p in store.folder.glob('index.json.unreadable-*')])

    def test_wo1_healthy_presses_and_same_bytes_copy_nothing(self):
        entry, how = self.store.star(self.key, self.capture('exact words'))
        self.assertEqual(how, 'captured')
        self.assertEqual(self.captures, 1)
        self.assertEqual(list(self.store.bodies.glob('*.unreadable-*')), [])
        again, how = self.store.star(self.key, self.capture('changed'))
        self.assertEqual((how, again), ('existing', entry))
        self.assertEqual(self.captures, 1)
        self.assertEqual(list(self.store.bodies.glob('*.unreadable-*')), [])
        self.assertTrue(self.store.unstar(self.key))

        def refused():
            raise AssertionError('capture ran on a retained key')

        restored, how = self.store.star(self.key, refused)
        self.assertEqual(how, 'restored')
        self.assertEqual(self.captures, 1)
        self.assertEqual(list(self.store.bodies.glob('*.unreadable-*')), [])
        store = self._fresh('same-bytes')
        path, first, retained = self._seed_retained(store)
        self._damage(store, retained)
        entry, how = store.star(self.key, self.capture('exact words'))
        self.assertEqual(how, 'captured')
        self.assertEqual(path.read_bytes(), first)
        self.assertEqual(hashlib.sha256(path.read_bytes()).hexdigest(), self.FIRST_SHA)
        self.assertEqual(list(store.bodies.glob(path.name + '.unreadable-*')), [])


# Regression: this test fails if the GET replaces or republishes the index or body from the live copy,
# if the extra loses its label or merges into the saved copy, if the unavailable status disappears,
# or if any recovery GET writes a star or note.
_CV188_SESSION = 'opencode:ses_cv188live'
_CV188_DAMAGED = 'item:' + _CV188_SESSION + '@msg_damaged'
_CV188_HEALTHY = 'item:' + _CV188_SESSION + '@msg_healthy'
_CV188_FIRST = 'exact words'
_CV188_NEWER = 'newer live words'
_CV188_SAVED = 'healthy saved words'
_CV188_NOTE = 'kept note'
_CV188_CLIENT = r"""
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const origin = process.env.CV188_ORIGIN;
const damaged = process.env.CV188_DAMAGED;
const healthy = process.env.CV188_HEALTHY;
const newer = process.env.CV188_NEWER;
const savedWords = process.env.CV188_SAVED;
const staticDir = process.env.CV188_STATIC;
const realFetch = globalThis.fetch;
const seen = {reply: [], note: [], copy: []};
const gets = [];
function node(tag, doc) {
  const attrs = {}, classes = new Set(), children = [];
  const detach = x => {
    if (x.parentElement) { const siblings = x.parentElement.children; siblings.splice(siblings.indexOf(x), 1); }
    x.parentElement = null;
    x.isConnected = false;
  };
  const self = {tagName: tag, style: {}, dataset: {}, hidden: false, textContent: '', title: '', type: '', className: '', id: '',
    isConnected: true, children, ownerDocument: doc, parentElement: null, attrs, clicks: [],
    get parentNode() { return self.parentElement; },
    get firstChild() { return children[0] ?? null; },
    get lastChild() { return children.at(-1) ?? null; },
    get nextSibling() { const siblings = self.parentNode?.children; return siblings?.[siblings.indexOf(self) + 1] ?? null; },
    setAttribute(k, v) { attrs[k] = String(v); }, getAttribute(k) { return attrs[k]; }, removeAttribute(k) { delete attrs[k]; },
    insertBefore(x, ref) {
      if (ref != null && !children.includes(ref)) throw new Error('Reference is not a child');
      if (x === ref) return x;
      for (const child of x.tagName === '#fragment' ? [...x.children] : [x]) {
        detach(child);
        children.splice(ref == null ? children.length : children.indexOf(ref), 0, child);
        child.parentElement = self;
        child.isConnected = self.tagName !== '#fragment' && self.isConnected;
      }
      return x;
    },
    append(...xs) { for (const x of xs) if (x) self.insertBefore(x, null); },
    prepend(...xs) { const ref = self.firstChild; for (const x of xs) if (x) self.insertBefore(x, ref); },
    replaceChildren(...xs) {
      while (children.length) detach(children.at(-1));
      self.append(...xs);
    },
    replaceWith(x) { const parent = self.parentNode; if (parent && x !== self) { parent.insertBefore(x, self); detach(self); } },
    remove() { detach(self); },
    addEventListener(type, fn) { if (type === 'click') self.clicks.push(fn); }, removeEventListener() {},
    querySelector(sel) { return self.querySelectorAll(sel)[0] || null; },
    querySelectorAll(sel) {
      const cls = String(sel).replace(/^\./, '').split('.')[0].split('[')[0];
      const out = [];
      const walk = n => { if (n !== self && String(n.className || '').split(/\s+/).includes(cls)) out.push(n); for (const c of n.children || []) walk(c); };
      walk(self); return out;
    },
    closest(sel) {
      const cls = String(sel).replace(/^\./, '').split('.')[0];
      let n = self;
      while (n) { if (String(n.className || '').split(/\s+/).includes(cls)) return n; n = n.parentElement; }
      return null;
    },
    contains(other) { let n = other; while (n) { if (n === self) return true; n = n.parentElement; } return false; },
    matches() { return false; },
    getClientRects() { return [1]; },
    getBoundingClientRect() { return {top: 0, bottom: 20, left: 0, right: 20, width: 20, height: 20}; },
    focus() {}, showPopover() {}, hidePopover() {}, cloneNode() { return node(tag, doc); },
    classList: {add: c => classes.add(c), remove: c => classes.delete(c), contains: c => classes.has(c),
      toggle(c, on) { if (on === undefined ? !classes.has(c) : on) classes.add(c); else classes.delete(c); }}};
  Object.defineProperty(self, 'clientHeight', {value: 400});
  Object.defineProperty(self, 'clientWidth', {value: 400});
  Object.defineProperty(self, 'scrollHeight', {value: 400, writable: true});
  self.scrollTop = 0; self.scrollLeft = 0;
  return self;
}
function fragment(doc) { return Object.assign(node('#fragment', doc), {tagName: '#fragment'}); }
const doc = node('document', null);
doc.ownerDocument = doc; doc.visibilityState = 'visible'; doc.body = node('body', doc); doc.documentElement = node('html', doc);
doc.createElement = tag => tag === '#fragment' ? fragment(doc) : node(tag, doc);
doc.createTextNode = t => ({textContent: t, ownerDocument: doc});
doc.createDocumentFragment = () => fragment(doc);
doc.addEventListener = () => {}; doc.removeEventListener = () => {};
doc.querySelector = () => null; doc.querySelectorAll = () => []; doc.getSelection = () => null;
const context = {
  console, setTimeout, clearTimeout, Promise, URL, URLSearchParams, JSON, Map, Set, WeakMap, WeakSet, Object, Array,
  Number, String, Boolean, Math, Date, Error, TypeError, RegExp, Symbol, queueMicrotask, TextEncoder, TextDecoder,
  requestAnimationFrame: fn => setTimeout(fn, 0), cancelAnimationFrame: clearTimeout,
  performance: {now: () => 0}, navigator: {clipboard: {writeText: async text => { seen.copy.push(text); }}},
  crypto: globalThis.crypto, localStorage: {getItem: () => null, setItem() {}, removeItem() {}},
  document: doc, setInterval() { return 1; }, clearInterval() {}, addEventListener() {}, removeEventListener() {},
  fetch: async (url, init = {}) => {
    const target = new URL(url, origin);
    const response = await realFetch(target, {method: init.method, headers: init.headers, body: init.body});
    const text = await response.text();
    let data = null; try { data = text ? JSON.parse(text) : null; } catch (_) { data = {raw: text}; }
    gets.push({url: target.pathname + target.search, status: response.status, data});
    return {ok: response.ok, status: response.status, text: async () => text};
  },
};
context.globalThis = context; context.window = context; context.parent = context; doc.defaultView = context;
context.opcReply = {open(spec) { seen.reply.push(spec && spec.text); return true; }, waiting() { return false; }};
context.opcNoteEditor = {open(spec) { seen.note.push(spec && spec.message && spec.message.text); return true; }};
vm.createContext(context);
for (const name of ['marks.js', 'item-stars.js']) {
  vm.runInContext(fs.readFileSync(path.join(staticDir, name), 'utf8'), context, {filename: name});
}
function fire(el) { for (const fn of el && el.clicks || []) fn({preventDefault() {}, stopPropagation() {}, detail: 1}); }
function walk(root, hit) {
  const out = [];
  const step = n => { if (hit(n)) out.push(n); for (const c of n.children || []) step(c); };
  step(root); return out;
}
const settle = () => new Promise(resolve => setTimeout(resolve, 30));
(async () => {
  const stars = context.opcItemStars;
  await stars.ready;
  const host = doc.createElement('div');
  if (stars.openList({host, scope: 'all'}) !== true) throw new Error('list did not mount');
  await settle();
  const row = key => walk(host, n => n.dataset && n.dataset.key === key)[0];
  async function open(key) {
    const head = row(key) && row(key).querySelector('.opc-stars-head');
    if (!head) throw new Error('no row for ' + key);
    fire(head);
    for (let i = 0; i < 40; i++) {
      const notes = walk(row(key) || host, n => String(n.className || '').split(/\s+/).includes('opc-stars-saved-note'));
      const reader = walk(row(key) || host, n => String(n.className || '').split(/\s+/).includes('opc-stars-reader'));
      if (notes.some(n => String(n.textContent).includes('saved copy unavailable')) || reader.some(n => n.textContent)) return;
      await settle();
    }
    throw new Error('entry did not paint: ' + key);
  }
  await open(damaged);
  const damagedRow = row(damaged);
  const noteNodes = walk(damagedRow, n => String(n.className || '').split(/\s+/).includes('opc-stars-saved-note'));
  const notes = noteNodes.map(n => n.textContent);
  const excerpt = walk(damagedRow, n => String(n.className || '').split(/\s+/).includes('opc-stars-excerpt')).map(n => n.textContent);
  fire(walk(damagedRow, n => String(n.className || '').split(/\s+/).includes('opc-stars-note-edit'))[0]);
  fire(walk(damagedRow, n => String(n.className || '').split(/\s+/).includes('opc-stars-reply'))[0]);
  fire(walk(damagedRow, n => String(n.className || '').split(/\s+/).includes('opc-stars-copy'))[0]);
  await settle();
  fire(row(healthy) && row(healthy).querySelector('.opc-stars-head'));
  for (let i = 0; i < 40 && !walk(row(healthy) || host, n => String(n.className || '').split(/\s+/).includes('opc-stars-reader')).length; i++) await settle();
  const healthyReader = walk(row(healthy) || host, n => String(n.className || '').split(/\s+/).includes('opc-stars-reader')).map(n => n.textContent);
  const healthyNotes = walk(row(healthy) || host, n => String(n.className || '').split(/\s+/).includes('opc-stars-saved-note')).map(n => n.textContent);
  const result = {notes, distinct: noteNodes.length >= 2 && noteNodes[0] !== noteNodes[1], excerpt, reply: seen.reply, note: seen.note, copy: seen.copy, healthyReader, healthyNotes,
    gets: gets.filter(row => row.url.startsWith('/api/item-stars'))};
  process.stdout.write('CV188_RESULT ' + JSON.stringify(result) + '\n');
})().catch(error => { console.error(error && error.stack || error); process.exit(1); });
"""


def _cv188_capture(key, text):
    def run():
        return ({'kind': 'message', 'role': 'user', 'excerpt': text[:200], 'availability': 'full',
                 'session': _CV188_SESSION},
                {'schemaVersion': 1, 'key': key, 'kind': 'message', 'text': text})
    return run


def _cv188_fingerprint(store, key):
    entry, state = store.get(key)
    return {'entry': entry, 'state': state, 'index': store.index_path.read_bytes(),
            'listing': sorted(os.listdir(store.bodies))}


@pytest.mark.parametrize(
    'name',
    ['unavailable first evidence with labelled newer extra'],
    ids=['unavailable first evidence with labelled newer extra'],
)
def test_cv188_real_endpoint_and_client(name):
    """Real Handler keyed GET of missing first evidence, labelled live extra, into real loadBody/listItem.

    A store-method call or a mocked route does not discharge CV-188. The node half loads the real
    static/item-stars.js and opens the entry against this same Handler.
    """
    assert name == 'unavailable first evidence with labelled newer extra'
    assert _CV188_NEWER != _CV188_FIRST
    scratch = Path('/tmp/opencode/u18-owed-tests-210')
    scratch.mkdir(parents=True, exist_ok=True)
    root = Path(tempfile.mkdtemp(prefix='cv188-', dir=scratch))
    config = root / 'history.json'
    config.write_text(json.dumps({name: str(root / value) for name, value in (
        ('library_dir', 'library'), ('lock_dir', 'locks'),
        ('archive_path', 'archive.sqlite3'), ('export_dir', 'exports'))}), encoding='utf-8')
    store = ItemStars(root / 'library' / 'item-favorites', root / 'locks' / 'items.lock', clock=lambda: 50)
    store.star(_CV188_DAMAGED, _cv188_capture(_CV188_DAMAGED, _CV188_FIRST))
    store.star(_CV188_HEALTHY, _cv188_capture(_CV188_HEALTHY, _CV188_SAVED))
    store.save_note(_CV188_DAMAGED, {'text': _CV188_NOTE, 'base': '', 'operationId': 'seed-note', 'retry': False})
    entry, state = store.get(_CV188_DAMAGED)
    assert state == 'active' and entry.get('note') == _CV188_NOTE
    meta = entry['body']
    canonical = store.bodies / meta['file']
    recorded = meta['sha256']
    assert hashlib.sha256(canonical.read_bytes()).hexdigest() == recorded
    wrong = canonical.parent / (canonical.name + '.unreadable-not-the-hash')
    wrong.write_bytes(b'{"text":"not the indexed bytes"}')
    assert hashlib.sha256(wrong.read_bytes()).hexdigest() != recorded
    canonical.unlink()
    assert not canonical.exists()
    assert not any(hashlib.sha256((store.bodies / candidate).read_bytes()).hexdigest() == recorded
                   for candidate in os.listdir(store.bodies) if candidate.startswith(meta['file'] + '.unreadable-'))
    before = _cv188_fingerprint(store, _CV188_DAMAGED)
    calls = []
    live = {'schemaVersion': 1, 'backend': 'opencode', 'source': 'opencode', 'fileEpoch': 'cv188-live',
            'hasMore': False, 'rowsAhead': 0, 'events': [
                {'kind': 'user', 'uuid': 'row-damaged', 'seq': 0, 'status': 'stored', 'partial': False,
                 'text': _CV188_NEWER, 'time': 100, 'messageId': 'msg_damaged', 'calls': [],
                 'star': {'key': _CV188_DAMAGED}},
                {'kind': 'user', 'uuid': 'row-other', 'seq': 1, 'status': 'stored', 'partial': False,
                 'text': 'another item, not the subject', 'time': 101, 'messageId': 'msg_other', 'calls': [],
                 'star': {'key': 'item:' + _CV188_SESSION + '@msg_other'}}]}
    assert live['events'][0]['text'] != _CV188_FIRST

    class LiveHandler(server.Handler):
        def _item_read_page(self, backend, address, start=None, *, cursor=None, file_epoch=None):
            calls.append((backend, list(address), start, cursor))
            return live

    httpd = ThreadingHTTPServer(('127.0.0.1', 0), LiveHandler)
    httpd.item_stars = store
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    try:
        port = httpd.server_address[1]

        def request(path):
            conn = http.client.HTTPConnection('127.0.0.1', port, timeout=15)
            conn.request('GET', path)
            response = conn.getresponse()
            raw = response.read()
            conn.close()
            return response.status, json.loads(raw)

        status, payload = request('/api/item-stars?' + urlencode({'key': _CV188_DAMAGED}))
        assert calls, 'the injected live reader was not called'
        assert calls[0][0] == 'opencode' and calls[0][1] == ['ses_cv188live']
        assert status == 502, payload
        assert 'saved copy unavailable' in payload.get('error', '')
        assert payload.get('liveCopy', {}).get('label') == 'Live copy, not the saved one'
        assert payload['liveCopy']['text'] == _CV188_NEWER
        assert payload['liveCopy']['text'] != _CV188_FIRST
        after_get = _cv188_fingerprint(store, _CV188_DAMAGED)
        assert after_get == before
        assert after_get['entry']['body']['file'] == meta['file']
        assert after_get['entry']['body']['sha256'] == recorded
        assert after_get['entry']['body']['bytes'] == meta['bytes']
        assert after_get['entry'].get('note') == _CV188_NOTE
        called = len(calls)
        healthy_status, healthy = request('/api/item-stars?' + urlencode({'key': _CV188_HEALTHY}))
        assert healthy_status == 200, healthy
        assert healthy.get('body', {}).get('text') == _CV188_SAVED
        assert 'liveCopy' not in healthy
        assert len(calls) == called, 'a healthy body must not ask the live reader'
        node = shutil.which('node') or '/home/daniel347x/.local/bin/node'
        process = subprocess.run(
            [node, '-'], input=_CV188_CLIENT, text=True, capture_output=True, timeout=30,
            env={**os.environ, 'CV188_ORIGIN': f'http://127.0.0.1:{port}', 'CV188_DAMAGED': _CV188_DAMAGED,
                 'CV188_HEALTHY': _CV188_HEALTHY, 'CV188_NEWER': _CV188_NEWER, 'CV188_SAVED': _CV188_SAVED,
                 'CV188_STATIC': str(Path(__file__).resolve().parents[1] / 'static')})
        assert process.returncode == 0, process.stderr + process.stdout
        line = next(row for row in process.stdout.splitlines() if row.startswith('CV188_RESULT '))
        ui = json.loads(line.removeprefix('CV188_RESULT '))
        damaged_get = next((row for row in ui['gets'] if 'msg_damaged' in row['url'] and 'versions' not in row['url']), None)
        assert damaged_get, ui
        assert damaged_get['status'] == 502
        assert damaged_get['data']['liveCopy']['text'] == _CV188_NEWER
        assert ui['distinct'] is True and len(ui['notes']) >= 2
        assert 'saved copy unavailable' in ui['notes'][0]
        assert _CV188_NEWER not in ui['notes'][0]
        assert ui['notes'][1] == 'Live copy, not the saved one — ' + _CV188_NEWER
        assert ui['excerpt'] == [_CV188_FIRST]
        assert ui['reply'] == ['']
        assert ui['note'] == ['']
        assert all(_CV188_NEWER not in text for text in ui['copy'])
        assert ui['healthyReader'] == [_CV188_SAVED]
        assert not any('Live copy, not the saved one' in text for text in ui['healthyNotes'])
        assert _cv188_fingerprint(store, _CV188_DAMAGED) == before
    finally:
        httpd.shutdown()
        httpd.server_close()
        thread.join(5)
        shutil.rmtree(root, ignore_errors=True)


if __name__ == '__main__':
    unittest.main()
