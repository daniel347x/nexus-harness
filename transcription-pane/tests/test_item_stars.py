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

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _mark_store_fixture import scenario, seed_rows, sql_rows  # noqa: E402  (sets pane/scripts paths)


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
        folder = Path('/tmp/opencode')
        folder.mkdir(parents=True, exist_ok=True)
        self._folder = tempfile.TemporaryDirectory(dir=str(folder))
        self.addCleanup(self._folder.cleanup)
        patch_ = pytest.MonkeyPatch()
        self.addCleanup(patch_.undo)
        self.path, self.settings = scenario(Path(self._folder.name), patch_)
        self.clock = iter(range(1000, 2000))
        self.store = ItemStars(clock=lambda: next(self.clock))
        self.key = 'item:' + OC + '@msg_user1'
        self.captures = 0

    def capture(self, text='whole text'):
        def run():
            self.captures += 1
            return ({'kind': 'message', 'role': 'user', 'excerpt': text[:200], 'availability': 'full', 'session': OC},
                    {'schemaVersion': 1, 'key': self.key, 'kind': 'message', 'text': text})
        return run

    def test_star_saves_body_read_back_and_is_idempotent(self):
        entry, how = self.store.star(self.key, self.capture('x' * 50000))
        self.assertEqual(how, 'captured')
        self.assertEqual(self.store.body(self.key)['text'], 'x' * 50000)  # whole, never cropped
        again, how = self.store.star(self.key, self.capture('changed'))
        self.assertEqual((how, again), ('existing', entry))
        self.assertEqual(self.captures, 1)
        self.assertEqual(self.store.body(self.key)['text'], 'x' * 50000)  # the first evidence is kept

    def test_failed_capture_writes_nothing_and_notes_need_a_star(self):
        def boom():
            raise CaptureError(409, 'changed', 'gone')
        with self.assertRaises(CaptureError):
            self.store.star(self.key, boom)
        self.assertEqual(self.store.all(), {})
        self.assertFalse(self.store.note(self.key, 'x'))
        self.assertFalse(self.store.note(self.key, 'two\nlines'))  # a key never saved still needs its star first
        self.assertEqual(self.store.all(), {})
        with self.assertRaises(ValueError):
            self.store.star('session:' + OC, self.capture())

    def test_combined_unstar_clears_note_in_one_transaction_and_keeps_exact_evidence(self):
        self.store.star(self.key, self.capture('whole saved evidence'))
        self.store.note(self.key, 'first line\nsecond line')
        original = self.store.get(self.key)[0]
        self.assertTrue(self.store.unstar(self.key, delete_note=True))
        expected = {k: v for k, v in original.items() if k not in ('note', 'noted')}
        self.assertEqual(self.store.get(self.key), (expected, 'retained'))
        self.assertEqual(self.store.all(), {})
        self.assertEqual(self.store.retained_notes(), {})
        self.assertEqual(self.store.retained_noted(), {})
        self.assertEqual(self.store.body(self.key), {'schemaVersion': 1, 'key': self.key, 'kind': 'message',
                                                    'text': 'whole saved evidence'})
        self.assertIn(original['note'], {v['text'] for v in self.store.note_versions(self.key)['versions']})
        self.assertEqual(self.store.star(self.key, self.capture('never recapture')), (expected, 'restored'))
        self.assertEqual(self.captures, 1)

    def test_combined_unstar_also_clears_retained_note_and_is_idempotent(self):
        self.store.star(self.key, self.capture())
        self.store.note(self.key, 'retained task')
        self.store.unstar(self.key)
        self.assertTrue(self.store.unstar(self.key, delete_note=True))
        before = self.store.get(self.key)
        self.assertFalse(self.store.unstar(self.key, delete_note=True))
        self.assertFalse(self.store.unstar('item:' + OC + '@msg_other', delete_note=True))
        self.assertEqual(self.store.get(self.key), before)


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


class Routes(unittest.TestCase):
    def setUp(self):
        folder = Path('/tmp/opencode')
        folder.mkdir(parents=True, exist_ok=True)
        self._folder = tempfile.TemporaryDirectory(dir=str(folder))
        self.addCleanup(self._folder.cleanup)
        patch_ = pytest.MonkeyPatch()
        self.addCleanup(patch_.undo)
        self.root = Path(self._folder.name) / 'artifacts'
        self.root.mkdir()
        store_root = Path(self._folder.name) / 'store'
        store_root.mkdir()
        self.path, self.settings = scenario(store_root, patch_)
        self.store = ItemStars()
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


class U18ItemKind(unittest.TestCase):
    """U18: one item-favorites kind and hash-exact body recovery over the engine store."""

    def setUp(self):
        folder = Path('/tmp/opencode')
        folder.mkdir(parents=True, exist_ok=True)
        self._folder = tempfile.TemporaryDirectory(dir=str(folder))
        self.addCleanup(self._folder.cleanup)
        patch_ = pytest.MonkeyPatch()
        self.addCleanup(patch_.undo)
        self.path, self.settings = scenario(Path(self._folder.name), patch_)
        self.store = ItemStars(clock=lambda: 1000)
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

    def test_u18_absent_store_snapshot_is_empty(self):
        revision, stars, notes, noted = self.store.snapshot()
        self.assertEqual((stars, notes, noted), ({}, {}, {}))
        self.assertEqual(revision, '0.0')  # no stars and no turn notes have moved

    def test_u18_no_hash_match_stays_unavailable_and_writes_nothing(self):
        self.store.star(self.key, self.capture('keep this hash'))
        note_id = SID + '@msg_user1'
        before = self.store.get(self.key)
        seed_rows(self.path, "UPDATE mark_notes SET captured=? WHERE subject_kind='turn' AND subject_id=?",
                  ('{"text":"a newer live copy"}', note_id))  # a capture that no longer matches its recorded hash
        with self.assertRaises(CaptureError) as caught:
            self.store.body(self.key)
        self.assertIn('saved copy unavailable', str(caught.exception))
        self.assertEqual(self.store.get(self.key), before)


if __name__ == '__main__':
    unittest.main()
