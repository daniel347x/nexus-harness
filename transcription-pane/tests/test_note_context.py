"""A starred item's note context (note_context.py, GET /api/item-stars/note-context) for the Edit Note window's Refine.

Scratch folders and fake readers only (a scratch settings file for the server's import, an injected ItemStars), as in
test_item_stars.py: the real Manager Library, the real stores and every live reader are never touched.
"""
import scratch_settings  # noqa: F401
import http.client
import json
import os
from pathlib import Path
import shutil
import sys
import tempfile
import threading
import unittest
from http.server import ThreadingHTTPServer
from urllib.parse import urlencode

_SCRATCH = tempfile.mkdtemp(prefix='note-context-')
_PREVIOUS_CONFIG = os.environ.get('OC_SESSION_HISTORY_CONFIG')
_CONFIG = Path(_SCRATCH) / 'history.json'
_CONFIG.write_text(json.dumps({'library_dir': str(Path(_SCRATCH) / 'library'), 'lock_dir': str(Path(_SCRATCH) / 'locks'),
                               'archive_path': str(Path(_SCRATCH) / 'archive.sqlite3'),
                               'export_dir': str(Path(_SCRATCH) / 'exports')}), encoding='utf-8')
os.environ['OC_SESSION_HISTORY_CONFIG'] = str(_CONFIG)
try:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    sys.path.insert(0, str(Path(__file__).resolve().parents[2] / 'scripts'))
    import server  # noqa: E402
    import note_context  # noqa: E402
    from item_stars import ItemStars  # noqa: E402
    from claude_reader import ReaderError  # noqa: E402
finally:
    if _PREVIOUS_CONFIG is None:
        os.environ.pop('OC_SESSION_HISTORY_CONFIG', None)
    else:
        os.environ['OC_SESSION_HISTORY_CONFIG'] = _PREVIOUS_CONFIG


def tearDownModule():
    shutil.rmtree(_SCRATCH, ignore_errors=True)


SID = 'ses_notectx12345'
OC = 'opencode:' + SID
KB = 1024


class Elision(unittest.TestCase):
    def test_whole_up_to_the_limit_then_head_and_tail_with_one_marked_line(self):
        self.assertEqual(note_context.elide_middle('short', note_context.INPUT), ('short', False))
        exact = 'x' * (8 * KB)
        self.assertEqual(note_context.elide_middle(exact, note_context.INPUT), (exact, False))
        text = 'H' * (6 * KB) + 'M' * (30 * KB) + 'T' * (2 * KB)
        cut, was_cut = note_context.elide_middle(text, note_context.INPUT)
        self.assertTrue(was_cut)
        head, marker, tail = cut.split('\n')
        self.assertEqual((head, tail, marker), ('H' * 6 * KB, 'T' * 2 * KB, '[… 30 KB omitted from the middle …]'))

    def test_never_splits_a_character_and_counts_bytes_not_characters(self):
        text = 'é' * (20 * KB)  # two bytes each: 40 KiB, over the 16 KiB output limit
        cut, was_cut = note_context.elide_middle(text, note_context.OUTPUT)
        self.assertTrue(was_cut)
        head, marker, tail = cut.split('\n')
        self.assertEqual((len(head.encode()), len(tail.encode())), (10 * KB, 6 * KB))
        self.assertNotIn('�', cut)
        self.assertIn('24 KB omitted', marker)
        odd = 'a' + '€' * (12 * KB)  # three bytes each: a cut falls inside a character, which is dropped, never mangled
        cut, _ = note_context.elide_middle(odd, note_context.MESSAGE)
        head, _, tail = cut.split('\n')
        self.assertLessEqual(len(head.encode()), 20 * KB)
        self.assertNotIn('�', head + tail)

    def test_a_message_and_a_call_as_the_refine_agent_reads_them(self):
        small, cut = note_context.item_text({'availability': 'full', 'label': {'role': 'Quick worker'}},
                                            {'kind': 'message', 'role': 'assistant', 'text': 'Done.'})
        self.assertEqual((small, cut), ('A message from the assistant (Quick worker):\nDone.', False))
        big, cut = note_context.item_text({}, {'kind': 'message', 'role': 'user', 'text': 'u' * (33 * KB)})
        self.assertTrue(cut)
        self.assertTrue(big.startswith('A message from the user:\n' + 'u' * (20 * KB) + '\n[… 5 KB omitted'))
        self.assertEqual(note_context.item_text({}, {'kind': 'message', 'role': 'user', 'text': 'u' * (32 * KB)})[1], False)
        preview = {'kind': 'object', 'entries': [['command', {'kind': 'string', 'head': 'git status\nmore', 'characters': 15}],
                                                 ['timeout', {'kind': 'number', 'lexeme': '600'}], ['nested', {'kind': 'object'}]]}
        call, cut = note_context.item_text({'availability': 'full'}, {'kind': 'call', 'name': 'Bash', 'status': 'completed',
                                                                      'previewData': preview, 'input': 'i' * (9 * KB), 'output': 'ok'})
        lines = call.split('\n')
        self.assertEqual(lines[:2], ['A tool call: Bash · completed', 'Summary: command: git status … · timeout: 600'])
        self.assertEqual((lines[3], lines[4], lines[5]), ('Input:', 'i' * (6 * KB), '[… 1 KB omitted from the middle …]'))
        self.assertEqual(lines[-2:], ['Output:', 'ok'])
        self.assertTrue(cut)
        kept, _ = note_context.item_text({'availability': 'preview', 'tool': 'shell'}, {'kind': 'call', 'previewData': preview})
        self.assertIn('(only its one-line preview was kept (archived), so its input and output are not here)', kept)
        self.assertNotIn('Input:', kept)


class Route(unittest.TestCase):
    """The route over a fake OpenCode conversation (live) and a fake 📦 History copy."""

    def setUp(self):
        self.root = Path(tempfile.mkdtemp(prefix='note-context-route-'))
        self.addCleanup(shutil.rmtree, self.root, True)
        self.store = ItemStars(self.root / 'library' / 'item-favorites', self.root / 'state' / 'item-favorites.lock')
        self.rows, self.history_rows, self.reads, test = [], None, [], self

        def page(rows, start, cursor, backend):
            begin = int(cursor) if cursor else start or 0
            chosen = [dict(r) for r in rows if r['seq'] >= begin][:100]
            more = bool(chosen) and chosen[-1]['seq'] < rows[-1]['seq']
            test.reads.append((backend, begin))
            return {'events': chosen, 'fileEpoch': 'e', 'hasMore': more, 'nextCursor': str(chosen[-1]['seq'] + 1) if more else None}

        class OpenCode:
            def events(self, *, id, fromSeq=None, fileEpoch=None, cursor=None):
                if test.rows is None:
                    raise ReaderError(404, 'missing', 'conversation removed')
                test.assertEqual(id, SID)
                return page(test.rows, fromSeq, cursor, 'opencode')

        class Archive:
            def route(self, path, query):
                if test.history_rows is None:
                    raise ReaderError(404, 'missing', 'not archived')
                from urllib.parse import parse_qs
                q = {k: v[0] for k, v in parse_qs(query).items()}
                test.assertEqual(q['key'], OC)
                return page(test.history_rows, int(q.get('fromSeq') or 0), q.get('cursor'), 'history')

        self.httpd = ThreadingHTTPServer(('127.0.0.1', 0), server.Handler)
        self.httpd.item_stars, self.httpd.opencode_conversation, self.httpd.history_archive = self.store, OpenCode(), Archive()
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()
        self.addCleanup(self.httpd.server_close)
        self.addCleanup(self.httpd.shutdown)

    def request(self, query, method='GET'):
        connection = http.client.HTTPConnection('127.0.0.1', self.httpd.server_address[1], timeout=10)
        connection.request(method, '/api/item-stars/note-context?' + (query if isinstance(query, str) else urlencode(query)))
        response = connection.getresponse()
        data = response.read()
        connection.close()
        return response.status, json.loads(data) if data else None

    def conversation(self, total, at, turn_bytes=100, call=False):
        """`total` rows alternating user/assistant prose (`turn_bytes` each), the item at `at` (a message, or a call row)."""
        key = 'item:' + OC + '@msg_' + str(at) + ('/prt_call' if call else '')
        self.rows = []
        for n in range(total):
            row = {'seq': n, 'kind': 'user' if n % 2 == 0 else 'assistant', 'text': (str(n) + ':').ljust(turn_bytes, 'w'),
                   'uuid': 'msg_' + str(n), 'calls': []}
            if n == at:
                if call:
                    row.update(kind='assistant', text='', calls=[{'id': 'prt_call', 'name': 'bash', 'star': {'key': key}}])
                else:
                    row['star'] = {'key': key}
            self.rows.append(row)
        return key

    def star(self, key, body, seq=None, backend='opencode', **fields):
        self.store.star(key, lambda: ({'session': OC, 'kind': body['kind'], 'backend': backend, 'seq': seq,
                                       'availability': 'full', **fields}, {'schemaVersion': 1, 'key': key, **body}))

    def test_the_item_its_history_before_and_a_little_after_in_reading_order(self):
        key = self.conversation(40, 20)
        self.star(key, {'kind': 'message', 'role': 'assistant', 'text': 'the noted reply'}, seq=20)
        code, data = self.request({'key': key, 'historyMode': 'whole', 'budgetBytes': 51200})
        self.assertEqual(code, 200, data)
        self.assertEqual(data['item'], 'A message from the assistant:\nthe noted reply')
        blocks = data['history'].split('\n\n---\n\n')
        self.assertEqual((len(blocks), blocks[0][:10], blocks[-1][:12]), (20, '[USER]\n0:w', '[ASSISTANT]\n'))
        self.assertTrue(blocks[-1].startswith('[ASSISTANT]\n19:'))
        self.assertEqual((data['historyTurns'], data['users'], data['conversation']), (20, 10, {'backend': 'opencode', 'seq': 20}))
        self.assertEqual(data['historyBoundaries'][-1]['end'], len(data['history']))  # UTF-16 units of ASCII text
        self.assertTrue(data['after'].startswith('[ASSISTANT]\n21:'), data['after'][:40])
        self.assertLessEqual(data['afterBytes'], 51200 // 5)
        self.assertFalse('\n20:' in data['history'] + data['after'], 'the item is only in its own block')  # the item itself is only in its own block
        self.assertIsNone(data['unavailable'])
        self.assertEqual(self.reads[0], ('opencode', 0))  # the saved position, checked: 20 - 50 → 0

    def test_budgeted_history_is_80_percent_newest_first_and_after_is_20_percent_at_most_10_KiB(self):
        key = self.conversation(400, 300, turn_bytes=1000)
        self.star(key, {'kind': 'message', 'role': 'user', 'text': 'noted'}, seq=300)
        code, data = self.request({'key': key, 'historyMode': 'budgeted', 'budgetBytes': 20 * KB})
        self.assertEqual(code, 200, data)
        self.assertLessEqual(data['historyBytes'], int(20 * KB * 0.8))
        self.assertGreater(data['historyBytes'], int(20 * KB * 0.8) - 1100)
        self.assertTrue(data['history'].split('\n\n---\n\n')[-1].startswith('[ASSISTANT]\n299:'))
        self.assertIn('…', data['history'].split('\n\n---\n\n')[0])  # the oldest partial turn keeps its tail
        self.assertLessEqual(data['afterBytes'], 4 * KB)
        self.assertTrue(data['after'].startswith('[ASSISTANT]\n301:') and data['after'].endswith('…'))
        code, data = self.request({'key': key, 'historyMode': 'budgeted', 'budgetBytes': 400 * KB})
        self.assertEqual((data['afterBytes'] <= 10 * KB, data['afterBytes'] > 9 * KB), (True, True))
        self.assertTrue(data['history'].startswith('[USER]\n0:'))  # 300 KB: the whole history fits in 320 KiB

    def test_a_tool_call_its_input_and_output_cut_server_side(self):
        key = self.conversation(30, 12, call=True)
        self.star(key, {'kind': 'call', 'name': 'bash', 'status': 'completed', 'input': 'I' * (20 * KB), 'output': 'O' * (40 * KB)},
                  seq=99)  # a stale position: the key is found by scanning
        code, data = self.request({'key': key})
        self.assertEqual(code, 200, data)
        self.assertEqual((data['kind'], data['itemCut'], data['conversation']['seq']), ('call', True, 12))
        self.assertLess(data['itemBytes'], 25 * KB)
        self.assertTrue('\n[… 12 KB omitted from the middle …]\n' in data['item'], 'input cut 6 + 2 of 20 KiB')
        self.assertTrue('\n[… 24 KB omitted from the middle …]\n' in data['item'], 'output cut 10 + 6 of 40 KiB')
        self.assertTrue(data['history'].split('\n\n---\n\n')[-1].startswith('[ASSISTANT]\n11:'))
        self.assertTrue(data['after'].startswith('[ASSISTANT]\n13:'))

    def test_history_copy_when_the_live_conversation_is_gone_and_the_item_alone_when_neither_reads(self):
        key = self.conversation(30, 10)
        self.star(key, {'kind': 'message', 'role': 'user', 'text': 'kept'}, seq=10)
        self.history_rows, self.rows = [dict(r, seq=r['seq'] + 5) for r in self.rows], None
        code, data = self.request({'key': key})
        self.assertEqual((code, data['conversation'], data['history'].count('[USER]')), (200, {'backend': 'history', 'seq': 15}, 5))
        self.history_rows = None
        code, data = self.request({'key': key})
        self.assertEqual((code, data['item'], data['history'], data['after'], data['conversation']),
                         (200, 'A message from the user:\nkept', '', '', None))
        self.assertIn('conversation removed', data['unavailable'])
        self.assertIn('not archived', data['unavailable'])

    def test_refusals(self):
        key = self.conversation(5, 2)
        self.star(key, {'kind': 'message', 'role': 'user', 'text': 'x'}, seq=2)
        for query, expected in ((urlencode({'key': 'item:' + OC + '@msg_never'}), 404), ('', 400), ('key=nope', 400),
                                (urlencode({'key': key, 'historyMode': 'all'}), 400), (urlencode({'key': key, 'budgetBytes': 1024}), 400),
                                (urlencode({'key': key, 'budgetBytes': 500 * KB}), 400), (urlencode({'key': key, 'x': 1}), 400)):
            with self.subTest(query=query):
                self.assertEqual(self.request(query)[0], expected)
        self.assertEqual(self.request(urlencode({'key': key}), 'POST')[0], 405)
        self.assertEqual(self.request(urlencode({'key': key}), 'OPTIONS')[0], 403)


if __name__ == '__main__':
    unittest.main()
