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

    def test_a_reply_reads_a_message_whole_however_long_and_only_a_message(self):
        text = 'u' * (100 * KB)
        whole, cut = note_context.item_text({}, {'kind': 'message', 'role': 'user', 'text': text}, whole=True)
        self.assertEqual((whole, cut), ('A message from the user:\n' + text, False))
        call, cut = note_context.item_text({}, {'kind': 'call', 'name': 'bash', 'input': 'i' * (9 * KB)}, whole=True)
        self.assertTrue(cut)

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
        self.indexing, self.asks = set(), 0  # which reads answer as a native transcript still indexing (no rows yet)
        self.validating_left, self.source_progress = 0, None  # N empty validating answers, one constant sourceProgress

        def page(rows, start, cursor, backend):
            begin = int(cursor) if cursor else start or 0
            test.asks += 1
            if test.asks - 1 in test.indexing:
                test.reads.append(('indexing', begin))
                return {'events': [], 'fileEpoch': 'e', 'hasMore': False, 'nextCursor': None, 'status': 'indexing'}
            if test.validating_left:
                test.validating_left -= 1
                test.reads.append(('validating', begin))
                held = {'events': [], 'fileEpoch': 'e', 'hasMore': False, 'nextCursor': None, 'status': 'validating'}
                if test.source_progress is not None:
                    held['sourceProgress'] = test.source_progress  # the same dict every time; not a stop
                return held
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

    def test_a_turn_never_starred_is_read_through_its_ref_and_nothing_is_stored(self):
        import item_keys
        key = self.conversation(40, 20)
        self.assertEqual(self.request({'key': key})[0], 404)  # no star and no ref: as before
        ref = item_keys.make_ref('opencode', [SID], 20)
        code, data = self.request({'key': key, 'ref': ref, 'historyMode': 'whole', 'budgetBytes': 51200})
        self.assertEqual(code, 200, data)
        self.assertTrue(data['item'].startswith('A message from the user:\n20:'), data['item'][:60])
        self.assertTrue(data['history'].startswith('[USER]\n0:'))
        self.assertTrue(data['after'].startswith('[ASSISTANT]\n21:'))
        self.assertEqual(self.store.all(), {})  # a reply needs no star and leaves none
        far = self.conversation(200, 20)  # the ref names a neighbour 170 rows away; the key decides, never that neighbour
        code, data = self.request({'key': far, 'ref': item_keys.make_ref('opencode', [SID], 190),
                                   'historyMode': 'whole', 'budgetBytes': 51200})
        self.assertEqual(code, 200, data)
        self.assertIn('20:', data['item'])
        self.assertNotIn('190:', data['item'])
        self.assertEqual(self.store.all(), {})

    def test_a_reply_gets_the_whole_turn_and_the_note_flow_stays_cut(self):
        import item_keys
        key = self.conversation(40, 20)
        text = 'H' * (24 * KB) + '\nTHE-TOPIC-DAN-NAMED [ap:ABC123]\n' + 'T' * (24 * KB)
        self.rows[20]['text'] = text
        ref = item_keys.make_ref('opencode', [SID], 20)
        for mode in ('whole', 'budgeted'):  # the budget shapes the conversation around the turn, never the turn
            code, data = self.request({'key': key, 'ref': ref, 'subject': 'whole', 'historyMode': mode, 'budgetBytes': 5 * KB})
            self.assertEqual(code, 200, data)
            self.assertEqual((data['item'], data['itemCut']), ('A message from the user:\n' + text, False))
            self.assertEqual(data['itemBytes'], len(data['item'].encode()))
            self.assertTrue(data['history'].startswith('[USER]\n') or '…' in data['history'])
        self.assertEqual(self.store.all(), {})  # still no star
        code, data = self.request({'key': key, 'ref': ref, 'historyMode': 'whole', 'budgetBytes': 51200})
        self.assertEqual(code, 200, data)
        self.assertTrue(data['itemCut'])
        self.assertNotIn('THE-TOPIC-DAN-NAMED', data['item'])  # a note's read is exactly as it was
        self.star(key, {'kind': 'message', 'role': 'user', 'text': text}, seq=20)
        code, data = self.request({'key': key, 'subject': 'whole'})
        self.assertEqual((code, data['item'], data['itemCut']), (200, 'A message from the user:\n' + text, False))
        code, data = self.request({'key': key})
        self.assertEqual((code, data['itemCut']), (200, True))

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

    def test_handoff_reply_reads_both_ends_of_its_own_conversation(self):
        import item_keys

        key = self.conversation(660, 130, turn_bytes=1000)
        self.rows[0]['text'] = 'First decision in this conversation.'
        self.rows[659]['text'] = 'Last decision, pages after the subject.'
        self.rows[300].update(kind='thinking', text='Hidden thinking is not prose.')
        query = {'key': key, 'ref': item_keys.make_ref('opencode', [SID], 130), 'subject': 'whole',
                 'historyMode': 'whole', 'budgetBytes': 5 * KB}
        code, ordinary = self.request(query)
        self.assertEqual(code, 200, ordinary)
        self.assertNotIn('Last decision', ordinary['after'])
        code, full = self.request({**query, 'surroundings': 'whole'})
        self.assertEqual(code, 200, full)
        self.assertEqual(full['item'], ordinary['item'])
        self.assertEqual(full['history'], ordinary['history'])
        self.assertTrue(full['history'].startswith('[USER]\nFirst decision in this conversation.'))
        self.assertTrue(full['after'].startswith('[ASSISTANT]\n131:'))
        self.assertTrue(full['after'].endswith('[ASSISTANT]\nLast decision, pages after the subject.'))
        self.assertEqual(full['afterTurns'], 528)
        self.assertNotIn('Hidden thinking', full['after'])
        self.assertGreater(full['afterBytes'], 10 * KB)
        self.assertEqual(self.store.all(), {})
        for invalid in ({**query, 'surroundings': 'some'}, {**query, 'surroundings': 'whole', 'historyMode': 'budgeted'},
                        {'key': key, 'surroundings': 'whole'}, {'key': 'session:' + OC, 'subject': 'whole', 'surroundings': 'whole'}):
            with self.subTest(invalid=invalid):
                self.assertEqual(self.request(invalid)[0], 400)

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
                                (urlencode({'key': key, 'budgetBytes': 500 * KB}), 400), (urlencode({'key': key, 'x': 1}), 400),
                                (urlencode({'key': key, 'subject': 'cut'}), 400)):
            with self.subTest(query=query):
                self.assertEqual(self.request(query)[0], expected)
        self.assertEqual(self.request(urlencode({'key': key}), 'POST')[0], 405)
        self.assertEqual(self.request(urlencode({'key': key}), 'OPTIONS')[0], 403)

    # A session's note (key=session:…): the session's whole conversation, as the main Refine sends its own.
    def session_rows(self, total, turn_bytes=100):
        """`total` rows alternating user/assistant prose, with a tool row and a thinking-only reply between them."""
        self.rows = []
        for n in range(total):
            self.rows.append({'seq': len(self.rows), 'kind': 'user' if n % 2 == 0 else 'assistant',
                              'text': (str(n) + ':').ljust(turn_bytes, 'w'), 'uuid': 'msg_' + str(n), 'calls': [],
                              'thinking': ['private thinking ' + str(n)] if n % 2 else []})
            if n % 10 == 5:
                self.rows.append({'seq': len(self.rows), 'kind': 'assistant', 'text': '', 'uuid': 'msg_t' + str(n),
                                  'calls': [{'id': 'prt_' + str(n), 'name': 'bash', 'input': 'TOOL INPUT', 'output': 'TOOL OUTPUT'}]})
                self.rows.append({'seq': len(self.rows), 'kind': 'tool', 'text': 'TOOL ROW', 'uuid': 'msg_r' + str(n)})
        return 'session:' + OC

    def test_a_session_note_gets_the_whole_conversation_user_and_assistant_prose_only(self):
        key = self.session_rows(40)
        code, data = self.request({'key': key, 'historyMode': 'whole', 'budgetBytes': 51200})
        self.assertEqual(code, 200, data)
        blocks = data['history'].split('\n\n---\n\n')
        self.assertEqual([b.split('\n', 1)[1].split(':')[0] for b in blocks], [str(n) for n in range(40)])
        self.assertEqual((blocks[0][:7], blocks[1][:12]), ('[USER]\n', '[ASSISTANT]\n'))
        for absent in ('TOOL', 'private thinking'):
            self.assertNotIn(absent, data['history'])
        self.assertEqual((data['kind'], data['item'], data['after'], data['historyTurns'], data['users'], data['unavailable']),
                         ('session', '', '', 40, 20, None))
        self.assertEqual(data['conversation'], {'backend': 'opencode', 'seq': None})
        self.assertEqual(data['historyBoundaries'][-1]['end'], len(data['history']))
        self.assertEqual(self.reads[0], ('opencode', 0))  # read from its start, every page to its end
        self.assertEqual(len(self.store.all()), 0)  # no star, note or store is read or written for it

    def test_a_reader_still_indexing_is_asked_again_never_read_as_an_empty_conversation(self):
        # A native transcript indexes in bounded steps, one per request: a cold first read and a re-verified page in the
        # middle answer no rows yet. The session's note still gets the whole conversation, and an item's note its history.
        key = self.session_rows(200)
        whole = self.request({'key': key})[1]
        self.reads.clear()
        self.indexing, self.asks = {0, 1, 3}, 0
        code, data = self.request({'key': key})
        self.assertEqual((code, data['history'], data['historyTurns']), (200, whole['history'], 200))
        self.assertEqual(self.reads[:5], [('indexing', 0), ('indexing', 0), ('opencode', 0), ('indexing', 100), ('opencode', 100)])
        item = self.conversation(40, 20)
        self.star(item, {'kind': 'message', 'role': 'user', 'text': 'noted'}, seq=20)
        self.indexing, self.asks = set(), 0
        plain = self.request({'key': item})[1]
        self.indexing, self.asks = {0}, 0
        cold = self.request({'key': item})[1]
        self.assertEqual((cold['history'], cold['after'], cold['conversation']), (plain['history'], plain['after'], plain['conversation']))
        self.assertTrue(cold['history'])

    def test_an_item_note_waits_out_several_empty_validating_pages(self):
        """Five empty validating answers, one constant sourceProgress, then the same note context as a warm read."""
        item = self.conversation(40, 20)
        self.star(item, {'kind': 'message', 'role': 'user', 'text': 'noted'}, seq=20)
        self.validating_left = 0
        plain = self.request({'key': item, 'historyMode': 'whole', 'budgetBytes': 51200})[1]
        self.reads.clear()
        self.asks = 0
        self.validating_left = 5
        self.source_progress = {'indexedBytes': 2048, 'indexedRecords': 4, 'status': 'validating'}
        code, cold = self.request({'key': item, 'historyMode': 'whole', 'budgetBytes': 51200})
        self.assertEqual(code, 200, cold)
        self.assertIsNone(cold['unavailable'])
        self.assertEqual((cold['history'], cold['after'], cold['conversation']),
                         (plain['history'], plain['after'], plain['conversation']))
        self.assertGreaterEqual(sum(1 for kind, _begin in self.reads if kind == 'validating'), 5)

    def test_a_session_note_budgeted_uses_the_whole_budget_newest_first(self):
        key = self.session_rows(400, turn_bytes=1000)
        code, data = self.request({'key': key, 'historyMode': 'budgeted', 'budgetBytes': 20 * KB})
        self.assertEqual(code, 200, data)
        self.assertLessEqual(data['historyBytes'], 20 * KB)
        self.assertGreater(data['historyBytes'], 20 * KB - 1100)  # the main Refine's whole budget, not the item's 80%
        blocks = data['history'].split('\n\n---\n\n')
        self.assertTrue(blocks[-1].startswith('[ASSISTANT]\n399:'))
        self.assertIn('…', blocks[0])  # the oldest partial turn keeps its tail

    def test_a_session_note_falls_back_to_history_then_to_unavailable(self):
        key = self.session_rows(12)
        self.history_rows, self.rows = self.rows, None
        code, data = self.request({'key': key})
        self.assertEqual((code, data['conversation'], data['history'].count('[USER]')), (200, {'backend': 'history', 'seq': None}, 6))
        self.history_rows = None
        code, data = self.request({'key': key})
        self.assertEqual((code, data['history'], data['historyBytes'], data['conversation']), (200, '', 0, None))
        self.assertIn('conversation removed', data['unavailable'])
        self.assertIn('not archived', data['unavailable'])
        for bad in ('session:nope', 'session:opencode:bad id', 'session:'):
            with self.subTest(key=bad):
                self.assertEqual(self.request({'key': bad})[0], 400)


if __name__ == '__main__':
    unittest.main()
